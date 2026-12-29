"""PIN guard, session cookie, health endpoint, and brute-force throttle tests."""

from __future__ import annotations


def test_health_is_public(make_client) -> None:
    client = make_client(authenticated=False)
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "service": "alertcheck"}


def test_unauthenticated_api_endpoints_return_401(make_client) -> None:
    client = make_client(authenticated=False)

    r_verify = client.post("/api/verify", json={"expected_amount_ngn": "5000"})
    assert r_verify.status_code == 401

    r_sales = client.get("/api/sales")
    assert r_sales.status_code == 401


def test_login_throttle_five_wrong_sixth_returns_429(make_client) -> None:
    client = make_client(authenticated=False, pin="4321")

    for _ in range(5):
        r = client.post("/api/auth/login", json={"pin": "0000"})
        assert r.status_code == 401

    r6 = client.post("/api/auth/login", json={"pin": "4321"})
    assert r6.status_code == 429
    detail = r6.json()["detail"]
    assert detail["retry_after"] >= 1


def test_login_and_logout_lifecycle(make_client) -> None:
    client = make_client(authenticated=False, pin="4321")

    assert client.get("/api/session").json()["authenticated"] is False

    r_in = client.post("/api/auth/login", json={"pin": "4321"})
    assert r_in.status_code == 200
    assert r_in.json()["authenticated"] is True
    assert "httponly" in r_in.headers.get("set-cookie", "").lower()

    assert client.get("/api/session").json()["authenticated"] is True
    assert client.get("/api/sales").status_code == 200

    r_out = client.post("/api/auth/logout")
    assert r_out.status_code == 200
    assert client.get("/api/sales").status_code == 401
