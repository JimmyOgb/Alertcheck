"""Test-only Paystack and Extractor fakes (never imported by app/)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from app.extractor import empty_fields


def make_tx(
    reference: str,
    *,
    amount: int = 500000,
    email: str | None = "ada.obi@example.com",
    first: str | None = "Ada",
    last: str | None = "Obi",
    minutes_ago: int = 5,
    status: str = "success",
    currency: str = "NGN",
    domain: str = "test",
    channel: str = "bank_transfer",
    account_name: str | None = None,
    sender_name: str | None = None,
    sender_account: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    paid_dt = ref_now - timedelta(minutes=minutes_ago)
    paid_iso = paid_dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")
    return {
        "id": 6907648951,
        "reference": reference,
        "status": status,
        "amount": amount,
        "currency": currency,
        "domain": domain,
        "channel": channel,
        "paid_at": paid_iso,
        "created_at": paid_iso,
        "customer": {
            "email": email,
            "first_name": first,
            "last_name": last,
        },
        "authorization": {
            "account_name": account_name,
            "sender_name": sender_name,
            "sender_bank": None,
            "sender_bank_account_number": sender_account,
            "channel": channel,
            "bank": None,
            "last4": "X890",
        },
        "metadata": {"referrer": "https://paystack.shop/pay/stsrdlh9fa"},
    }


class FakePaystack:
    def __init__(
        self,
        txs: list[dict[str, Any]] | None = None,
        *,
        verify_overrides: dict[str, dict[str, Any]] | None = None,
        domain: str = "test",
    ) -> None:
        self.txs = list(txs or [])
        self.verify_overrides = dict(verify_overrides or {})
        self.domain = domain

    def verify(self, reference: str) -> tuple[int, dict[str, Any] | None]:
        if reference in self.verify_overrides:
            return 200, {
                "status": True,
                "message": "Verification successful",
                "data": self.verify_overrides[reference],
            }
        for tx in self.txs:
            if tx.get("reference") == reference:
                return 200, {"status": True, "message": "Verification successful", "data": tx}
        return 404, {"status": False, "message": "Transaction reference not found."}

    def list_transactions(
        self,
        page: int = 1,
        per_page: int = 50,
        extra_params: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        _ = extra_params
        start = (page - 1) * per_page
        return self.txs[start : start + per_page]

    def current_domain(self) -> str:
        if self.txs:
            return str(self.txs[0].get("domain") or self.domain)
        return self.domain


class FakeExtractor:
    def __init__(
        self,
        fields: dict[str, Any] | None = None,
        *,
        injection: bool = False,
        parser_mode: str = "gemini",
        extra_keys: dict[str, Any] | None = None,
    ) -> None:
        self._fields = fields or {}
        self._injection = injection
        self._parser_mode = parser_mode
        self._extra_keys = extra_keys or {}

    def extract(self, raw_alert_text: str) -> tuple[dict[str, Any], str]:
        if not (raw_alert_text or "").strip():
            return empty_fields(), "none"
        merged = empty_fields(notes="fake extractor")
        merged.update(self._fields)
        merged["prompt_injection_detected"] = self._injection
        merged.update(self._extra_keys)
        return merged, self._parser_mode
