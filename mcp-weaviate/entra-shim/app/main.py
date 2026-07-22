"""FastAPI orchestration layer. Deliberately thin: all security-critical decisions
(PKCE verification, token hashing, envelope crypto, refresh rotation/reuse-detection,
redirect_uri validation) live in separately unit-tested modules — see pkce.py,
tokens.py, crypto.py, rotation.py, redirect_uri.py, state.py. This file wires HTTP
requests to those modules and to db.py; it should not contain security decisions of its
own beyond "which module do I call".

Endpoint map (see DESIGN-oauth-entra-dcr-shim.md §4):
  POST /register    - RFC 7591 DCR
  GET  /authorize    - device -> shim leg of the double-hop PKCE proxy
  GET  /callback      - Entra -> shim redirect target
  GET  /consent, POST /consent - the shim's own per-device consent interstitial (§5, §8)
  POST /token         - device code+verifier exchange, and refresh grant
  POST /introspect    - internal only (not routed through the public APIM API - see
                         terraform/entra_shim.tf); shared-secret protected
  POST /admin/revoke-device, /admin/revoke-user - internal only, shared-secret protected
"""
from __future__ import annotations

import datetime as dt
import json
import os
import secrets
import urllib.parse

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel
from sqlalchemy import select

import consent as consent_module
import db
import entra_client
import pkce
# Aliased: /authorize's `redirect_uri` query parameter would otherwise shadow the
# module name inside that handler.
import redirect_uri as redirect_uri_policy
import rotation
import tokens as tokens_module
from config import get_settings
from crypto import decrypt_record, load_kek_from_env, new_encrypted_record
from state import generate_session_key, generate_upstream_state

app = FastAPI(title="Entra DCR shim")

_engine = None
_session_factory = None


def get_session_factory():
    global _engine, _session_factory
    if _session_factory is None:
        settings = get_settings()
        _engine = db.make_engine(settings.database_url)
        db.init_schema(_engine)
        _session_factory = db.make_session_factory(_engine)
    return _session_factory


def get_kek() -> bytes:
    return load_kek_from_env()


# --------------------------------------------------------------------------- /register
class RegisterRequest(BaseModel):
    redirect_uris: list[str]
    client_name: str | None = None
    token_endpoint_auth_method: str | None = None


@app.post("/register")
def register(body: RegisterRequest):
    try:
        redirect_uri_policy.validate_redirect_uris(body.redirect_uris)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    settings = get_settings()
    client_id = db.new_client_id()
    now = db.now_utc()
    expires = now + dt.timedelta(days=settings.registration_expiry_days)

    with get_session_factory()() as s:
        device = db.Device(
            client_id=client_id,
            redirect_uris_json=json.dumps(body.redirect_uris),
            created_at=now,
            registration_expires_at=expires,
        )
        s.add(device)
        db.audit(s, "register", client_id=client_id, detail=body.client_name)
        s.commit()

    return JSONResponse(
        status_code=201,
        content={
            "client_id": client_id,
            "redirect_uris": body.redirect_uris,
            # §8: device-facing client is always public/PKCE-only, regardless of request.
            "token_endpoint_auth_method": "none",
            "client_id_issued_at": int(now.timestamp()),
            "client_secret_expires_at": 0,
        },
    )


# -------------------------------------------------------------------------- /authorize
@app.get("/authorize")
def authorize(
    client_id: str,
    redirect_uri: str,
    code_challenge: str,
    code_challenge_method: str,
    state: str | None = None,
):
    if code_challenge_method != "S256":
        raise HTTPException(status_code=400, detail="only S256 is supported")

    settings = get_settings()
    with get_session_factory()() as s:
        device = s.get(db.Device, client_id)
        if device is None or device.revoked:
            raise HTTPException(status_code=400, detail="unknown or revoked client_id")
        registered_uris = json.loads(device.redirect_uris_json)
        # Port-flexible for loopback URIs per RFC 8252 §7.3 — the client's ephemeral
        # callback port may differ from the one registered (see redirect_uri.py).
        if not redirect_uri_policy.matches_registered(redirect_uri, registered_uris):
            raise HTTPException(status_code=400, detail="redirect_uri not registered")

        session_key = generate_session_key()
        upstream_state = generate_upstream_state()
        # The shim runs its OWN PKCE handshake with Entra (§4 note under step 9) —
        # generate a fresh verifier/challenge pair for that leg, independent of the
        # device's challenge stored below. Persisted server-side (not encoded into
        # `state`, which must stay opaque) until the callback consumes it.
        upstream_verifier = secrets.token_urlsafe(32)
        upstream_challenge = pkce.compute_s256_challenge(upstream_verifier)

        auth_session = db.AuthSession(
            session_key=session_key,
            client_id=client_id,
            device_code_challenge=code_challenge,
            device_code_challenge_method=code_challenge_method,
            device_redirect_uri=redirect_uri,
            device_state=state,
            upstream_state=upstream_state,
            upstream_verifier=upstream_verifier,
            expires_at=db.now_utc() + dt.timedelta(minutes=10),
        )
        s.add(auth_session)
        s.commit()

    url = entra_client.build_authorize_url(settings, upstream_state, upstream_challenge)
    return RedirectResponse(url, status_code=302)


# --------------------------------------------------------------------------- /callback
@app.get("/callback")
def callback(code: str, state: str):
    settings = get_settings()
    with get_session_factory()() as s:
        row = s.execute(
            select(db.AuthSession).where(db.AuthSession.upstream_state == state)
        ).scalar_one_or_none()
        if row is None or row.consumed or db.ensure_aware(row.expires_at) < db.now_utc():
            raise HTTPException(status_code=400, detail="invalid or expired state")
        row.consumed = True

        try:
            token_response = entra_client.exchange_code_for_tokens(
                settings, code, row.upstream_verifier  # type: ignore[attr-defined]
            )
        except entra_client.EntraTokenError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        claims = entra_client.extract_claims(settings, token_response["access_token"])

        # A missing refresh_token means offline_access wasn't actually granted — fail
        # with a diagnosable 502, not a KeyError->500 (pipeline trace, 2026-07-22).
        entra_refresh_token = token_response.get("refresh_token")
        if not entra_refresh_token:
            raise HTTPException(
                status_code=502,
                detail="Entra returned no refresh_token — offline_access consent missing?",
            )

        device = s.get(db.Device, row.client_id)
        kek = get_kek()
        record = new_encrypted_record(
            token_response["access_token"], entra_refresh_token, kek
        )
        device.wrapped_dek = record["wrapped_dek"]
        device.access_token_ciphertext = record["access_token_ciphertext"]
        device.refresh_token_ciphertext = record["refresh_token_ciphertext"]
        device.entra_access_expires_at = dt.datetime.fromtimestamp(claims["exp"], dt.timezone.utc)
        device.sub = claims["sub"]
        device.upn = claims["upn"]
        device.roles_json = json.dumps(claims["roles"])

        db.audit(s, "login", client_id=row.client_id, sub=claims["sub"])
        s.commit()

        first_login = device.consent_given_at is None

    if first_login:
        # §5/§8: the shim's own per-device consent, CSRF-bound to this session_key.
        # The form action must be the ABSOLUTE APIM-routed URL: this page is served at
        # <base>/callback, and a root-relative "/consent" would post to the gateway
        # root (missing the /shim-oauth API prefix) -> 404 (pipeline trace, 2026-07-22).
        return HTMLResponse(consent_module.render_consent_page(
            row.session_key, row.client_id,
            action_url=f"{settings.shim_public_base_url}/consent",
        ))

    return _issue_shim_auth_code_and_redirect(row.session_key)


@app.post("/consent")
async def consent_submit(request: Request):
    form = await request.form()
    session_key = form.get("session_key")
    with get_session_factory()() as s:
        row = s.get(db.AuthSession, session_key)
        if row is None:
            raise HTTPException(status_code=400, detail="invalid session")
        device = s.get(db.Device, row.client_id)
        if device.consent_given_at is None:
            device.consent_given_at = db.now_utc()
            db.audit(s, "consent", client_id=row.client_id, sub=device.sub)
        s.commit()
    return _issue_shim_auth_code_and_redirect(session_key)


def _issue_shim_auth_code_and_redirect(session_key: str):
    settings = get_settings()
    with get_session_factory()() as s:
        row = s.get(db.AuthSession, session_key)
        if row is None:
            raise HTTPException(status_code=400, detail="invalid session")

        raw_code = tokens_module.generate_opaque_token()
        code_hash = tokens_module.hash_token(raw_code)
        s.add(db.ShimAuthCode(
            code_hash=code_hash,
            session_key=session_key,
            client_id=row.client_id,
            expires_at=db.now_utc() + dt.timedelta(seconds=settings.auth_code_ttl_seconds),
        ))
        s.commit()

        redirect_target = row.device_redirect_uri
        params = {"code": raw_code}
        if row.device_state:
            params["state"] = row.device_state
        url = f"{redirect_target}?{urllib.parse.urlencode(params)}"
    return RedirectResponse(url, status_code=302)


# ------------------------------------------------------------------------------ /token
class TokenRequest(BaseModel):
    grant_type: str
    code: str | None = None
    code_verifier: str | None = None
    refresh_token: str | None = None
    client_id: str | None = None


@app.post("/token")
async def token(request: Request):
    """RFC 6749 §4.1.3/§6: token requests arrive as application/x-www-form-urlencoded —
    that is what Claude Code's MCP SDK (and any standard OAuth client) actually sends.
    JSON is also accepted (unit tests, nonstandard clients). Caught in the 2026-07-22
    full-pipeline trace BEFORE it failed live: the original JSON-only Pydantic body
    would have 422'd the first real token exchange right after the callback fixes."""
    content_type = request.headers.get("content-type", "")
    if content_type.startswith("application/json"):
        raw = dict(await request.json())
    else:
        raw = dict(await request.form())
    body = TokenRequest(
        grant_type=str(raw.get("grant_type") or ""),
        code=raw.get("code"),
        code_verifier=raw.get("code_verifier"),
        refresh_token=raw.get("refresh_token"),
        client_id=raw.get("client_id"),
    )
    settings = get_settings()
    if body.grant_type == "authorization_code":
        return _handle_authorization_code_grant(settings, body)
    if body.grant_type == "refresh_token":
        return _handle_refresh_grant(settings, body)
    raise HTTPException(status_code=400, detail="unsupported grant_type")


def _handle_authorization_code_grant(settings, body: TokenRequest):
    if not body.code or not body.code_verifier:
        raise HTTPException(status_code=400, detail="code and code_verifier required")
    code_hash = tokens_module.hash_token(body.code)

    with get_session_factory()() as s:
        shim_code = s.get(db.ShimAuthCode, code_hash)
        if shim_code is None or shim_code.consumed or db.ensure_aware(shim_code.expires_at) < db.now_utc():
            raise HTTPException(status_code=400, detail="invalid_grant")
        shim_code.consumed = True

        auth_session = s.get(db.AuthSession, shim_code.session_key)
        if not pkce.verify_pkce(
            body.code_verifier,
            auth_session.device_code_challenge,
            auth_session.device_code_challenge_method,
        ):
            raise HTTPException(status_code=400, detail="invalid_grant: PKCE mismatch")

        device = s.get(db.Device, shim_code.client_id)
        access_raw = tokens_module.generate_opaque_token()
        refresh_raw = tokens_module.generate_opaque_token()
        device.opaque_access_token_hash = tokens_module.hash_token(access_raw)
        device.opaque_access_token_expires_at = db.now_utc() + dt.timedelta(
            seconds=settings.opaque_access_token_ttl_seconds
        )
        device.opaque_refresh_token_hash = tokens_module.hash_token(refresh_raw)
        s.commit()

    return {
        "access_token": access_raw,
        "token_type": "Bearer",
        "expires_in": settings.opaque_access_token_ttl_seconds,
        "refresh_token": refresh_raw,
    }


def _handle_refresh_grant(settings, body: TokenRequest):
    if not body.refresh_token or not body.client_id:
        raise HTTPException(status_code=400, detail="refresh_token and client_id required")
    presented_hash = tokens_module.hash_token(body.refresh_token)
    new_refresh_raw = tokens_module.generate_opaque_token()
    new_refresh_hash = tokens_module.hash_token(new_refresh_raw)

    with get_session_factory()() as s:
        outcome, device = db.process_refresh_token(s, body.client_id, presented_hash, new_refresh_hash)
        if outcome != rotation.RefreshOutcome.ROTATE:
            if outcome == rotation.RefreshOutcome.REUSE_DETECTED:
                db.audit(s, "reuse_detected", client_id=body.client_id, sub=device.sub if device else None)
            s.commit()
            raise HTTPException(status_code=400, detail="invalid_grant")

        kek = get_kek()
        entra_access, entra_refresh = decrypt_record(
            {
                "wrapped_dek": device.wrapped_dek,
                "access_token_ciphertext": device.access_token_ciphertext,
                "refresh_token_ciphertext": device.refresh_token_ciphertext,
            },
            kek,
        )
        try:
            refreshed = entra_client.refresh_entra_tokens(settings, entra_refresh)
        except entra_client.EntraTokenError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        # Re-extract claims on every refresh — the load-bearing step from §6 that makes
        # bounded role-change propagation real instead of a no-op.
        claims = entra_client.extract_claims(settings, refreshed["access_token"])
        # Entra MAY omit a new refresh_token on the refresh grant — the old one stays
        # valid in that case, so fall back to it instead of KeyError->500.
        new_entra_refresh = refreshed.get("refresh_token") or entra_refresh
        record = new_encrypted_record(refreshed["access_token"], new_entra_refresh, kek)
        device.wrapped_dek = record["wrapped_dek"]
        device.access_token_ciphertext = record["access_token_ciphertext"]
        device.refresh_token_ciphertext = record["refresh_token_ciphertext"]
        device.entra_access_expires_at = dt.datetime.fromtimestamp(claims["exp"], dt.timezone.utc)
        device.roles_json = json.dumps(claims["roles"])
        device.sub = claims["sub"]

        # device.opaque_refresh_token_hash was already rotated to new_refresh_hash by
        # db.process_refresh_token above (in the same locked transaction) — only the
        # access token is minted fresh here.
        new_access_raw = tokens_module.generate_opaque_token()
        device.opaque_access_token_hash = tokens_module.hash_token(new_access_raw)
        device.opaque_access_token_expires_at = db.now_utc() + dt.timedelta(
            seconds=settings.opaque_access_token_ttl_seconds
        )

        db.audit(s, "refresh", client_id=body.client_id, sub=claims["sub"])
        s.commit()

    return {
        "access_token": new_access_raw,
        "token_type": "Bearer",
        "expires_in": settings.opaque_access_token_ttl_seconds,
        "refresh_token": new_refresh_raw,
    }


# -------------------------------------------------------------------------- /introspect
# NOT routed through the public APIM API (see terraform/entra_shim.tf) — reachable only
# by APIM's own send-request policy call, which originates from APIM's IP, the only IP
# this container app's ingress allows (mirrors mcp.tf's ip_security_restriction pattern).
class IntrospectRequest(BaseModel):
    token: str


@app.post("/introspect")
def introspect(body: IntrospectRequest, x_shim_secret: str | None = Header(default=None)):
    settings = get_settings()
    if x_shim_secret != settings.introspect_shared_secret:
        raise HTTPException(status_code=403, detail="forbidden")

    presented_hash = tokens_module.hash_token(body.token)
    with get_session_factory()() as s:
        device = s.execute(
            select(db.Device).where(db.Device.opaque_access_token_hash == presented_hash)
        ).scalar_one_or_none()
        if (
            device is None
            or device.revoked
            or device.opaque_access_token_expires_at is None
            or db.ensure_aware(device.opaque_access_token_expires_at) < db.now_utc()
        ):
            return {"active": False}
        return {
            "active": True,
            "sub": device.sub,
            "roles": json.loads(device.roles_json or "[]"),
            "exp": int(db.ensure_aware(device.opaque_access_token_expires_at).timestamp()),
        }


# ------------------------------------------------------------------------------ /admin
# NOT routed through the public APIM API by default — see terraform/entra_shim.tf's
# admin API operations, gated behind their own shared secret (separate from
# introspect's). This is an implementation-level stopgap; §11 flags that a stronger
# admin-auth mechanism (Entra-authenticated admin identity) is a good next hardening
# step before wide production use.
@app.post("/admin/revoke-device")
def admin_revoke_device(client_id: str, x_shim_admin_secret: str | None = Header(default=None)):
    if x_shim_admin_secret != os.environ.get("SHIM_ADMIN_SHARED_SECRET"):
        raise HTTPException(status_code=403, detail="forbidden")
    with get_session_factory()() as s:
        changed = db.revoke_device(s, client_id, reason="admin_single_device")
        db.audit(s, "revoke_device", client_id=client_id)
        s.commit()
    return {"revoked": changed}


@app.post("/admin/revoke-user")
def admin_revoke_user(sub: str, x_shim_admin_secret: str | None = Header(default=None)):
    if x_shim_admin_secret != os.environ.get("SHIM_ADMIN_SHARED_SECRET"):
        raise HTTPException(status_code=403, detail="forbidden")
    with get_session_factory()() as s:
        count = db.revoke_all_devices_for_user(s, sub, reason="admin_offboarding")
        db.audit(s, "revoke_user", sub=sub, detail=f"{count} devices")
        s.commit()
    return {"revoked_devices": count}
