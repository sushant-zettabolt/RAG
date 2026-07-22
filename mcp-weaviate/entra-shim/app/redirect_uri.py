"""redirect_uri validation for POST /register (DESIGN-oauth-entra-dcr-shim.md §8).

RFC 8252 §7.3: only literal loopback IP forms are safe for a native app's redirect —
NOT the `localhost` hostname, which is subject to DNS-resolution edge cases (a
misconfigured resolver or /etc/hosts entry can point `localhost` somewhere else). Only
`127.0.0.1` and `::1` are accepted here; a client asking for `http://localhost:PORT/cb`
is rejected, not silently accepted.
"""
from urllib.parse import urlparse

_ALLOWED_LOOPBACK_HOSTS = {"127.0.0.1", "::1"}


def is_valid_loopback_redirect_uri(redirect_uri: str) -> bool:
    try:
        parsed = urlparse(redirect_uri)
    except ValueError:
        return False
    if parsed.scheme != "http":
        return False
    if parsed.hostname not in _ALLOWED_LOOPBACK_HOSTS:
        return False
    if not parsed.port:
        return False
    # No embedded credentials, no fragment tricks.
    if parsed.username or parsed.password or parsed.fragment:
        return False
    return True


def validate_redirect_uris(redirect_uris: list[str]) -> None:
    """Raises ValueError on the first invalid entry. Empty list is also invalid — a
    device registration with no redirect_uri can't complete a browser round trip."""
    if not redirect_uris:
        raise ValueError("redirect_uris must contain at least one loopback URI")
    for uri in redirect_uris:
        if not is_valid_loopback_redirect_uri(uri):
            raise ValueError(
                f"redirect_uri {uri!r} rejected: only http://127.0.0.1:<port>/... or "
                f"http://[::1]:<port>/... are accepted (RFC 8252 §7.3 — not 'localhost')"
            )
