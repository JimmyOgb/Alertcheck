"""FastAPI application factory and API routes for AlertCheck."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import httpx
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import gateway, ledger, matcher
from app.auth import AuthManager
from app.config import Settings, load_settings
from app.extractor import GeminiExtractor, parse_hint, sanitize_extracted_fields
from app.money import parse_ngn_to_kobo
from app.paystack import PaystackClient, PaystackUnavailable

_ALLOWED_WINDOWS = {15, 30, 60, 1440}
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class LoginRequest(BaseModel):
    pin: str = Field(..., min_length=1, max_length=32)


class VerifyRequest(BaseModel):
    expected_amount_ngn: str
    raw_alert_text: str = ""
    manual_reference: str = ""
    clarification_hint: str = ""
    window_minutes: int = 30


def create_app(
    settings: Settings | None = None,
    paystack: Any | None = None,
    extractor: Any | None = None,
    http_client: httpx.Client | None = None,
) -> FastAPI:
    cfg = settings or load_settings()
    conn = ledger.connect(cfg.db_path)
    ledger.init_db(conn)
    auth = AuthManager(cfg)

    gw_http = http_client or httpx.Client(timeout=5.0)

    def get_paystack_url() -> str | None:
        return gateway.discover(gw_http, cfg).get("paystack")

    def get_gemini_url() -> str | None:
        return gateway.discover(gw_http, cfg).get("gemini")

    ps_client = paystack or PaystackClient(get_paystack_url)
    ext_client = extractor or GeminiExtractor(get_gemini_url, model=cfg.gemini_model)

    app = FastAPI(title="AlertCheck", version="0.2.0")
    app.state.settings = cfg
    app.state.ledger_conn = conn
    app.state.auth = auth
    app.state.paystack = ps_client
    app.state.extractor = ext_client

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
    def login(body: LoginRequest, request: Request, response: Response) -> dict[str, Any]:
        auth.login(body.pin, request, response)
        return {
            "authenticated": True,
            "paystack_domain": ps_client.current_domain(),
        }

    @app.post("/api/auth/logout")
    def logout(response: Response) -> dict[str, Any]:
        auth.clear_session_cookie(response)
        return {"authenticated": False}

    @app.post("/api/verify", dependencies=[Depends(require_auth)])
    def verify_payment(body: VerifyRequest) -> Any:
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
        extracted = sanitize_extracted_fields(raw_extracted, body.raw_alert_text)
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
    ) -> dict[str, Any]:
        if date is not None and not _DATE_RE.match(date):
            raise HTTPException(status_code=422, detail="date must be YYYY-MM-DD")
        return ledger.sales_for_day(conn, wat_date=date, limit=limit)

    static_dir = Path(__file__).resolve().parent / "static"
    if static_dir.is_dir():
        app.mount("/", StaticFiles(directory=str(static_dir), html=True), name="static")

    return app


app = create_app()
