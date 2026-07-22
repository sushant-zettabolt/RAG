"""redirect_uri validation for POST /register (DESIGN-oauth-entra-dcr-shim.md §8).

RFC 8252 §7.3 recommends literal loopback IP forms over the `localhost` hostname (DNS-
resolution edge cases: a misconfigured resolver or /etc/hosts entry could point
`localhost` elsewhere). This was originally enforced strictly — only `127.0.0.1`/`::1`,
rejecting `localhost` outright.

**Corrected 2026-07-22 against a real client**: Claude Code's actual MCP OAuth client
sends `http://localhost:<port>/callback`, not a raw IP literal — confirmed live, not
guessed (`SDK auth failed: ... redirect_uri 'http://localhost:PORT/callback' rejected`).
This matches common real-world native-app OAuth client behavior generally (many
loopback-flow implementations use `localhost` for simplicity). Rejecting it per the
strict RFC recommendation means the feature doesn't work with the client it exists to
serve, so `localhost` is accepted alongside the two IP literals. The rest of the
validation (http-only, requires a port, no embedded credentials/fragment) still stands.
"""
from urllib.parse import urlparse

_ALLOWED_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}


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


def matches_registered(candidate: str, registered: list[str]) -> bool:
    """Is `candidate` acceptable at /authorize time, given what was registered?

    RFC 8252 §7.3: "The authorization server MUST allow any port to be specified at the
    time of the request for loopback IP redirect URIs" — native clients bind an
    ephemeral port per session, so the port registered at /register time and the port
    used at /authorize time legitimately differ. Claude Code does exactly this (caught
    in the 2026-07-22 pipeline trace: exact-match would 400 whenever the client's
    callback port changed between sessions). Hostname and path must still match
    exactly; only the port is flexible, and only between two valid loopback URIs.
    """
    if candidate in registered:
        return True
    if not is_valid_loopback_redirect_uri(candidate):
        return False
    cand = urlparse(candidate)
    for reg in registered:
        if not is_valid_loopback_redirect_uri(reg):
            continue
        parsed = urlparse(reg)
        if cand.hostname == parsed.hostname and cand.path == parsed.path:
            return True
    return False


def validate_redirect_uris(redirect_uris: list[str]) -> None:
    """Raises ValueError on the first invalid entry. Empty list is also invalid — a
    device registration with no redirect_uri can't complete a browser round trip."""
    if not redirect_uris:
        raise ValueError("redirect_uris must contain at least one loopback URI")
    for uri in redirect_uris:
        if not is_valid_loopback_redirect_uri(uri):
            raise ValueError(
                f"redirect_uri {uri!r} rejected: only http://127.0.0.1:<port>/..., "
                f"http://[::1]:<port>/..., or http://localhost:<port>/... are accepted"
            )
