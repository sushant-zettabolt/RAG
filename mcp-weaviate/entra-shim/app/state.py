"""Server-side state/session correlation for the double-hop PKCE proxy.

DESIGN-oauth-entra-dcr-shim.md §4 step 2 stores the device's original PKCE
challenge/state/redirect_uri under a shim-generated session key; §8 requires `state` to
be generated and validated server-side at both hops (RFC 9700 mix-up/injection
protection), and §8 requires the consent interstitial's "Continue" action to be bound to
that same session key (CSRF protection), not a bare link.

Pure in-memory-shape logic here — the actual store (Postgres) lives in db.py. This module
only defines what a session key looks like and how it's validated, so it's testable
without a database.
"""
import hmac
import secrets

SESSION_KEY_BYTES = 32


def generate_session_key() -> str:
    """One key correlates: the device's original /authorize request (§4 step 2), the
    Entra round trip, the consent interstitial (§5/§8), and the shim's own auth code
    (§4 step 6). Unguessable — this is the anti-CSRF/anti-mix-up binding, not a
    convenience ID."""
    return secrets.token_urlsafe(SESSION_KEY_BYTES)


def session_key_matches(candidate: str, expected: str) -> bool:
    """Constant-time compare — used to validate the consent interstitial's Continue
    action and the Entra callback's correlation, both security boundaries."""
    if not candidate or not expected:
        return False
    return hmac.compare_digest(candidate, expected)


def generate_upstream_state() -> str:
    """The `state` value the shim sends to Entra at hop 2 (§4 step 2) — independent of,
    and not to be confused with, the device's own `state` at hop 1. Validated on the
    way back at the callback (§4 step 4) before anything else happens, per §8's RFC 9700
    mitigation."""
    return secrets.token_urlsafe(SESSION_KEY_BYTES)
