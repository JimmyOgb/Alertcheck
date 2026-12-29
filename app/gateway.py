"""Dynamic Sprites 2 gateway connector discovery (zero hardcoded secrets)."""

from __future__ import annotations

import time
from typing import Any

import httpx

from app.config import Settings

_CACHE_TTL_SECONDS = 600.0
_cache: dict[tuple[str, str | None, str | None], tuple[float, dict[str, str | None]]] = {}


def clear_cache() -> None:
    _cache.clear()


def _extract_from_connections(connections: list[dict[str, Any]]) -> tuple[str | None, str | None]:
    paystack_url: str | None = None
    gemini_url: str | None = None

    for conn in connections:
        if not isinstance(conn, dict):
            continue
        provider = str(conn.get("provider") or "").strip().lower()
        gw_url = str(conn.get("gateway_base_url") or "").strip().rstrip("/")
        if not gw_url:
            continue

        if provider == "custom_api":
            info = conn.get("provider_info") or {}
            base_api = str(conn.get("base_api_url") or info.get("base_api_url") or "").strip().rstrip("/")
            if base_api == "https://api.paystack.co" and not paystack_url:
                paystack_url = gw_url
        elif provider == "gemini" and not gemini_url:
            gemini_url = gw_url

    return paystack_url, gemini_url


def discover(client: httpx.Client, settings: Settings) -> dict[str, str | None]:
    key = (settings.gateway_list_url, settings.paystack_gateway_url, settings.gemini_gateway_url)
    now = time.monotonic()

    if settings.paystack_gateway_url and settings.gemini_gateway_url:
        return {
            "paystack": settings.paystack_gateway_url.rstrip("/"),
            "gemini": settings.gemini_gateway_url.rstrip("/"),
        }

    cached = _cache.get(key)
    if cached and (now - cached[0]) < _CACHE_TTL_SECONDS:
        return dict(cached[1])

    paystack_url = settings.paystack_gateway_url.rstrip("/") if settings.paystack_gateway_url else None
    gemini_url = settings.gemini_gateway_url.rstrip("/") if settings.gemini_gateway_url else None

    try:
        resp = client.get(settings.gateway_list_url, timeout=5.0)
        if resp.status_code == 200:
            payload = resp.json()
            connections = payload.get("connections") if isinstance(payload, dict) else None
            if isinstance(connections, list):
                found_ps, found_gem = _extract_from_connections(connections)
                paystack_url = paystack_url or found_ps
                gemini_url = gemini_url or found_gem
    except Exception:
        pass

    result = {"paystack": paystack_url, "gemini": gemini_url}
    if paystack_url or gemini_url:
        _cache[key] = (now, result)
    return result
