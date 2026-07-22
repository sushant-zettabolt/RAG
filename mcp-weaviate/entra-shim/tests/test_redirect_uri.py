import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import pytest
from redirect_uri import (
    is_valid_loopback_redirect_uri,
    matches_registered,
    validate_redirect_uris,
)


@pytest.mark.parametrize("uri", [
    "http://127.0.0.1:8080/cb",
    "http://127.0.0.1:1/cb",
    "http://[::1]:8080/cb",
    # Confirmed live 2026-07-22 against Claude Code's actual MCP OAuth client: it sends
    # `localhost`, not a raw IP literal. Accepted despite RFC 8252 §7.3's preference for
    # IP literals, since rejecting it breaks the real client this exists to serve.
    "http://localhost:8080/cb",
    "http://localhost:1/cb",
])
def test_valid_loopback_accepted(uri):
    assert is_valid_loopback_redirect_uri(uri) is True


@pytest.mark.parametrize("uri", [
    "https://127.0.0.1:8080/cb",  # not http
    "https://localhost:8080/cb",  # not http
    "http://10.0.0.5:8080/cb",  # not loopback
    "http://evil.com/cb",
    "http://127.0.0.1/cb",  # no port
    "http://localhost/cb",  # no port
    "not-a-uri",
    "",
    "http://user:pass@127.0.0.1:8080/cb",  # embedded credentials
    "http://user:pass@localhost:8080/cb",  # embedded credentials
    "http://127.0.0.1:8080/cb#frag",  # fragment
])
def test_invalid_redirect_uris_rejected(uri):
    assert is_valid_loopback_redirect_uri(uri) is False


def test_validate_redirect_uris_raises_on_bad_entry():
    with pytest.raises(ValueError):
        validate_redirect_uris(["http://127.0.0.1:8080/cb", "http://evil.com:8080/cb"])


def test_validate_redirect_uris_raises_on_empty_list():
    with pytest.raises(ValueError):
        validate_redirect_uris([])


def test_validate_redirect_uris_passes_for_all_valid():
    validate_redirect_uris([
        "http://127.0.0.1:8080/cb",
        "http://[::1]:9090/cb",
        "http://localhost:9091/cb",
    ])


def test_matches_registered_exact():
    assert matches_registered("http://localhost:3118/callback", ["http://localhost:3118/callback"])


def test_matches_registered_port_flexible_for_loopback():
    # RFC 8252 §7.3: any port must be allowed at request time for loopback URIs —
    # Claude Code binds an ephemeral callback port per session.
    assert matches_registered("http://localhost:9999/callback", ["http://localhost:3118/callback"])
    assert matches_registered("http://127.0.0.1:1234/cb", ["http://127.0.0.1:5678/cb"])


def test_matches_registered_host_and_path_still_strict():
    # Only the PORT is flexible — host and path must still match exactly.
    assert not matches_registered("http://127.0.0.1:3118/callback", ["http://localhost:3118/callback"])
    assert not matches_registered("http://localhost:3118/other", ["http://localhost:3118/callback"])


def test_matches_registered_non_loopback_never_flexible():
    assert not matches_registered("http://evil.com:3118/callback", ["http://localhost:3118/callback"])
    assert not matches_registered("http://localhost:3118/callback", ["http://evil.com:3118/callback"])
