"""Tests for the `/health` endpoint and FastAPI startup."""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import Engine, inspect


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
