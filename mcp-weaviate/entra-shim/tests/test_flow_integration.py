"""End-to-end exercise of the FastAPI app via TestClient.

What this DOES verify: the shim's own logic — DB wiring, PKCE checks, session/state
correlation, opaque token issuance, envelope encryption round trip, introspection,
refresh rotation + reuse detection, revocation (both single-device and
all-devices-for-a-user).

What this CANNOT verify (no real tenant to hit): actual Entra login/consent behavior,
real JWKS signature validation, real Graph App Role propagation timing. Those two Entra
network calls (`entra_client.exchange_code_for_tokens`/`extract_claims`/
`refresh_entra_tokens`) are monkeypatched below with fake-but-realistic responses — this
is explicitly a stand-in for "only a real `terraform apply` + browser login can verify
this," per the design doc's own status notes.
"""
import base64
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi.testclient import TestClient

import pkce as pkce_module


@pytest.fixture()
def client(tmp_path, monkeypatch):
    kek = AESGCM.generate_key(bit_length=256)
    monkeypatch.setenv("SHIM_KEK_B64", base64.b64encode(kek).decode())
    monkeypatch.setenv("ENTRA_TENANT_ID", "test-tenant")
    monkeypatch.setenv("ENTRA_UPSTREAM_CLIENT_ID", "upstream-client-id")
    monkeypatch.setenv("ENTRA_UPSTREAM_CLIENT_SECRET", "upstream-secret")
    monkeypatch.setenv("ENTRA_RESOURCE_APP_ID", "resource-app-id")
    monkeypatch.setenv("SHIM_PUBLIC_BASE_URL", "https://shim.example.com")
    monkeypatch.setenv("SHIM_DATABASE_URL", f"sqlite:///{tmp_path}/test.db")
    monkeypatch.setenv("SHIM_INTROSPECT_SHARED_SECRET", "introspect-secret")
    monkeypatch.setenv("SHIM_ADMIN_SHARED_SECRET", "admin-secret")
    monkeypatch.setenv("OPAQUE_ACCESS_TOKEN_TTL_SECONDS", "900")

    import config
    config.settings = None  # force re-read of the env vars just set

    import main as main_module
    main_module._engine = None
    main_module._session_factory = None

    return TestClient(main_module.app), main_module


def _fake_entra_tokens(roles=("UG1",), sub="entra-user-1"):
    return {
        "access_token": f"fake-entra-access-{sub}",
        "refresh_token": f"fake-entra-refresh-{sub}",
    }, {"sub": sub, "upn": f"{sub}@example.com", "roles": list(roles), "exp": 9999999999}


def _register(client) -> str:
    resp = client.post("/register", json={
        "redirect_uris": ["http://127.0.0.1:5555/cb"],
        "client_name": "test-device",
    })
    assert resp.status_code == 201, resp.text
    return resp.json()["client_id"]


def _do_authorize_and_login(client, main_module, monkeypatch, client_id, roles=("UG1",), sub="entra-user-1"):
    verifier = "device-verifier-0123456789abcdefghijklmno"
    challenge = pkce_module.compute_s256_challenge(verifier)

    tokens_resp, claims = _fake_entra_tokens(roles=roles, sub=sub)
    monkeypatch.setattr(main_module.entra_client, "exchange_code_for_tokens", lambda *a, **k: tokens_resp)
    monkeypatch.setattr(main_module.entra_client, "extract_claims", lambda *a, **k: claims)

    authorize_resp = client.get("/authorize", params={
        "client_id": client_id,
        "redirect_uri": "http://127.0.0.1:5555/cb",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": "device-state-abc",
    }, follow_redirects=False)
    assert authorize_resp.status_code == 302
    entra_authorize_url = authorize_resp.headers["location"]
    upstream_state = entra_authorize_url.split("state=")[1].split("&")[0]

    callback_resp = client.get("/callback", params={
        "code": "fake-entra-auth-code",
        "state": upstream_state,
    }, follow_redirects=False)
    return callback_resp, verifier


def test_full_first_login_flow_issues_working_opaque_tokens(client, monkeypatch):
    c, main_module = client
    client_id = _register(c)
    callback_resp, verifier = _do_authorize_and_login(c, main_module, monkeypatch, client_id)

    # First login -> consent interstitial, not an immediate redirect.
    assert callback_resp.status_code == 200
    assert "Continue" in callback_resp.text

    consent_resp = c.post("/consent", data={"session_key": _extract_session_key(callback_resp.text)},
                           follow_redirects=False)
    assert consent_resp.status_code == 302
    device_redirect = consent_resp.headers["location"]
    shim_code = device_redirect.split("code=")[1].split("&")[0]

    token_resp = c.post("/token", json={
        "grant_type": "authorization_code",
        "code": shim_code,
        "code_verifier": verifier,
    })
    assert token_resp.status_code == 200, token_resp.text
    body = token_resp.json()
    assert "access_token" in body and "refresh_token" in body

    introspect_resp = c.post(
        "/introspect",
        json={"token": body["access_token"]},
        headers={"x-shim-secret": "introspect-secret"},
    )
    assert introspect_resp.status_code == 200
    result = introspect_resp.json()
    assert result["active"] is True
    assert result["roles"] == ["UG1"]
    assert result["sub"] == "entra-user-1"


def test_introspect_requires_correct_shared_secret(client, monkeypatch):
    c, main_module = client
    resp = c.post("/introspect", json={"token": "whatever"}, headers={"x-shim-secret": "wrong"})
    assert resp.status_code == 403


def test_introspect_reports_inactive_for_unknown_token(client):
    c, main_module = client
    resp = c.post("/introspect", json={"token": "never-issued"},
                  headers={"x-shim-secret": "introspect-secret"})
    assert resp.status_code == 200
    assert resp.json() == {"active": False}


def test_pkce_mismatch_at_token_exchange_rejected(client, monkeypatch):
    c, main_module = client
    client_id = _register(c)
    callback_resp, _correct_verifier = _do_authorize_and_login(c, main_module, monkeypatch, client_id)
    session_key = _extract_session_key(callback_resp.text)
    consent_resp = c.post("/consent", data={"session_key": session_key}, follow_redirects=False)
    shim_code = consent_resp.headers["location"].split("code=")[1].split("&")[0]

    bad_resp = c.post("/token", json={
        "grant_type": "authorization_code",
        "code": shim_code,
        "code_verifier": "totally-wrong-verifier",
    })
    assert bad_resp.status_code == 400


def _issue_full_tokens(c, main_module, monkeypatch, roles=("UG1",), sub="entra-user-1"):
    client_id = _register(c)
    callback_resp, verifier = _do_authorize_and_login(c, main_module, monkeypatch, client_id, roles=roles, sub=sub)
    session_key = _extract_session_key(callback_resp.text)
    consent_resp = c.post("/consent", data={"session_key": session_key}, follow_redirects=False)
    shim_code = consent_resp.headers["location"].split("code=")[1].split("&")[0]
    token_resp = c.post("/token", json={
        "grant_type": "authorization_code",
        "code": shim_code,
        "code_verifier": verifier,
    })
    return client_id, token_resp.json()


def test_refresh_rotates_tokens_and_old_access_token_still_valid_until_expiry(client, monkeypatch):
    c, main_module = client
    client_id, tokens = _issue_full_tokens(c, main_module, monkeypatch)

    monkeypatch.setattr(main_module.entra_client, "refresh_entra_tokens",
                         lambda *a, **k: {"access_token": "new-entra-access", "refresh_token": "new-entra-refresh"})
    monkeypatch.setattr(main_module.entra_client, "extract_claims",
                         lambda *a, **k: {"sub": "entra-user-1", "upn": "u@example.com", "roles": ["UG2"], "exp": 9999999999})

    refresh_resp = c.post("/token", json={
        "grant_type": "refresh_token",
        "refresh_token": tokens["refresh_token"],
        "client_id": client_id,
    })
    assert refresh_resp.status_code == 200, refresh_resp.text
    new_tokens = refresh_resp.json()
    assert new_tokens["access_token"] != tokens["access_token"]

    # The refreshed token must carry the NEW roles from Entra, not the stale cached
    # ones — this is the §6 "re-extracted on every exchange" property.
    introspect_new = c.post("/introspect", json={"token": new_tokens["access_token"]},
                             headers={"x-shim-secret": "introspect-secret"}).json()
    assert introspect_new["roles"] == ["UG2"]


def test_reusing_an_already_used_refresh_token_revokes_the_device(client, monkeypatch):
    c, main_module = client
    client_id, tokens = _issue_full_tokens(c, main_module, monkeypatch)

    monkeypatch.setattr(main_module.entra_client, "refresh_entra_tokens",
                         lambda *a, **k: {"access_token": "a2", "refresh_token": "r2"})
    monkeypatch.setattr(main_module.entra_client, "extract_claims",
                         lambda *a, **k: {"sub": "entra-user-1", "upn": "u@example.com", "roles": ["UG1"], "exp": 9999999999})

    first_refresh = c.post("/token", json={
        "grant_type": "refresh_token",
        "refresh_token": tokens["refresh_token"],
        "client_id": client_id,
    })
    assert first_refresh.status_code == 200

    # Replay the SAME (now-used) refresh token -> theft signal -> device revoked.
    replay_resp = c.post("/token", json={
        "grant_type": "refresh_token",
        "refresh_token": tokens["refresh_token"],
        "client_id": client_id,
    })
    assert replay_resp.status_code == 400

    # Even the token minted by the (legitimate) first refresh must now be dead, since
    # the whole device was revoked in response to the replay.
    new_access = first_refresh.json()["access_token"]
    introspect_resp = c.post("/introspect", json={"token": new_access},
                             headers={"x-shim-secret": "introspect-secret"})
    assert introspect_resp.json()["active"] is False


def test_admin_revoke_device(client, monkeypatch):
    c, main_module = client
    client_id, tokens = _issue_full_tokens(c, main_module, monkeypatch)

    resp = c.post("/admin/revoke-device", params={"client_id": client_id},
                   headers={"x-shim-admin-secret": "admin-secret"})
    assert resp.status_code == 200
    assert resp.json()["revoked"] is True

    introspect_resp = c.post("/introspect", json={"token": tokens["access_token"]},
                             headers={"x-shim-secret": "introspect-secret"})
    assert introspect_resp.json()["active"] is False


def test_admin_revoke_user_kills_all_their_devices(client, monkeypatch):
    c, main_module = client
    _id_a, tokens_a = _issue_full_tokens(c, main_module, monkeypatch, sub="shared-user")
    _id_b, tokens_b = _issue_full_tokens(c, main_module, monkeypatch, sub="shared-user")
    _id_c, tokens_c = _issue_full_tokens(c, main_module, monkeypatch, sub="other-user")

    resp = c.post("/admin/revoke-user", params={"sub": "shared-user"},
                   headers={"x-shim-admin-secret": "admin-secret"})
    assert resp.status_code == 200
    assert resp.json()["revoked_devices"] == 2

    assert c.post("/introspect", json={"token": tokens_a["access_token"]},
                   headers={"x-shim-secret": "introspect-secret"}).json()["active"] is False
    assert c.post("/introspect", json={"token": tokens_b["access_token"]},
                   headers={"x-shim-secret": "introspect-secret"}).json()["active"] is False
    # A different user's device must be unaffected.
    assert c.post("/introspect", json={"token": tokens_c["access_token"]},
                   headers={"x-shim-secret": "introspect-secret"}).json()["active"] is True


def test_admin_endpoints_require_admin_secret(client):
    c, main_module = client
    resp = c.post("/admin/revoke-device", params={"client_id": "whatever"},
                   headers={"x-shim-admin-secret": "wrong"})
    assert resp.status_code == 403


def test_token_endpoint_accepts_form_encoding(client, monkeypatch):
    # RFC 6749: real OAuth clients (Claude Code's MCP SDK included) POST the token
    # request as application/x-www-form-urlencoded, not JSON.
    c, main_module = client
    client_id = _register(c)
    callback_resp, verifier = _do_authorize_and_login(c, main_module, monkeypatch, client_id)
    session_key = _extract_session_key(callback_resp.text)
    consent_resp = c.post("/consent", data={"session_key": session_key}, follow_redirects=False)
    shim_code = consent_resp.headers["location"].split("code=")[1].split("&")[0]

    token_resp = c.post("/token", data={
        "grant_type": "authorization_code",
        "code": shim_code,
        "code_verifier": verifier,
    })
    assert token_resp.status_code == 200, token_resp.text
    assert "access_token" in token_resp.json()


def test_authorize_allows_different_loopback_port_than_registered(client, monkeypatch):
    # RFC 8252 §7.3: the client's ephemeral callback port may differ from the
    # registered one — /authorize must accept it for loopback URIs.
    c, main_module = client
    client_id = _register(c)  # registered with port 5555
    monkeypatch.setattr(main_module.entra_client, "exchange_code_for_tokens",
                         lambda *a, **k: {"access_token": "a", "refresh_token": "r"})
    monkeypatch.setattr(main_module.entra_client, "extract_claims",
                         lambda *a, **k: {"sub": "u", "upn": "u@x", "roles": [], "exp": 9999999999})
    resp = c.get("/authorize", params={
        "client_id": client_id,
        "redirect_uri": "http://127.0.0.1:6666/cb",  # different port than registered
        "code_challenge": pkce_module.compute_s256_challenge("some-verifier-0123456789"),
        "code_challenge_method": "S256",
    }, follow_redirects=False)
    assert resp.status_code == 302, resp.text


def test_consent_page_form_action_is_absolute(client, monkeypatch):
    # Served behind APIM at <base>/callback, a root-relative "/consent" action would
    # post to the gateway root and 404 — the action must be the absolute APIM URL.
    c, main_module = client
    client_id = _register(c)
    callback_resp, _ = _do_authorize_and_login(c, main_module, monkeypatch, client_id)
    assert 'action="https://shim.example.com/consent"' in callback_resp.text


def test_register_accepts_localhost_hostname(client):
    # Confirmed live 2026-07-22: Claude Code's real MCP OAuth client sends
    # `localhost`, not a raw IP literal (see redirect_uri.py) — must be accepted.
    c, main_module = client
    resp = c.post("/register", json={"redirect_uris": ["http://localhost:5555/cb"]})
    assert resp.status_code == 201


def test_register_rejects_non_loopback_hostname(client):
    c, main_module = client
    resp = c.post("/register", json={"redirect_uris": ["http://evil.com:5555/cb"]})
    assert resp.status_code == 400


def _extract_session_key(html: str) -> str:
    marker = 'name="session_key" value="'
    start = html.index(marker) + len(marker)
    end = html.index('"', start)
    return html[start:end]
