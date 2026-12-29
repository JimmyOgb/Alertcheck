"""Path A (explicit Paystack reference) verification, anti-replay, and stale-tx tests."""

from __future__ import annotations

from tests.fakes import make_tx


def test_exact_kobo_match_returns_paid(make_client) -> None:
    tx = make_tx("T843408259044881", amount=500000)
    client = make_client(txs=[tx])

    resp = client.post(
        "/api/verify",
        json={"expected_amount_ngn": "5000.00", "manual_reference": "T843408259044881", "window_minutes": 30},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["verdict"] == "PAID"
    assert body["matched_transaction"]["reference"] == "T843408259044881"
    assert body["matched_transaction"]["amount_ngn"] == "5,000.00"
    assert body["paystack_domain"] == "test"


def test_off_by_one_kobo_rejected(make_client) -> None:
    tx = make_tx("T100000000000001", amount=499999)
    client = make_client(txs=[tx])

    resp = client.post(
        "/api/verify",
        json={"expected_amount_ngn": "5000", "manual_reference": "T100000000000001", "window_minutes": 30},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["verdict"] == "NOT PAID"
    assert "4,999.99" in body["reason"]


def test_wrong_currency_rejected(make_client) -> None:
    tx = make_tx("T100000000000002", amount=500000, currency="USD")
    client = make_client(txs=[tx])

    resp = client.post(
        "/api/verify",
        json={"expected_amount_ngn": "5000", "manual_reference": "T100000000000002", "window_minutes": 30},
    )
    assert resp.status_code == 200
    assert resp.json()["verdict"] == "NOT PAID"


def test_non_success_status_with_top_level_true_rejected(make_client) -> None:
    tx = make_tx("T100000000000003", amount=500000, status="abandoned")
    client = make_client(txs=[tx])

    resp = client.post(
        "/api/verify",
        json={"expected_amount_ngn": "5000", "manual_reference": "T100000000000003", "window_minutes": 30},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["verdict"] == "NOT PAID"
    assert "abandoned" in body["reason"]


def test_anti_replay_second_claim_returns_already_used(make_client) -> None:
    tx = make_tx("T100000000000004", amount=500000)
    client = make_client(txs=[tx])

    r1 = client.post(
        "/api/verify",
        json={"expected_amount_ngn": "5000", "manual_reference": "T100000000000004", "window_minutes": 30},
    )
    assert r1.status_code == 200
    assert r1.json()["verdict"] == "PAID"

    r2 = client.post(
        "/api/verify",
        json={"expected_amount_ngn": "5000", "manual_reference": "T100000000000004", "window_minutes": 30},
    )
    assert r2.status_code == 200
    body = r2.json()
    assert body["verdict"] == "ALREADY USED"
    assert body["prior_claim"]["claimed_at"]
    assert body["prior_claim"]["sale_id"] == 1


def test_stale_reference_three_days_old_not_confirmed_and_not_claimed(make_client) -> None:
    tx = make_tx("T100000000000005", amount=500000, minutes_ago=3 * 24 * 60)
    client = make_client(txs=[tx])

    resp = client.post(
        "/api/verify",
        json={"expected_amount_ngn": "5000", "manual_reference": "T100000000000005", "window_minutes": 30},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["verdict"] == "NOT CONFIRMED"
    assert "older than the shift window" in body["reason"]

    sales = client.get("/api/sales").json()
    assert len(sales["claimed_sales"]) == 0
