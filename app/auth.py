"""Attendant PIN authentication, SQLite-persisted brute-force throttle, and PIN-bound HttpOnly sessions."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import logging
import math
import os
import secrets
import sqlite3
import time
from pathlib import Path

from fastapi import HTTPException, Request, Response

from app.config import Settings

logger = logging.getLogger(__name__)

SESSION_COOKIE_NAME = "ac_session"
_PBKDF2_ITERS = 200_000
_CLIENT_MAX_FAILURES = 5
_CLIENT_LOCKOUT_SECONDS = 60.0
_GLOBAL_KEY = "__global__"
_GLOBAL_WINDOW_SECONDS = 600.0
_GLOBAL_MAX_FAILURES = 50
_GLOBAL_LOCKOUT_SECONDS = 300.0
_PRUNE_AGE_SECONDS = 86400.0
_MAX_THROTTLE_ROWS = 5000


def _valid_pin_format(pin: str | None) -> bool:
    return isinstance(pin, str) and 4 <= len(pin) <= 12 and pin.isdigit()


def _load_or_create_secret(path: Path) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        raw = path.read_text(encoding="utf-8").strip()
        if len(raw) >= 32:
            return raw.encode("utf-8")
    token = secrets.token_hex(32)
    path.write_text(token, encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return token.encode("utf-8")


def _parse_ip(candidate: str) -> str | None:
    s = candidate.strip()
    if not s:
        return None
    try:
        return str(ipaddress.ip_address(s))
    except ValueError:
        return None


def resolve_client_id(request: Request, source: str) -> str:
    peer = request.client.host if (request.client and request.client.host) else "unknown"
    if source == "xff-rightmost":
        xff = request.headers.get("x-forwarded-for", "")
        if xff:
            for part in reversed(xff.split(",")):
                parsed = _parse_ip(part)
                if parsed:
                    return parsed
        return peer
    if source == "fly-client-ip":
        fly_ip = _parse_ip(request.headers.get("fly-client-ip", ""))
        if fly_ip:
            return fly_ip
        return peer
    return peer


def _is_https(request: Request) -> bool:
    proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    return proto == "https" or request.url.scheme == "https"


def _prune_throttle(conn: sqlite3.Connection, now: float) -> None:
    conn.execute(
        "DELETE FROM login_throttle WHERE updated_at < ? AND client_id != ?",
        (now - _PRUNE_AGE_SECONDS, _GLOBAL_KEY),
    )
    total = int(conn.execute("SELECT COUNT(*) FROM login_throttle").fetchone()[0])
    if total > _MAX_THROTTLE_ROWS:
        excess = total - _MAX_THROTTLE_ROWS
        conn.execute(
            """
            DELETE FROM login_throttle
            WHERE client_id IN (
                SELECT client_id FROM login_throttle
                WHERE client_id != ?
                ORDER BY updated_at ASC
                LIMIT ?
            )
            """,
            (_GLOBAL_KEY, excess),
        )


class AuthManager:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._session_secret = _load_or_create_secret(settings.session_secret_path)
        self._salt: bytes | None = None
        self._pin_hash: bytes | None = None
        self._pin_fp: str | None = None

        if _valid_pin_format(settings.attendant_pin):
            assert settings.attendant_pin is not None
            self._salt = os.urandom(16)
            self._pin_hash = hashlib.pbkdf2_hmac(
                "sha256",
                settings.attendant_pin.encode("utf-8"),
                self._salt,
                _PBKDF2_ITERS,
            )
            self._pin_fp = hmac.new(
                self._session_secret,
                f"pin:{settings.attendant_pin}".encode("utf-8"),
                hashlib.sha256,
            ).hexdigest()[:16]

    @property
    def is_configured(self) -> bool:
        return self._pin_hash is not None and self._salt is not None and self._pin_fp is not None

    def _verify_pin_value(self, candidate: str) -> bool:
        if not self.is_configured or not isinstance(candidate, str):
            return False
        assert self._salt is not None and self._pin_hash is not None
        digest = hashlib.pbkdf2_hmac("sha256", candidate.encode("utf-8"), self._salt, _PBKDF2_ITERS)
        return hmac.compare_digest(digest, self._pin_hash)

    def _sign_token(self, exp: int, nonce: str, pin_fp: str) -> str:
        msg = f"{exp}.{nonce}.{pin_fp}".encode("utf-8")
        return hmac.new(self._session_secret, msg, hashlib.sha256).hexdigest()

    def create_session_cookie(self, request: Request, response: Response) -> None:
        assert self._pin_fp is not None
        exp = int(time.time()) + self._settings.session_ttl_seconds
        nonce = secrets.token_hex(16)
        sig = self._sign_token(exp, nonce, self._pin_fp)
        cookie_val = f"{exp}.{nonce}.{self._pin_fp}.{sig}"
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=cookie_val,
            max_age=self._settings.session_ttl_seconds,
            path="/",
            httponly=True,
            samesite="lax",
            secure=_is_https(request),
        )

    def clear_session_cookie(self, response: Response) -> None:
        response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")

    def is_authenticated(self, request: Request) -> bool:
        if not self.is_configured or self._pin_fp is None:
            return False
        raw = request.cookies.get(SESSION_COOKIE_NAME, "")
        parts = raw.split(".")
        if len(parts) != 4:
            return False
        exp_str, nonce, pin_fp, sig = parts
        if not exp_str.isdigit() or not nonce or not pin_fp or not sig:
            return False
        exp = int(exp_str)
        if exp <= int(time.time()):
            return False
        if not hmac.compare_digest(pin_fp, self._pin_fp):
            return False
        expected = self._sign_token(exp, nonce, pin_fp)
        return hmac.compare_digest(sig, expected)

    def check_and_record_attempt(
        self,
        conn: sqlite3.Connection,
        *,
        client_id: str,
        pin_valid: bool,
        now: float | None = None,
        enforce_global_lockout: bool = True,
    ) -> tuple[str, int | None, str | None]:
        """Returns (result, retry_after, scope) where result in {'ok', 'fail', 'locked'}."""
        ts = time.time() if now is None else now
        conn.execute("BEGIN IMMEDIATE")
        try:
            g_row = None
            if enforce_global_lockout:
                g_row = conn.execute(
                    "SELECT failures, locked_until, updated_at FROM login_throttle WHERE client_id = ?",
                    (_GLOBAL_KEY,),
                ).fetchone()
                if g_row is not None and float(g_row["locked_until"]) > ts:
                    retry_after = max(1, int(math.ceil(float(g_row["locked_until"]) - ts)))
                    conn.execute("COMMIT")
                    return "locked", retry_after, "global"

            c_row = conn.execute(
                "SELECT failures, locked_until, updated_at FROM login_throttle WHERE client_id = ?",
                (client_id,),
            ).fetchone()
            if c_row is not None and float(c_row["locked_until"]) > ts:
                retry_after = max(1, int(math.ceil(float(c_row["locked_until"]) - ts)))
                conn.execute("COMMIT")
                return "locked", retry_after, "client"

            if pin_valid:
                conn.execute("DELETE FROM login_throttle WHERE client_id = ?", (client_id,))
                _prune_throttle(conn, ts)
                conn.execute("COMMIT")
                return "ok", None, None

            # Failed attempt: update per-client row
            c_fails = 0
            if c_row is not None and float(c_row["locked_until"]) == 0.0:
                c_fails = int(c_row["failures"])
            c_fails += 1
            c_locked = ts + _CLIENT_LOCKOUT_SECONDS if c_fails >= _CLIENT_MAX_FAILURES else 0.0
            conn.execute(
                """
                INSERT INTO login_throttle (client_id, failures, locked_until, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(client_id) DO UPDATE SET
                    failures = excluded.failures,
                    locked_until = excluded.locked_until,
                    updated_at = excluded.updated_at
                """,
                (client_id, c_fails, c_locked, ts),
            )

            # Update rolling global failure bucket only when global lockout is enabled (Live Mode)
            if enforce_global_lockout:
                g_fails = 0
                if g_row is not None:
                    prev_updated = float(g_row["updated_at"])
                    prev_locked = float(g_row["locked_until"])
                    if prev_locked == 0.0 and (ts - prev_updated) <= _GLOBAL_WINDOW_SECONDS:
                        g_fails = int(g_row["failures"])
                g_fails += 1
                g_locked = ts + _GLOBAL_LOCKOUT_SECONDS if g_fails >= _GLOBAL_MAX_FAILURES else 0.0
                conn.execute(
                    """
                    INSERT INTO login_throttle (client_id, failures, locked_until, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(client_id) DO UPDATE SET
                        failures = excluded.failures,
                        locked_until = excluded.locked_until,
                        updated_at = excluded.updated_at
                    """,
                    (_GLOBAL_KEY, g_fails, g_locked, ts),
                )

            _prune_throttle(conn, ts)
            conn.execute("COMMIT")
            return "fail", None, None
        except Exception:
            conn.execute("ROLLBACK")
            raise

    def login(
        self,
        pin: str,
        request: Request,
        response: Response,
        conn: sqlite3.Connection,
        *,
        enforce_global_lockout: bool = True,
    ) -> None:
        if not self.is_configured:
            raise HTTPException(status_code=503, detail="PIN not configured")

        src = self._settings.client_ip_source
        cid = resolve_client_id(request, src)

        # Check lockouts BEFORE running expensive PBKDF2 to avoid CPU DoS on locked clients
        now = time.time()
        if enforce_global_lockout:
            g_row = conn.execute(
                "SELECT locked_until FROM login_throttle WHERE client_id = ?",
                (_GLOBAL_KEY,),
            ).fetchone()
            if g_row is not None and float(g_row["locked_until"]) > now:
                retry_after = max(1, int(math.ceil(float(g_row["locked_until"]) - now)))
                logger.info("login attempt client_id_source=%s client_id=%s result=locked", src, cid)
                raise HTTPException(
                    status_code=429,
                    detail={"message": "Too many failed PIN attempts globally", "retry_after": retry_after, "scope": "global"},
                )

        c_row = conn.execute(
            "SELECT locked_until FROM login_throttle WHERE client_id = ?",
            (cid,),
        ).fetchone()
        if c_row is not None and float(c_row["locked_until"]) > now:
            retry_after = max(1, int(math.ceil(float(c_row["locked_until"]) - now)))
            logger.info("login attempt client_id_source=%s client_id=%s result=locked", src, cid)
            raise HTTPException(
                status_code=429,
                detail={"message": "Too many failed PIN attempts", "retry_after": retry_after, "scope": "client"},
            )

        pin_valid = self._verify_pin_value(pin)
        result, retry_after, scope = self.check_and_record_attempt(
            conn,
            client_id=cid,
            pin_valid=pin_valid,
            now=now,
            enforce_global_lockout=enforce_global_lockout,
        )
        logger.info("login attempt client_id_source=%s client_id=%s result=%s", src, cid, result)

        if result == "locked":
            raise HTTPException(
                status_code=429,
                detail={
                    "message": "Too many failed PIN attempts",
                    "retry_after": retry_after or 60,
                    "scope": scope or "client",
                },
            )
        if result != "ok":
            raise HTTPException(status_code=401, detail="Invalid PIN")

        self.create_session_cookie(request, response)

    def require_session(self, request: Request) -> None:
        if not self.is_authenticated(request):
            raise HTTPException(status_code=401, detail="PIN required")
