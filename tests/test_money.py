"""Exact Decimal NGN <-> integer kobo currency conversion tests."""

from __future__ import annotations

import pytest

from app.money import kobo_to_ngn_str, parse_ngn_to_kobo


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("5000", 500000),
        ("5,000.00", 500000),
        ("₦5,000.00", 500000),
        ("NGN 5,000.50", 500050),
        ("1.5", 150),
        ("0.01", 1),
        ("100,000,000.00", 100_000_000_00),
    ],
)
def test_parse_ngn_to_kobo_valid(raw: str, expected: int) -> None:
    assert parse_ngn_to_kobo(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "abc",
        "-1",
        "0",
        "0.00",
        "5000.005",
        "1e5",
        "100000000.01",
    ],
)
def test_parse_ngn_to_kobo_invalid(raw: str) -> None:
    with pytest.raises(ValueError):
        parse_ngn_to_kobo(raw)


def test_kobo_to_ngn_str() -> None:
    assert kobo_to_ngn_str(500000) == "5,000.00"
    assert kobo_to_ngn_str(499999) == "4,999.99"
    assert kobo_to_ngn_str(5) == "0.05"
