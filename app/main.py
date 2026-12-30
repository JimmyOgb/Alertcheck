"""FastAPI application factory and API routes for AlertCheck."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import gateway, ledger, matcher, shift
from app.auth import AuthManager
from app.config import Settings, load_settings
from app.extractor import GeminiExtractor, ground_fields, parse_hint, sanitize_extracted_fields
from app.money import parse_ngn_to_kobo
from app.paystack import PaystackClient, PaystackUnavailable
from app.shift import CheckpointFn

_ALLOWED_WINDOWS = {15, 30, 60, 1440}
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ENV_NAME_RE = re.compile(r"(paystack|gemini|google_api|api_key|secret|sk_(?:test|live)_)", re.IGNORECASE)
_ENV_VAL_RE = re.compile(r"sk_(?:test|live)_")
_PROOF_CACHE_TTL = 30.0


class LoginRequest(BaseModel):
    pin: str = Field(..., min_length=1, max_length=32)


class VerifyRequest(BaseModel):
    expected_amount_ngn: str = Field(..., min_length=1, max_length=32)
    raw_alert_text: str = Field(default="", max_length=4000)
    manual_reference: str = Field(default="", max_length=100)
    clarification_hint: str = Field(default="", max_length=200)
    window_minutes: int = 30


class CloseShiftRequest(BaseModel):
    date: str | None = None


def _env_leak_summary() -> dict[str, int]:
    name_count = sum(1 for k in os.environ.keys() if _ENV_NAME_RE.search(k))
    val_count = sum(1 for v in os.environ.values() if _ENV_VAL_RE.search(v or ""))
    return {
        "matched_name_count": name_count,
        "paystack_key_value_count": val_count,
    }


def _read_sprite_info(sprite_env_bin: str | None) -> dict[str, Any] | None:
    if not sprite_env_bin:
        return None
    try:
        proc = subprocess.run(
            [sprite_env_bin, "info"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return None
        parsed = json.loads(proc.stdout)
        if not isinstance(parsed, dict):
            return None

        def _keep(obj: dict[str, Any]) -> dict[str, Any]:
            filtered: dict[str, Any] = {}
            for k, v in obj.items():
                kl = k.lower()
                if any(tok in kl for tok in ("start", "resum", "name")):
                    filtered[k] = v
                elif isinstance(v, dict):
                    sub = _keep(v)
                    if sub:
                        filtered[k] = sub
            return filtered

        out = _keep(parsed)
        return out or None
    except Exception:
        return None


def _read_security_probe_summary(path: Path | None) -> dict[str, Any] | None:
    if path is None or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        probes_raw = data.get("probes") or {}
        codes: dict[str, Any] = {}
        if isinstance(probes_raw, dict):
            for name, entry in probes_raw.items():
                if isinstance(entry, dict):
                    codes[name] = entry.get("http_code")
        return {
            "probed_at_utc": data.get("probed_at_utc"),
            "status_codes": codes,
        }
    except Exception:
        return None


def create_app(
    settings: Settings | None = None,
    paystack: Any | None = None,
    extractor: Any | None = None,
    http_client: httpx.Client | None = None,
    checkpoint_fn: CheckpointFn | None = None,
) -> FastAPI:
    cfg = settings or load_settings()
    with ledger.db_conn(cfg.db_path) as init_conn:
        ledger.init_db(init_conn)

    auth = AuthManager(cfg)
    gw_http = http_client or httpx.Client(timeout=5.0)
    process_started_at = ledger.utc_now_iso()

    def get_paystack_url() -> str | None:
        return gateway.discover(gw_http, cfg).get("paystack")

    def get_gemini_url() -> str | None:
        return gateway.discover(gw_http, cfg).get("gemini")

    ps_client = paystack or PaystackClient(get_paystack_url)
    ext_client = extractor or GeminiExtractor(get_gemini_url, model=cfg.gemini_model)
    cp_fn = checkpoint_fn if checkpoint_fn is not None else shift.default_checkpoint_fn(cfg)

    proof_cache: dict[str, Any] = {"ts": 0.0, "static_parts": None}

    app = FastAPI(title="AlertCheck", version="0.3.0")
    app.state.settings = cfg
    app.state.auth = auth
    app.state.paystack = ps_client
    app.state.extractor = ext_client

    def get_db() -> Iterator[sqlite3.Connection]:
        with ledger.db_conn(cfg.db_path) as conn:
            yield conn

    def require_auth(request: Request) -> None:
        auth.require_session(request)

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"ok": True, "service": "alertcheck"}

    @app.get("/api/public-config")
    def public_config() -> dict[str, Any]:
        domain = ps_client.current_domain()
        demo_pin = cfg.attendant_pin if (domain == "test" and cfg.show_demo_pin and auth.is_configured) else None
        return {
            "paystack_domain": domain,
            "demo_pin": demo_pin,
        }

    @app.get("/api/session")
    def session_status(request: Request) -> dict[str, Any]:
        return {
            "authenticated": auth.is_authenticated(request),
            "paystack_domain": ps_client.current_domain(),
        }

    @app.post("/api/auth/login")
    def login(
        body: LoginRequest,
        request: Request,
        response: Response,
        conn: sqlite3.Connection = Depends(get_db),
    ) -> dict[str, Any]:
        domain = ps_client.current_domain()
        auth.login(
            body.pin,
            request,
            response,
            conn,
            enforce_global_lockout=(domain != "test"),
        )
        return {
            "authenticated": True,
            "paystack_domain": domain,
        }

    @app.post("/api/auth/logout")
    def logout(response: Response) -> dict[str, Any]:
        auth.clear_session_cookie(response)
        return {"authenticated": False}

    @app.get("/api/proof")
    def runtime_proof(conn: sqlite3.Connection = Depends(get_db)) -> dict[str, Any]:
        now_m = time.monotonic()
        if proof_cache["static_parts"] is None or (now_m - proof_cache["ts"]) >= _PROOF_CACHE_TTL:
            discovered = gateway.discover(gw_http, cfg)
            proof_cache["static_parts"] = {
                "connectors": {
                    "paystack_gateway_url": discovered.get("paystack"),
                    "gemini_gateway_url": discovered.get("gemini"),
                },
                "sprite_info": _read_sprite_info(cfg.sprite_env_bin),
                "paystack_domain": ps_client.current_domain(),
            }
            proof_cache["ts"] = now_m

        static_parts = proof_cache["static_parts"]
        db_counts = ledger.counts(conn)
        latest_sr = db_counts.get("latest_shift_report")
        latest_cp = latest_sr.get("checkpoint") if isinstance(latest_sr, dict) else None

        return {
            "connectors": static_parts["connectors"],
            "env_leak": _env_leak_summary(),
            "ledger": {
                "db_path": str(cfg.db_path),
                "journal_mode": ledger.journal_mode(conn),
                "claimed_sales": db_counts["claimed_sales"],
                "verification_attempts": db_counts["verification_attempts"],
                "shift_reports": db_counts["shift_reports"],
                "oldest_claim_at": db_counts["oldest_claim_at"],
            },
            "process_started_at": process_started_at,
            "sprite_info": static_parts["sprite_info"],
            "latest_checkpoint": latest_cp,
            "security_probe": _read_security_probe_summary(cfg.security_probe_path),
            "paystack_domain": static_parts["paystack_domain"],
        }

    @app.post("/api/verify", dependencies=[Depends(require_auth)])
    def verify_payment(
        body: VerifyRequest,
        conn: sqlite3.Connection = Depends(get_db),
    ) -> Any:
        if body.window_minutes not in _ALLOWED_WINDOWS:
            raise HTTPException(
                status_code=422,
                detail=f"window_minutes must be one of {sorted(_ALLOWED_WINDOWS)}",
            )

        try:
            expected_kobo = parse_ngn_to_kobo(body.expected_amount_ngn)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        raw_extracted, parser_mode = ext_client.extract(body.raw_alert_text)
        sanitized = sanitize_extracted_fields(raw_extracted, body.raw_alert_text)
        extracted, grounding_discards = ground_fields(sanitized, body.raw_alert_text, body.clarification_hint)
        hint = parse_hint(body.clarification_hint)

        try:
            result = matcher.decide(
                expected_kobo=expected_kobo,
                window_minutes=body.window_minutes,
                manual_reference=body.manual_reference,
                extracted=extracted,
                parser_mode=parser_mode,
                hint=hint,
                paystack=ps_client,
                ledger_conn=conn,
                settings=cfg,
                grounding_discards=grounding_discards,
            )
        except PaystackUnavailable:
            reason = "Could not reach Paystack — do not hand over goods."
            ledger.log_attempt(
                conn,
                expected_kobo=expected_kobo,
                verdict="ERROR",
                reason=reason,
                raw_alert_text=body.raw_alert_text,
                manual_reference=body.manual_reference,
                matched_reference=None,
                parser_mode=parser_mode,
                prompt_injection_detected=bool(extracted.get("prompt_injection_detected")),
            )
            return JSONResponse(
                status_code=503,
                content={
                    "verdict": "ERROR",
                    "reason": reason,
                    "question": "Check connectivity and try again — do not release goods without confirmed Paystack verification.",
                    "question_source": "template",
                    "matched_transaction": None,
                    "prior_claim": None,
                    "extracted_fields": extracted,
                    "grounding_discards": grounding_discards,
                    "checks": {
                        "amount": {"status": "pending", "detail": "Paystack unreachable"},
                        "window": {"status": "pending", "detail": "Paystack unreachable"},
                        "ledger": {"status": "pending", "detail": "No claim made"},
                        "identity": {"status": "fail", "detail": "Upstream verification failed"},
                    },
                    "parser_mode": parser_mode,
                    "prompt_injection_detected": bool(extracted.get("prompt_injection_detected")),
                    "paystack_domain": "unknown",
                    "require_reference_mode": cfg.require_reference_for_paid,
                },
            )

        matched_tx = result.get("matched_transaction") or {}
        prior_claim = result.get("prior_claim") or {}
        matched_ref = matched_tx.get("reference") or prior_claim.get("reference")

        ledger.log_attempt(
            conn,
            expected_kobo=expected_kobo,
            verdict=result["verdict"],
            reason=result["reason"],
            raw_alert_text=body.raw_alert_text,
            manual_reference=body.manual_reference,
            matched_reference=matched_ref,
            parser_mode=parser_mode,
            prompt_injection_detected=bool(result.get("prompt_injection_detected")),
        )
        return result

    @app.get("/api/sales", dependencies=[Depends(require_auth)])
    def get_sales(
        date: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
        conn: sqlite3.Connection = Depends(get_db),
    ) -> dict[str, Any]:
        if date is not None and not _DATE_RE.match(date):
            raise HTTPException(status_code=422, detail="date must be YYYY-MM-DD")
        return ledger.sales_for_day(conn, wat_date=date, limit=limit)

    @app.get("/api/shift-report", dependencies=[Depends(require_auth)])
    def get_shift_report(
        date: str | None = Query(default=None),
        conn: sqlite3.Connection = Depends(get_db),
    ) -> Any:
        if date is not None and not _DATE_RE.match(date):
            raise HTTPException(status_code=422, detail="date must be YYYY-MM-DD")
        try:
            return shift.build_report(conn, ps_client, wat_date=date)
        except PaystackUnavailable as exc:
            return JSONResponse(status_code=503, content={"error": str(exc)})

    @app.post("/api/shift-report/close", dependencies=[Depends(require_auth)])
    def post_shift_close(
        body: CloseShiftRequest | None = None,
        conn: sqlite3.Connection = Depends(get_db),
    ) -> Any:
        target_date = body.date if body else None
        if target_date is not None and not _DATE_RE.match(target_date):
            raise HTTPException(status_code=422, detail="date must be YYYY-MM-DD")
        try:
            return shift.close_shift(
                conn,
                ps_client,
                wat_date=target_date,
                checkpoint_fn=cp_fn,
                checkpoint_cooldown_seconds=300,
            )
        except PaystackUnavailable as exc:
            return JSONResponse(status_code=503, content={"error": str(exc)})

    @app.get("/api/shift-reports", dependencies=[Depends(require_auth)])
    def get_shift_reports(
        limit: int = Query(default=10, ge=1, le=50),
        conn: sqlite3.Connection = Depends(get_db),
    ) -> dict[str, Any]:
        return {"shift_reports": ledger.list_shift_reports(conn, limit=limit)}

    static_dir = Path(__file__).resolve().parent / "static"
    if static_dir.is_dir():
        app.mount("/", StaticFiles(directory=str(static_dir), html=True), name="static")

    return app


app = create_app()
