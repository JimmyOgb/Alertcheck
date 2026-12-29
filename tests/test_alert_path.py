"""Path B (forwarded alert) anti-piggyback, contradiction, ambiguity, and fallthrough tests."""

from __future__ import annotations

from tests.fakes import FakeExtractor, make_tx


def test_piggyback_defense_amount_and_time_alone_never_paid(make_client) -> None:
    tx = make_tx("T200000000000001", amount=500000, email="ada.obi@example.com", first="Ada", last="Obi")
    ext = FakeExtractor({"claimed_amount_ngn": "5000", "currency": "NGN"})
    client = make_client(txs=[tx], extractor=ext)

    resp = client.post(
        "/api/verify",
        json={"expected_amount_ngn": "5000", "raw_alert_text": "Credit alert ₦5,000", "window_minutes": 30},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["verdict"] == "NOT CONFIRMED"
    assert body["question"]

    sales = client.get("/api/sales").json()
    assert len(sales["claimed_sales"]) == 0


def test_contradiction_defense_wrong_sender_name_rejected(make_client) -> None:
    tx = make_tx("T200000000000002", amount=500000, email="ada.obi@example.com", first="Ada", last="Obi")
    ext = FakeExtractor({"claimed_amount_ngn": "5000", "currency": "NGN", "sender_name": "Tunde Ade"})
    client = make_client(txs=[tx], extractor=ext)

    resp = client.post(
        "/api/verify",
        json={"expected_amount_ngn": "5000", "raw_alert_text": "₦5,000 from Tunde Ade", "window_minutes": 30},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["verdict"] == "NOT CONFIRMED"
    assert len(client.get("/api/sales").json()["claimed_sales"]) == 0


def test_ambiguity_resolution_via_email_fullname_and_ref_hints(make_client) -> None:
    tx_ada = make_tx("T200000000000010", amount=500000, email="ada.obi@example.com", first="Ada", last="Obi")
    tx_bola = make_tx("T200000000000011", amount=500000, email="bola.ade@example.com", first="Bola", last="Ade")
    tx_chidi = make_tx("T200000000000012", amount=500000, email="chidi.okafor@example.com", first="Chidi", last="Okafor")
    ext = FakeExtractor({"claimed_amount_ngn": "5000", "currency": "NGN"})
    client = make_client(txs=[tx_ada, tx_bola, tx_chidi], extractor=ext)

    # First check with no distinguishing ID -> NOT CONFIRMED with question
    r0 = client.post(
        "/api/verify",
        json={"expected_amount_ngn": "5000", "raw_alert_text": "Paid ₦5,000", "window_minutes": 30},
    )
    assert r0.status_code == 200
    assert r0.json()["verdict"] == "NOT CONFIRMED"
    assert r0.json()["question"]

    # Resolve #1 via email hint -> PAID for Ada
    r1 = client.post(
        "/api/verify",
        json={
            "expected_amount_ngn": "5000",
            "raw_alert_text": "Paid ₦5,000",
            "clarification_hint": "ada.obi@example.com",
            "window_minutes": 30,
        },
    )
    assert r1.status_code == 200
    b1 = r1.json()
    assert b1["verdict"] == "PAID"
    assert b1["matched_transaction"]["reference"] == "T200000000000010"

    # Resolve #2 via full-name hint -> PAID for Bola
    r2 = client.post(
        "/api/verify",
        json={
            "expected_amount_ngn": "5000",
            "raw_alert_text": "Paid ₦5,000",
            "clarification_hint": "Bola Ade",
            "window_minutes": 30,
        },
    )
    assert r2.status_code == 200
    b2 = r2.json()
    assert b2["verdict"] == "PAID"
    assert b2["matched_transaction"]["reference"] == "T200000000000011"

    # Resolve #3 via reference hint -> PAID for Chidi
    r3 = client.post(
        "/api/verify",
        json={
            "expected_amount_ngn": "5000",
            "raw_alert_text": "Paid ₦5,000",
            "clarification_hint": "T200000000000012",
            "window_minutes": 30,
        },
    )
    assert r3.status_code == 200
    b3 = r3.json()
    assert b3["verdict"] == "PAID"
    assert b3["matched_transaction"]["reference"] == "T200000000000012"


def test_extracted_only_ref_404_falls_through_to_path_b(make_client) -> None:
    tx = make_tx("T200000000000020", amount=500000, email="ada.obi@example.com", first="Ada", last="Obi")
    ext = FakeExtractor(
        {
            "claimed_amount_ngn": "5000",
            "currency": "NGN",
            "sender_name": "Ada Obi",
            "possible_reference": "NIP000999888777",
        }
    )
    client = make_client(txs=[tx], extractor=ext)

    resp = client.post(
        "/api/verify",
        json={
            "expected_amount_ngn": "5000",
            "raw_alert_text": "₦5,000 from Ada Obi ref: NIP000999888777",
            "window_minutes": 30,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["verdict"] == "PAID"
    assert body["matched_transaction"]["reference"] == "T200000000000020"


def test_require_reference_for_paid_blocks_path_b(make_client) -> None:
    tx = make_tx("T200000000000030", amount=500000, email="ada.obi@example.com", first="Ada", last="Obi")
    ext = FakeExtractor({"claimed_amount_ngn": "5000", "currency": "NGN", "sender_email": "ada.obi@example.com"})
    client = make_client(txs=[tx], extractor=ext, require_reference_for_paid=True)

    resp = client.post(
        "/api/verify",
        json={"expected_amount_ngn": "5000", "raw_alert_text": "₦5,000 from ada.obi@example.com", "window_minutes": 30},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["verdict"] == "NOT CONFIRMED"
    assert body["require_reference_mode"] is True
    assert len(client.get("/api/sales").json()["claimed_sales"]) == 0
