import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

from tokens import generate_opaque_token, hash_token, token_matches_hash, TOKEN_BYTES


def test_generated_token_has_expected_entropy():
    token = generate_opaque_token()
    # base64url with no padding: ceil(TOKEN_BYTES*8/6) chars, no '=' , no '+' or '/'.
    assert "=" not in token
    assert "+" not in token
    assert "/" not in token
    assert len(token) >= TOKEN_BYTES  # sanity floor, real length is base64-expanded


def test_tokens_are_unique():
    tokens = {generate_opaque_token() for _ in range(1000)}
    assert len(tokens) == 1000


def test_hash_is_deterministic_and_matches():
    token = generate_opaque_token()
    h1 = hash_token(token)
    h2 = hash_token(token)
    assert h1 == h2
    assert token_matches_hash(token, h1) is True


def test_wrong_token_does_not_match():
    token = generate_opaque_token()
    other = generate_opaque_token()
    assert token_matches_hash(other, hash_token(token)) is False


def test_hash_does_not_reveal_token():
    token = generate_opaque_token()
    h = hash_token(token)
    assert token not in h
