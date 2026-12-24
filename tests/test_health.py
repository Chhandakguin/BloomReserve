"""Tests for the `/health` endpoint, degraded DB handling, and `get_db()`."""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import Engine, inspect, text

from app.db import session as db_session_module
from app.main import create_app


def test_health_endpoint_returns_ok(client: TestClient, db_engine: Engine) -> None:
    response = client.get("/health")
    assert response.status_code == 200

    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["service"] == "BloomReserve"
    assert payload["database"]["status"] == "ok"
    assert payload["database"]["dialect"] == "sqlite"

    # Confirm lifespan initialized all 5 locked schema tables.
    tables = set(inspect(db_engine).get_table_names())
    assert tables == {
        "workspaces",
        "harvest_lots",
        "buyers",
        "orders",
        "recovery_proposals",
    }


def test_health_endpoint_returns_503_when_db_unavailable(
    monkeypatch, db_engine: Engine, test_settings
) -> None:
    def _broken_probe(_engine: Engine) -> bool:
        raise RuntimeError("simulated database outage")

    monkeypatch.setattr("app.main.check_db_connection", _broken_probe)
    app = create_app(engine=db_engine, settings=test_settings)
    with TestClient(app) as test_client:
        response = test_client.get("/health")

    assert response.status_code == 503
    payload = response.json()
    assert payload["status"] == "degraded"
    assert payload["database"]["status"] == "unavailable"


def test_get_db_dependency_yields_usable_session_and_closes(
    monkeypatch, db_engine: Engine
) -> None:
    factory = db_session_module.create_session_factory(db_engine)
    monkeypatch.setattr(db_session_module, "get_session_factory", lambda: factory)

    gen = db_session_module.get_db()
    session = next(gen)
    try:
        assert session.execute(text("SELECT 1")).scalar_one() == 1
    finally:
        try:
            next(gen)
        except StopIteration:
            pass
