"""Shim <-> Entra half of the double-hop proxy (DESIGN-oauth-entra-dcr-shim.md §4 steps
2, 5). The shim is a normal confidential OAuth client to Entra, using the ONE static
upstream app (terraform/entra_shim.tf: azuread_application.shim_upstream) — never a
per-device app.
"""
from __future__ import annotations

import time
import urllib.parse

import httpx
import jwt

from config import Settings


class EntraTokenError(Exception):
    pass


def build_authorize_url(settings: Settings, upstream_state: str, upstream_code_challenge: str) -> str:
    """Shim -> Entra /authorize (step 2). The shim runs its OWN PKCE handshake with
    Entra here, independent of the device's PKCE challenge — see §4's "double-hop"
    note. offline_access is required or Entra issues no refresh token (§8)."""
    params = {
        "client_id": settings.entra_upstream_client_id,
        "response_type": "code",
        "redirect_uri": settings.shim_callback_url,
        "scope": settings.entra_scope,
        "state": upstream_state,
        "code_challenge": upstream_code_challenge,
        "code_challenge_method": "S256",
    }
    return f"{settings.entra_authorize_url}?{urllib.parse.urlencode(params)}"


def exchange_code_for_tokens(settings: Settings, code: str, upstream_code_verifier: str) -> dict:
    """Step 5: shim -> Entra /token, confidential client (client_secret + PKCE both),
    exchanging the code from the callback for a real Entra access_token + refresh_token."""
    data = {
        "client_id": settings.entra_upstream_client_id,
        "client_secret": settings.entra_upstream_client_secret,
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": settings.shim_callback_url,
        "code_verifier": upstream_code_verifier,
        "scope": settings.entra_scope,
    }
    resp = httpx.post(settings.entra_token_url, data=data, timeout=10.0)
    if resp.status_code != 200:
        raise EntraTokenError(f"Entra token exchange failed: {resp.status_code} {resp.text}")
    return resp.json()


def refresh_entra_tokens(settings: Settings, entra_refresh_token: str) -> dict:
    """Used on every opaque-token refresh (§6) — this is also the moment Entra
    re-evaluates App Role assignment, which is what makes bounded role-change
    propagation work, PROVIDED the caller re-extracts claims from the response (see
    routes_token.py) rather than reusing the previously cached roles."""
    data = {
        "client_id": settings.entra_upstream_client_id,
        "client_secret": settings.entra_upstream_client_secret,
        "grant_type": "refresh_token",
        "refresh_token": entra_refresh_token,
        "scope": settings.entra_scope,
    }
    resp = httpx.post(settings.entra_token_url, data=data, timeout=10.0)
    if resp.status_code != 200:
        raise EntraTokenError(f"Entra refresh failed: {resp.status_code} {resp.text}")
    return resp.json()


_jwks_client_cache: dict[str, jwt.PyJWKClient] = {}


def _jwks_client(settings: Settings) -> jwt.PyJWKClient:
    jwks_url = (
        f"https://login.microsoftonline.com/{settings.entra_tenant_id}/discovery/v2.0/keys"
    )
    client = _jwks_client_cache.get(jwks_url)
    if client is None:
        client = jwt.PyJWKClient(jwks_url)
        _jwks_client_cache[jwks_url] = client
    return client


def extract_claims(settings: Settings, entra_access_token: str) -> dict:
    """Verify the Entra access token's signature via Entra's JWKS and pull sub/roles/exp.
    Called on BOTH the initial exchange and every refresh — this is the load-bearing
    "re-extracted on every exchange" rule from §6, implemented as one shared code path
    so it can't drift between the two call sites.

    identity.tf forces requested_access_token_version = 2 on the resource app, so `aud`
    is the bare application (client) ID — NOT the `api://<client_id>` URI form that a
    v1.0-format token would carry. Hit live 2026-07-22: after fixing the issuer (same
    v1/v2 confusion, one layer up), this was the very next failure —
    jwt.InvalidAudienceError — for exactly the same underlying reason.
    """
    signing_key = _jwks_client(settings).get_signing_key_from_jwt(entra_access_token)
    claims = jwt.decode(
        entra_access_token,
        signing_key.key,
        algorithms=["RS256"],
        audience=settings.entra_resource_app_id,
        issuer=f"https://login.microsoftonline.com/{settings.entra_tenant_id}/v2.0",
        options={"require": ["exp", "sub"]},
    )
    return {
        "sub": claims.get("oid", claims.get("sub")),
        "upn": claims.get("preferred_username") or claims.get("upn"),
        "roles": claims.get("roles", []),
        "exp": claims.get("exp", int(time.time())),
    }
