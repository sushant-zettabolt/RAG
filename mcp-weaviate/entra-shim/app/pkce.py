"""PKCE S256 verification (RFC 7636).

Pure, dependency-free, and used at BOTH hops of the double-hop proxy (device<->shim,
shim<->Entra) — see DESIGN-oauth-entra-dcr-shim.md §4/§8. `plain` is not supported: the
design's own security mitigations require S256 only.
"""
import base64
import hashlib
import hmac


def compute_s256_challenge(code_verifier: str) -> str:
    """RFC 7636 §4.2: BASE64URL-ENCODE(SHA256(ASCII(code_verifier))), no padding."""
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def verify_pkce(code_verifier: str, code_challenge: str, code_challenge_method: str) -> bool:
    """True iff code_verifier hashes (S256) to code_challenge. Anything but S256 fails
    closed — this is a security control, not a compatibility shim for `plain`."""
    if code_challenge_method != "S256":
        return False
    if not code_verifier or not code_challenge:
        return False
    try:
        computed = compute_s256_challenge(code_verifier)
    except (UnicodeEncodeError, ValueError):
        return False
    # Constant-time compare: this is a security boundary, not a cache-key lookup.
    return hmac.compare_digest(computed, code_challenge)
