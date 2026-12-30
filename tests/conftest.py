"""Shared pytest fixtures for AlertCheck."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.shift import CheckpointFn
from tests.fakes import FakeExtractor, FakePaystack


@pytest.fixture
def make_settings(tmp_path: Path) -> Callable[..., Settings]:
    def _factory(
        *,
        pin: str | None = "4321",
        show_demo_pin: bool = True,
        require_reference_for_paid: bool = False,
        client_ip_source: str = "peer",
        db_name: str = "alertcheck_test.db",
    ) -> Settings:
        db_path = tmp_path / db_name
        return Settings(
            db_path=db_path,
            attendant_pin=pin,
            show_demo_pin=show_demo_pin,
            require_reference_for_paid=require_reference_for_paid,
            gemini_model="gemini-3.5-flash-lite",
            gateway_list_url="http://sprite.internal/v1/gateway/list",
            paystack_gateway_url=None,
            gemini_gateway_url=None,
            session_ttl_seconds=43200,
            session_secret_path=tmp_path / ".session_secret",
            client_ip_source=client_ip_source,
            attendant_pin_file=None,
            sprite_env_bin=None,
            security_probe_path=tmp_path / "security_probe_latest.json",
        )

    return _factory


@pytest.fixture
def make_client(make_settings: Callable[..., Settings]) -> Callable[..., TestClient]:
    def _factory(
        *,
        txs: list[dict[str, Any]] | None = None,
        verify_overrides: dict[str, dict[str, Any]] | None = None,
        extractor: Any | None = None,
        pin: str | None = "4321",
        require_reference_for_paid: bool = False,
        client_ip_source: str = "peer",
        checkpoint_fn: CheckpointFn | None = None,
        authenticated: bool = True,
        domain: str = "test",
        db_name: str = "alertcheck_test.db",
    ) -> TestClient:
        settings = make_settings(
            pin=pin,
            require_reference_for_paid=require_reference_for_paid,
            client_ip_source=client_ip_source,
            db_name=db_name,
        )
        ps = FakePaystack(txs=txs or [], verify_overrides=verify_overrides, domain=domain)
        ext = extractor or FakeExtractor()
        app = create_app(settings=settings, paystack=ps, extractor=ext, checkpoint_fn=checkpoint_fn)
        client = TestClient(app)
        if authenticated and pin:
            resp = client.post("/api/auth/login", json={"pin": pin})
            assert resp.status_code == 200
        return client

    return _factory


@pytest.fixture
def authed_client(make_client: Callable[..., TestClient]) -> TestClient:
    return make_client(authenticated=True)
