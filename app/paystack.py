"""Zero-key Paystack HTTP client calling the Sprites 2 gateway."""

from __future__ import annotations

import re
import time
import urllib.parse
from collections.abc import Callable
from typing import Any

import httpx

REF_RE = re.compile(r"^[A-Za-z0-9_.\-]{4,100}$")
_DOMAIN_TTL_SECONDS = 300.0


class PaystackUnavailable(Exception):
    """Raised when Paystack cannot be reached or returns an invalid/unexpected response."""


class PaystackClient:
    def __init__(
        self,
        base_url_fn: Callable[[], str | None],
        transport: httpx.BaseTransport | None = None,
        timeout: float = 10.0,
    ) -> None:
        self._base_url_fn = base_url_fn
        self._client = httpx.Client(transport=transport, timeout=timeout)
        self._domain_cache: tuple[float, str] | None = None

    def close(self) -> None:
        self._client.close()

    def _require_base_url(self) -> str:
        base = self._base_url_fn()
        if not base:
            raise PaystackUnavailable("Paystack connector gateway URL not discovered")
        return base.rstrip("/")

    def verify(self, reference: str) -> tuple[int, dict[str, Any] | None]:
        ref = (reference or "").strip()
        if not REF_RE.match(ref):
            raise ValueError(f"Invalid Paystack reference format: {reference!r}")

        base = self._require_base_url()
        encoded = urllib.parse.quote(ref, safe="")
        url = f"{base}/transaction/verify/{encoded}"

        try:
            resp = self._client.get(url)
        except httpx.HTTPError as exc:
            raise PaystackUnavailable(f"Network error calling Paystack verify: {exc}") from exc

        if resp.status_code == 404:
            try:
                body = resp.json()
                return 404, body if isinstance(body, dict) else None
            except ValueError:
                return 404, None

        if resp.status_code == 200:
            try:
                body = resp.json()
            except ValueError as exc:
                raise PaystackUnavailable("Paystack verify returned invalid JSON") from exc
            if not isinstance(body, dict):
                raise PaystackUnavailable("Paystack verify returned non-object JSON")
            return 200, body

        raise PaystackUnavailable(f"Paystack verify returned HTTP {resp.status_code}")

    def list_transactions(
        self,
        page: int = 1,
        per_page: int = 50,
        extra_params: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        base = self._require_base_url()
        url = f"{base}/transaction"
        params: dict[str, Any] = {"perPage": per_page, "page": page}
        if extra_params:
            params.update(extra_params)

        try:
            resp = self._client.get(url, params=params)
        except httpx.HTTPError as exc:
            raise PaystackUnavailable(f"Network error calling Paystack list: {exc}") from exc

        if resp.status_code != 200:
            raise PaystackUnavailable(f"Paystack list returned HTTP {resp.status_code}")

        try:
            body = resp.json()
        except ValueError as exc:
            raise PaystackUnavailable("Paystack list returned invalid JSON") from exc

        if not isinstance(body, dict) or body.get("status") is not True:
            raise PaystackUnavailable("Paystack list returned status != true")

        data = body.get("data")
        if not isinstance(data, list):
            raise PaystackUnavailable("Paystack list missing data array")

        return [item for item in data if isinstance(item, dict)]

    def current_domain(self) -> str:
        now = time.monotonic()
        if self._domain_cache and (now - self._domain_cache[0]) < _DOMAIN_TTL_SECONDS:
            return self._domain_cache[1]

        try:
            txs = self.list_transactions(page=1, per_page=1)
            if txs:
                dom = str(txs[0].get("domain") or "").strip().lower()
                if dom in ("test", "live"):
                    self._domain_cache = (now, dom)
                    return dom
        except Exception:
            pass
        return "unknown"
