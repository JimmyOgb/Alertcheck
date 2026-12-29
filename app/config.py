"""Runtime configuration loaded from environment variables (never API keys)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

_TRUE_VALUES = {"1", "true", "yes"}


@dataclass(frozen=True)
class Settings:
    db_path: Path
    attendant_pin: str | None
    show_demo_pin: bool
    require_reference_for_paid: bool
    gemini_model: str
    gateway_list_url: str
    paystack_gateway_url: str | None
    gemini_gateway_url: str | None
    session_ttl_seconds: int
    session_secret_path: Path


def _resolve_db_path() -> Path:
    raw = os.environ.get("ALERTCHECK_DB_PATH", "").strip()
    if raw:
        path = Path(raw)
    elif Path("/home/sprite/data").is_dir():
        path = Path("/home/sprite/data/alertcheck.db")
    else:
        path = Path("./data/alertcheck.db")
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def load_settings() -> Settings:
    db_path = _resolve_db_path()
    attendant_pin = os.environ.get("ATTENDANT_PIN")
    if attendant_pin is not None:
        attendant_pin = attendant_pin.strip() or None

    show_demo_pin = os.environ.get("SHOW_DEMO_PIN", "").strip() == "1"
    req_ref_raw = os.environ.get("REQUIRE_REFERENCE_FOR_PAID", "false").strip().lower()
    require_reference_for_paid = req_ref_raw in _TRUE_VALUES

    gemini_model = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"
    gateway_list_url = (
        os.environ.get("GATEWAY_LIST_URL", "http://sprite.internal/v1/gateway/list").strip()
        or "http://sprite.internal/v1/gateway/list"
    )
    paystack_override = os.environ.get("PAYSTACK_GATEWAY_URL", "").strip().rstrip("/") or None
    gemini_override = os.environ.get("GEMINI_GATEWAY_URL", "").strip().rstrip("/") or None

    session_secret_path = db_path.parent / ".session_secret"

    return Settings(
        db_path=db_path,
        attendant_pin=attendant_pin,
        show_demo_pin=show_demo_pin,
        require_reference_for_paid=require_reference_for_paid,
        gemini_model=gemini_model,
        gateway_list_url=gateway_list_url,
        paystack_gateway_url=paystack_override,
        gemini_gateway_url=gemini_override,
        session_ttl_seconds=43200,
        session_secret_path=session_secret_path,
    )
