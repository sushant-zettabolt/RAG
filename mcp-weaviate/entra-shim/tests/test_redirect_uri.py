import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import pytest
from redirect_uri import is_valid_loopback_redirect_uri, validate_redirect_uris


@pytest.mark.parametrize("uri", [
    "http://127.0.0.1:8080/cb",
    "http://127.0.0.1:1/cb",
    "http://[::1]:8080/cb",
])
def test_valid_loopback_accepted(uri):
    assert is_valid_loopback_redirect_uri(uri) is True


@pytest.mark.parametrize("uri", [
    "http://localhost:8080/cb",  # RFC 8252 §7.3: localhost hostname explicitly rejected
    "https://127.0.0.1:8080/cb",  # not http
    "http://10.0.0.5:8080/cb",  # not loopback
    "http://evil.com/cb",
    "http://127.0.0.1/cb",  # no port
    "not-a-uri",
    "",
    "http://user:pass@127.0.0.1:8080/cb",  # embedded credentials
    "http://127.0.0.1:8080/cb#frag",  # fragment
])
def test_invalid_redirect_uris_rejected(uri):
    assert is_valid_loopback_redirect_uri(uri) is False


def test_validate_redirect_uris_raises_on_bad_entry():
    with pytest.raises(ValueError):
        validate_redirect_uris(["http://127.0.0.1:8080/cb", "http://localhost:8080/cb"])


def test_validate_redirect_uris_raises_on_empty_list():
    with pytest.raises(ValueError):
        validate_redirect_uris([])


def test_validate_redirect_uris_passes_for_all_valid():
    validate_redirect_uris(["http://127.0.0.1:8080/cb", "http://[::1]:9090/cb"])
