import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

from state import generate_session_key, session_key_matches, generate_upstream_state


def test_session_keys_unique():
    keys = {generate_session_key() for _ in range(500)}
    assert len(keys) == 500


def test_session_key_matches_itself():
    key = generate_session_key()
    assert session_key_matches(key, key) is True


def test_session_key_mismatch_rejected():
    a, b = generate_session_key(), generate_session_key()
    assert session_key_matches(a, b) is False


def test_empty_or_missing_rejected():
    key = generate_session_key()
    assert session_key_matches("", key) is False
    assert session_key_matches(key, "") is False
    assert session_key_matches(None, key) is False
    assert session_key_matches(key, None) is False


def test_upstream_state_distinct_from_session_key():
    # Not the same value space semantically, but both should be present/unguessable.
    session_key = generate_session_key()
    upstream_state = generate_upstream_state()
    assert session_key != upstream_state
