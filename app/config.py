"""Runtime configuration loaded from environment variables or restricted local files (never API keys)."""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path

_TRUE_VALUES = {"1", "true", "yes"}
_ALLOWED_IP_SOURCES = {"peer", "xff-rightmost", "fly-client-ip"}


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
    client_ip_source: str = "peer"
    attendant_pin_file: Path | None = None
    sprite_env_bin: str | None = None
    security_probe_path: Path | None = None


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


def _resolve_sprite_env_bin() -> str | None:
    fixed = Path("/.sprite/bin/sprite-env")
    if fixed.is_file():
        return str(fixed)
    return shutil.which("sprite-env")


def load_settings() -> Settings:
    db_path = _resolve_db_path()

    pin_file_raw = os.environ.get("ATTENDANT_PIN_FILE", "").strip()
    attendant_pin_file = Path(pin_file_raw) if pin_file_raw else None
    attendant_pin: str | None = None

    if attendant_pin_file is not None:
        try:
            if attendant_pin_file.is_file():
                attendant_pin = attendant_pin_file.read_text(encoding="utf-8").strip() or None
        except OSError:
            attendant_pin = None

    if attendant_pin is None:
        env_pin = os.environ.get("ATTENDANT_PIN")
        if env_pin is not None:
            attendant_pin = env_pin.strip() or None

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

    ip_src_raw = os.environ.get("CLIENT_IP_SOURCE", "peer").strip().lower()
    client_ip_source = ip_src_raw if ip_src_raw in _ALLOWED_IP_SOURCES else "peer"

    session_secret_path = db_path.parent / ".session_secret"
    security_probe_path = db_path.parent / "security_probe_latest.json"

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
        client_ip_source=client_ip_source,
        attendant_pin_file=attendant_pin_file,
        sprite_env_bin=_resolve_sprite_env_bin(),
        security_probe_path=security_probe_path,
    )
