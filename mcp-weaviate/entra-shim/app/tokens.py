"""Opaque bearer token generation + hashing (DESIGN-oauth-entra-dcr-shim.md §6).

Tokens are CSPRNG, >=256 bits, base64url, carrying no embedded structure — purely a
lookup key into the device registry. Only a hash is ever stored; the raw value is
returned to the caller exactly once, at mint time, and never persisted.
"""
import hashlib
import hmac
import secrets

TOKEN_BYTES = 32  # 256 bits


def generate_opaque_token() -> str:
    """CSPRNG token, base64url, no padding. Not decodable to anything meaningful."""
    return secrets.token_urlsafe(TOKEN_BYTES)


def hash_token(raw_token: str) -> str:
    """SHA-256 hex digest, stored in the DB in place of the raw token — same principle
    as password/session storage. A DB read alone never yields a usable bearer token."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def token_matches_hash(raw_token: str, stored_hash: str) -> bool:
    """Constant-time comparison against a stored hash."""
    return hmac.compare_digest(hash_token(raw_token), stored_hash)
