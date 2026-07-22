import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

import crypto


def make_kek() -> bytes:
    return AESGCM.generate_key(bit_length=crypto.KEK_BYTES * 8)


def test_roundtrip_access_and_refresh_tokens():
    kek = make_kek()
    record = crypto.new_encrypted_record("real-access-token", "real-refresh-token", kek)
    access, refresh = crypto.decrypt_record(record, kek)
    assert access == "real-access-token"
    assert refresh == "real-refresh-token"


def test_wrong_kek_fails_closed():
    kek = make_kek()
    wrong_kek = make_kek()
    record = crypto.new_encrypted_record("access", "refresh", kek)
    with pytest.raises(crypto.DecryptionError):
        crypto.decrypt_record(record, wrong_kek)


def test_tampered_ciphertext_detected():
    kek = make_kek()
    record = crypto.new_encrypted_record("access", "refresh", kek)
    # Flip a character in the access-token ciphertext — GCM must catch this, not decrypt
    # to garbage silently.
    tampered = record["access_token_ciphertext"]
    tampered = ("A" if tampered[0] != "A" else "B") + tampered[1:]
    record["access_token_ciphertext"] = tampered
    with pytest.raises(crypto.DecryptionError):
        crypto.decrypt_record(record, kek)


def test_each_record_gets_a_fresh_dek():
    kek = make_kek()
    r1 = crypto.new_encrypted_record("access", "refresh", kek)
    r2 = crypto.new_encrypted_record("access", "refresh", kek)
    # Same plaintext, same KEK, but different wrapped DEK/ciphertexts (fresh nonce+DEK
    # each time) — a DB leak of one record's key must not help decrypt another's.
    assert r1["wrapped_dek"] != r2["wrapped_dek"]
    assert r1["access_token_ciphertext"] != r2["access_token_ciphertext"]


def test_load_kek_from_env_roundtrip(monkeypatch):
    import base64
    kek = make_kek()
    monkeypatch.setenv("SHIM_KEK_B64", base64.b64encode(kek).decode())
    loaded = crypto.load_kek_from_env()
    assert loaded == kek


def test_load_kek_from_env_missing_raises(monkeypatch):
    monkeypatch.delenv("SHIM_KEK_B64", raising=False)
    with pytest.raises(RuntimeError):
        crypto.load_kek_from_env()


def test_load_kek_from_env_wrong_length_raises(monkeypatch):
    import base64
    monkeypatch.setenv("SHIM_KEK_B64", base64.b64encode(b"too-short").decode())
    with pytest.raises(RuntimeError):
        crypto.load_kek_from_env()
