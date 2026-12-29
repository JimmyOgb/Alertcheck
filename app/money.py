"""Exact Decimal NGN <-> integer kobo currency helpers (zero floats)."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

_AMOUNT_RE = re.compile(r"^\d+(\.\d{1,2})?$")
_MAX_KOBO = 100_000_000_00  # ₦100,000,000.00


def parse_ngn_to_kobo(raw: str) -> int:
    if not isinstance(raw, str):
        raise ValueError("Expected amount must be a numeric string")
    cleaned = raw.strip()
    if cleaned.startswith("₦"):
        cleaned = cleaned[1:].strip()
    if cleaned.upper().startswith("NGN"):
        cleaned = cleaned[3:].strip()
    if cleaned.startswith("₦"):
        cleaned = cleaned[1:].strip()
    cleaned = cleaned.replace(",", "").replace(" ", "")

    if not _AMOUNT_RE.match(cleaned):
        raise ValueError(f"Invalid NGN amount: {raw!r}")

    try:
        dec = Decimal(cleaned)
        kobo = int((dec * Decimal(100)).to_integral_exact())
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Invalid NGN amount: {raw!r}") from exc

    if kobo <= 0 or kobo > _MAX_KOBO:
        raise ValueError("Amount must be greater than ₦0.00 and at most ₦100,000,000.00")
    return kobo


def kobo_to_ngn_str(kobo: int) -> str:
    if not isinstance(kobo, int) or isinstance(kobo, bool):
        raise ValueError("kobo must be an integer")
    amount = Decimal(kobo) / Decimal(100)
    return f"{amount:,.2f}"
