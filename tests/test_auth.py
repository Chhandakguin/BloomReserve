"""Authorization, signed session, role-switching, and workspace isolation tests (BR05, BR11)."""

from __future__ import annotations

import base64
import json
import time
import uuid

from fastapi import Depends
from fastapi.testclient import TestClient
from pydantic import SecretStr
import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.auth.dependencies import require_buyer, require_farmer
from app.auth.tokens import (
    SessionContext,
    SessionRole,
    TokenExpiredError,
    TokenInvalidError,
    create_session_token,
    verify_session_token,
)
from app.config import Settings
from app.db.models import Workspace, WorkspaceMode
from app.main import create_app


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _mint_demo(client: TestClient, role: str | None = None) -> dict:
    body = {"role": role} if role is not None else None
    resp = client.post("/api/sessions/demo", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_create_demo_session_creates_isolated_workspaces_and_httponly_cookie(
    client: TestClient, db_session: Session, test_settings: Settings
) -> None:
    resp_a = client.post("/api/sessions/demo")
    assert resp_a.status_code == 201
    data_a = resp_a.json()
    assert data_a["role"] == "farmer"
    assert data_a["mode"] == "demo_isolated"
    assert data_a["token_type"] == "bearer"
    assert data_a["access_token"]

    set_cookie = resp_a.headers.get("set-cookie", "")
    assert test_settings.session_cookie_name in set_cookie
    assert "httponly" in set_cookie.lower()

    resp_b = client.post("/api/sessions/demo", json={"role": "buyer"})
    assert resp_b.status_code == 201
    data_b = resp_b.json()
    assert data_b["role"] == "buyer"
    assert data_b["workspace_id"] != data_a["workspace_id"]

    ws_a = db_session.get(Workspace, uuid.UUID(data_a["workspace_id"]))
    ws_b = db_session.get(Workspace, uuid.UUID(data_b["workspace_id"]))
    assert ws_a is not None and ws_a.mode == WorkspaceMode.DEMO_ISOLATED.value
    assert ws_b is not None and ws_b.mode == WorkspaceMode.DEMO_ISOLATED.value


def test_demo_session_rejects_invalid_role_or_client_workspace_id(
    client: TestClient,
) -> None:
    resp_bad_role = client.post("/api/sessions/demo", json={"role": "admin"})
    assert resp_bad_role.status_code == 422

    resp_extra_ws = client.post(
        "/api/sessions/demo",
        json={"role": "farmer", "workspace_id": str(uuid.uuid4())},
    )
    assert resp_extra_ws.status_code == 422


def test_session_auth_via_bearer_and_httponly_cookie(
    db_engine: Engine, test_settings: Settings
) -> None:
    app = create_app(engine=db_engine, settings=test_settings)
    with TestClient(app) as c:
        created = _mint_demo(c, role="farmer")
        token = created["access_token"]

        # Cookie auth (TestClient automatically sends the Set-Cookie from /sessions/demo)
        me_cookie = c.get("/api/sessions/me")
        assert me_cookie.status_code == 200
        assert me_cookie.json()["workspace_id"] == created["workspace_id"]
        assert me_cookie.json()["role"] == "farmer"

        # Malformed Authorization header must fail closed even when a valid cookie exists.
        bad_header = c.get(
            "/api/sessions/me", headers={"Authorization": "Basic dXNlcjpwYXNz"}
        )
        assert bad_header.status_code == 401

        # Clear cookies and authenticate solely via Bearer token.
        c.cookies.clear()
        unauth = c.get("/api/sessions/me")
        assert unauth.status_code == 401

        me_bearer = c.get(
            "/api/sessions/me", headers={"Authorization": f"Bearer {token}"}
        )
        assert me_bearer.status_code == 200
        assert me_bearer.json()["workspace_id"] == created["workspace_id"]


def test_tampered_alg_none_and_wrong_key_tokens_rejected(
    client: TestClient, test_settings: Settings
) -> None:
    created = _mint_demo(client, role="buyer")
    token = created["access_token"]
    header_b64, payload_b64, sig_b64 = token.split(".")

    # 1. Tamper with payload (attempt buyer -> farmer escalation without valid signature)
    raw_payload = json.loads(
        base64.urlsafe_b64decode(payload_b64 + "=" * (-len(payload_b64) % 4))
    )
    raw_payload["role"] = "farmer"
    tampered_payload_b64 = _b64url(
        json.dumps(raw_payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    tampered_token = f"{header_b64}.{tampered_payload_b64}.{sig_b64}"
    client.cookies.clear()
    resp = client.get(
        "/api/sessions/me", headers={"Authorization": f"Bearer {tampered_token}"}
    )
    assert resp.status_code == 401

    # 2. Tamper with signature
    bad_sig = ("A" if sig_b64[0] != "A" else "B") + sig_b64[1:]
    resp = client.get(
        "/api/sessions/me",
        headers={"Authorization": f"Bearer {header_b64}.{payload_b64}.{bad_sig}"},
    )
    assert resp.status_code == 401

    # 3. Algorithm confusion (`alg: none`)
    none_header_b64 = _b64url(
        json.dumps({"alg": "none", "typ": "JWT"}, separators=(",", ":")).encode("utf-8")
    )
    alg_none_token = f"{none_header_b64}.{payload_b64}."
    resp = client.get(
        "/api/sessions/me", headers={"Authorization": f"Bearer {alg_none_token}"}
    )
    assert resp.status_code == 401

    # 4. Signed with a different secret key
    forged_token, _ = create_session_token(
        workspace_id=uuid.UUID(created["workspace_id"]),
        role=SessionRole.FARMER,
        mode=WorkspaceMode.DEMO_ISOLATED,
        secret_key=b"completely-different-attacker-signing-key",
        ttl_seconds=3600,
    )
    resp = client.get(
        "/api/sessions/me", headers={"Authorization": f"Bearer {forged_token}"}
    )
    assert resp.status_code == 401


def test_expired_and_future_tokens_rejected(
    client: TestClient, db_session: Session, test_settings: Settings
) -> None:
    ws = Workspace(mode=WorkspaceMode.DEMO_ISOLATED.value)
    db_session.add(ws)
    db_session.commit()

    past_iat = int(time.time()) - 7200
    expired_token, _ = create_session_token(
        workspace_id=ws.id,
        role=SessionRole.FARMER,
        mode=WorkspaceMode.DEMO_ISOLATED,
        secret_key=test_settings.get_session_signing_key(),
        ttl_seconds=3600,
        now_ts=past_iat,
    )
    with pytest.raises(TokenExpiredError):
        verify_session_token(
            expired_token, secret_key=test_settings.get_session_signing_key()
        )

    client.cookies.clear()
    headers = {"Authorization": f"Bearer {expired_token}"}
    assert client.get("/api/sessions/me", headers=headers).status_code == 401
    assert (
        client.post(
            "/api/sessions/demo/switch-role", json={"role": "buyer"}, headers=headers
        ).status_code
        == 401
    )
    assert client.get(f"/api/workspaces/{ws.id}", headers=headers).status_code == 401

    # Future-dated iat token must also be rejected
    future_token, _ = create_session_token(
        workspace_id=ws.id,
        role=SessionRole.FARMER,
        mode=WorkspaceMode.DEMO_ISOLATED,
        secret_key=test_settings.get_session_signing_key(),
        ttl_seconds=3600,
        now_ts=int(time.time()) + 600,
    )
    with pytest.raises(TokenInvalidError):
        verify_session_token(
            future_token, secret_key=test_settings.get_session_signing_key()
        )


def test_token_for_nonexistent_or_mismatched_mode_workspace_rejected(
    client: TestClient, db_session: Session, test_settings: Settings
) -> None:
    # Nonexistent workspace_id
    ghost_token, _ = create_session_token(
        workspace_id=uuid.uuid4(),
        role=SessionRole.FARMER,
        mode=WorkspaceMode.DEMO_ISOLATED,
        secret_key=test_settings.get_session_signing_key(),
        ttl_seconds=3600,
    )
    client.cookies.clear()
    assert (
        client.get(
            "/api/sessions/me", headers={"Authorization": f"Bearer {ghost_token}"}
        ).status_code
        == 401
    )

    # DB workspace is farmer_live, but token claims demo_isolated
    live_ws = Workspace(mode=WorkspaceMode.FARMER_LIVE.value)
    db_session.add(live_ws)
    db_session.commit()

    mismatched_mode_token, _ = create_session_token(
        workspace_id=live_ws.id,
        role=SessionRole.FARMER,
        mode=WorkspaceMode.DEMO_ISOLATED,
        secret_key=test_settings.get_session_signing_key(),
        ttl_seconds=3600,
    )
    assert (
        client.get(
            "/api/sessions/me",
            headers={"Authorization": f"Bearer {mismatched_mode_token}"},
        ).status_code
        == 401
    )


def test_demo_role_switching_stays_in_same_workspace_and_caps_expiry(
    client: TestClient,
) -> None:
    created = _mint_demo(client, role="farmer")
    ws_id = created["workspace_id"]
    orig_exp = created["expires_at"]
    token_farmer = created["access_token"]

    client.cookies.clear()
    switch_to_buyer = client.post(
        "/api/sessions/demo/switch-role",
        json={"role": "buyer"},
        headers={"Authorization": f"Bearer {token_farmer}"},
    )
    assert switch_to_buyer.status_code == 200
    buyer_data = switch_to_buyer.json()
    assert buyer_data["workspace_id"] == ws_id
    assert buyer_data["role"] == "buyer"
    assert buyer_data["mode"] == "demo_isolated"
    assert buyer_data["expires_at"] <= orig_exp

    # Switch back to farmer in the same workspace
    switch_to_farmer = client.post(
        "/api/sessions/demo/switch-role",
        json={"role": "farmer"},
        headers={"Authorization": f"Bearer {buyer_data['access_token']}"},
    )
    assert switch_to_farmer.status_code == 200
    assert switch_to_farmer.json()["workspace_id"] == ws_id
    assert switch_to_farmer.json()["role"] == "farmer"

    # Reject attempting to inject another workspace_id or invalid role into switch-role
    assert (
        client.post(
            "/api/sessions/demo/switch-role",
            json={"role": "buyer", "workspace_id": str(uuid.uuid4())},
            headers={"Authorization": f"Bearer {token_farmer}"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/sessions/demo/switch-role",
            json={"role": "admin"},
            headers={"Authorization": f"Bearer {token_farmer}"},
        ).status_code
        == 422
    )


def test_role_switching_forbidden_for_farmer_live_workspace(
    client: TestClient, db_session: Session, test_settings: Settings
) -> None:
    live_ws = Workspace(mode=WorkspaceMode.FARMER_LIVE.value)
    db_session.add(live_ws)
    db_session.commit()

    live_token, _ = create_session_token(
        workspace_id=live_ws.id,
        role=SessionRole.FARMER,
        mode=WorkspaceMode.FARMER_LIVE,
        secret_key=test_settings.get_session_signing_key(),
        ttl_seconds=3600,
    )
    client.cookies.clear()
    resp = client.post(
        "/api/sessions/demo/switch-role",
        json={"role": "buyer"},
        headers={"Authorization": f"Bearer {live_token}"},
    )
    assert resp.status_code == 403


def test_role_gated_dependencies_reject_unauthorized_role_escalation(
    db_engine: Engine, test_settings: Settings
) -> None:
    app = create_app(engine=db_engine, settings=test_settings)

    @app.get("/_test/farmer-only")
    def farmer_only(session: SessionContext = Depends(require_farmer)) -> dict:
        return {"workspace_id": str(session.workspace_id), "role": session.role.value}

    @app.get("/_test/buyer-only")
    def buyer_only(session: SessionContext = Depends(require_buyer)) -> dict:
        return {"workspace_id": str(session.workspace_id), "role": session.role.value}

    with TestClient(app) as c:
        farmer = _mint_demo(c, role="farmer")
        farmer_headers = {"Authorization": f"Bearer {farmer['access_token']}"}
        c.cookies.clear()

        assert c.get("/_test/farmer-only", headers=farmer_headers).status_code == 200
        assert c.get("/_test/buyer-only", headers=farmer_headers).status_code == 403

        # Switch to buyer within same demo workspace
        buyer = c.post(
            "/api/sessions/demo/switch-role",
            json={"role": "buyer"},
            headers=farmer_headers,
        ).json()
        buyer_headers = {"Authorization": f"Bearer {buyer['access_token']}"}
        c.cookies.clear()

        assert c.get("/_test/buyer-only", headers=buyer_headers).status_code == 200
        assert c.get("/_test/farmer-only", headers=buyer_headers).status_code == 403


def test_cross_workspace_access_and_forged_x_workspace_id_header_rejected(
    client: TestClient,
) -> None:
    session_a = _mint_demo(client, role="farmer")
    session_b = _mint_demo(client, role="farmer")

    ws_a = session_a["workspace_id"]
    ws_b = session_b["workspace_id"]
    headers_a = {"Authorization": f"Bearer {session_a['access_token']}"}
    client.cookies.clear()

    # Own workspace succeeds
    own = client.get(f"/api/workspaces/{ws_a}", headers=headers_a)
    assert own.status_code == 200
    assert own.json()["id"] == ws_a

    # Other workspace is forbidden (403)
    cross = client.get(f"/api/workspaces/{ws_b}", headers=headers_a)
    assert cross.status_code == 403

    # Spoofing X-Workspace-Id header must never override the signed session
    spoof_headers = {**headers_a, "X-Workspace-Id": ws_b}
    me = client.get("/api/sessions/me", headers=spoof_headers)
    assert me.status_code == 200
    assert me.json()["workspace_id"] == ws_a

    assert client.get(f"/api/workspaces/{ws_b}", headers=spoof_headers).status_code == 403

    switched = client.post(
        "/api/sessions/demo/switch-role",
        json={"role": "buyer"},
        headers=spoof_headers,
    )
    assert switched.status_code == 200
    assert switched.json()["workspace_id"] == ws_a


def test_production_requires_strong_non_placeholder_session_secret() -> None:
    for bad_secret in ("", "replace-with-strong-random-secret", "too-short-secret"):
        prod = Settings(
            app_env="production",
            session_secret_key=SecretStr(bad_secret),
        )
        with pytest.raises(RuntimeError):
            prod.get_session_signing_key()

    strong_prod = Settings(
        app_env="production",
        session_secret_key=SecretStr("x" * 32),
    )
    assert strong_prod.get_session_signing_key() == (b"x" * 32)


def test_malformed_and_malleated_base64url_tokens_rejected(
    client: TestClient,
) -> None:
    created = _mint_demo(client, role="farmer")
    header_b64, payload_b64, sig_b64 = created["access_token"].split(".")
    client.cookies.clear()

    malleated_tokens = [
        f"{header_b64}.{payload_b64}.{sig_b64}!!!",
        f"{header_b64}.{payload_b64}.{sig_b64}=",
        f"{header_b64}.{payload_b64}.{sig_b64}===",
        f"{header_b64}.{payload_b64}.!{sig_b64}",
        f"{header_b64}=.{payload_b64}.{sig_b64}",
        f"{header_b64}.{payload_b64}=.{sig_b64}",
    ]
    for bad_token in malleated_tokens:
        resp = client.get(
            "/api/sessions/me", headers={"Authorization": f"Bearer {bad_token}"}
        )
        assert resp.status_code == 401, f"Expected 401 for {bad_token!r}, got {resp.status_code}"


@pytest.mark.parametrize(
    ("app_env", "secret"),
    [
        ("production", ""),
        ("production", "replace-with-strong-random-secret"),
        ("production", "short-prod-secret-20chars"),
        ("development", ""),
        ("development", "replace-with-strong-random-secret"),
        ("development", "too-short"),
    ],
)
def test_startup_fails_fast_when_signing_key_invalid_outside_test_mode(
    db_engine: Engine, app_env: str, secret: str
) -> None:
    bad_settings = Settings(
        app_env=app_env,  # type: ignore[arg-type]
        database_url="sqlite:///:memory:",
        session_secret_key=SecretStr(secret),
    )
    app = create_app(engine=db_engine, settings=bad_settings)
    with pytest.raises(RuntimeError):
        with TestClient(app):
            pass


def test_development_accepts_stable_configured_signing_key(
    db_engine: Engine,
) -> None:
    dev_settings = Settings(
        app_env="development",
        database_url="sqlite:///:memory:",
        session_secret_key=SecretStr("stable-dev-signing-key-123456"),
    )
    app = create_app(engine=db_engine, settings=dev_settings)
    with TestClient(app) as c:
        assert c.get("/health").status_code == 200
        resp = c.post("/api/sessions/demo")
        assert resp.status_code == 201
        cookie_hdr = resp.headers.get("set-cookie", "").lower()
        assert "httponly" in cookie_hdr
        assert "samesite=lax" in cookie_hdr
        assert "secure" not in cookie_hdr


def test_production_cookie_sets_httponly_samesite_and_secure(
    db_engine: Engine,
) -> None:
    prod_settings = Settings(
        app_env="production",
        database_url="sqlite:///:memory:",
        session_secret_key=SecretStr("p" * 32),
    )
    app = create_app(engine=db_engine, settings=prod_settings)
    with TestClient(app) as c:
        demo_resp = c.post("/api/sessions/demo")
        assert demo_resp.status_code == 201
        demo_cookie = demo_resp.headers.get("set-cookie", "").lower()
        assert "httponly" in demo_cookie
        assert "samesite=lax" in demo_cookie
        assert "secure" in demo_cookie

        token = demo_resp.json()["access_token"]
        switch_resp = c.post(
            "/api/sessions/demo/switch-role",
            json={"role": "buyer"},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert switch_resp.status_code == 200
        switch_cookie = switch_resp.headers.get("set-cookie", "").lower()
        assert "httponly" in switch_cookie
        assert "samesite=lax" in switch_cookie
        assert "secure" in switch_cookie
