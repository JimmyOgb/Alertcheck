"""Attendant PIN authentication, brute-force throttle, and signed HttpOnly sessions."""

from __future__ import annotations

import hashlib
import hmac
import math
import os
import secrets
import time
from pathlib import Path

from fastapi import HTTPException, Request, Response

from app.config import Settings

SESSION_COOKIE_NAME = "ac_session"
_PBKDF2_ITERS = 200_000
_MAX_FAILURES = 5
_LOCKOUT_SECONDS = 60.0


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


def _client_id(request: Request) -> str:
    xff = request.headers.get("x-forwarded-for", "").strip()
    if xff:
        return xff.split(",")[0].strip()
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def _is_https(request: Request) -> bool:
    proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    return proto == "https" or request.url.scheme == "https"


class AuthManager:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._session_secret = _load_or_create_secret(settings.session_secret_path)
        self._salt: bytes | None = None
        self._pin_hash: bytes | None = None
        self._failures: dict[str, tuple[int, float]] = {}

        if _valid_pin_format(settings.attendant_pin):
            assert settings.attendant_pin is not None
            self._salt = os.urandom(16)
            self._pin_hash = hashlib.pbkdf2_hmac(
                "sha256",
                settings.attendant_pin.encode("utf-8"),
                self._salt,
                _PBKDF2_ITERS,
            )

    @property
    def is_configured(self) -> bool:
        return self._pin_hash is not None and self._salt is not None

    def _verify_pin_value(self, candidate: str) -> bool:
        if not self.is_configured or not isinstance(candidate, str):
            return False
        assert self._salt is not None and self._pin_hash is not None
        digest = hashlib.pbkdf2_hmac("sha256", candidate.encode("utf-8"), self._salt, _PBKDF2_ITERS)
        return hmac.compare_digest(digest, self._pin_hash)

    def _sign_token(self, exp: int, nonce: str) -> str:
        msg = f"{exp}.{nonce}".encode("utf-8")
        return hmac.new(self._session_secret, msg, hashlib.sha256).hexdigest()

    def create_session_cookie(self, request: Request, response: Response) -> None:
        exp = int(time.time()) + self._settings.session_ttl_seconds
        nonce = secrets.token_hex(16)
        sig = self._sign_token(exp, nonce)
        cookie_val = f"{exp}.{nonce}.{sig}"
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
        raw = request.cookies.get(SESSION_COOKIE_NAME, "")
        parts = raw.split(".")
        if len(parts) != 3:
            return False
        exp_str, nonce, sig = parts
        if not exp_str.isdigit() or not nonce or not sig:
            return False
        exp = int(exp_str)
        if exp <= int(time.time()):
            return False
        expected = self._sign_token(exp, nonce)
        return hmac.compare_digest(sig, expected)

    def login(self, pin: str, request: Request, response: Response) -> None:
        if not self.is_configured:
            raise HTTPException(status_code=503, detail="PIN not configured")

        cid = _client_id(request)
        now = time.monotonic()
        fails, locked_until = self._failures.get(cid, (0, 0.0))

        if locked_until > now:
            retry_after = max(1, int(math.ceil(locked_until - now)))
            raise HTTPException(
                status_code=429,
                detail={"message": "Too many failed PIN attempts", "retry_after": retry_after},
            )
        if locked_until > 0.0 and locked_until <= now:
            fails = 0
            locked_until = 0.0

        if not self._verify_pin_value(pin):
            fails += 1
            if fails >= _MAX_FAILURES:
                self._failures[cid] = (fails, now + _LOCKOUT_SECONDS)
            else:
                self._failures[cid] = (fails, 0.0)
            raise HTTPException(status_code=401, detail="Invalid PIN")

        self._failures.pop(cid, None)
        self.create_session_cookie(request, response)

    def require_session(self, request: Request) -> None:
        if not self.is_authenticated(request):
            raise HTTPException(status_code=401, detail="PIN required")
