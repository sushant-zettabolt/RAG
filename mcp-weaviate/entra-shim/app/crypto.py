"""Envelope encryption for the real Entra access/refresh tokens held in the device
registry (DESIGN-oauth-entra-dcr-shim.md §6).

Why envelope, not a single key: this table centralizes live refresh tokens for every
device of every employee in the org — the single highest-value target in the system. A
per-record data-encryption key (DEK) limits blast radius to one record if a DEK ever
leaked in isolation, and the DEK itself is wrapped by a key-encryption key (KEK) that
lives in Key Vault (terraform/entra_shim.tf: azurerm_key_vault_secret.shim_kek), never in
the same store as the encrypted data. The KEK is injected into this process via env var
at container start (Key Vault secret reference, see mcp.tf's existing pattern for
weaviate-key/jina-key) — this module never talks to Key Vault directly.

AES-256-GCM: authenticated encryption, so a tampered ciphertext is detected (raises)
rather than silently decrypting to garbage.
"""
import base64
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

KEK_BYTES = 32  # AES-256
DEK_BYTES = 32
NONCE_BYTES = 12  # 96-bit, standard for GCM


class DecryptionError(Exception):
    """Ciphertext failed authentication (tampered, wrong key, or corrupted)."""


def generate_dek() -> bytes:
    return AESGCM.generate_key(bit_length=DEK_BYTES * 8)


def wrap_dek(dek: bytes, kek: bytes) -> str:
    """Encrypt a per-record DEK under the KEK. Returns base64(nonce || ciphertext)."""
    aesgcm = AESGCM(kek)
    nonce = os.urandom(NONCE_BYTES)
    wrapped = aesgcm.encrypt(nonce, dek, None)
    return base64.b64encode(nonce + wrapped).decode("ascii")


def unwrap_dek(wrapped_dek_b64: str, kek: bytes) -> bytes:
    aesgcm = AESGCM(kek)
    raw = base64.b64decode(wrapped_dek_b64)
    nonce, wrapped = raw[:NONCE_BYTES], raw[NONCE_BYTES:]
    try:
        return aesgcm.decrypt(nonce, wrapped, None)
    except Exception as exc:  # cryptography raises InvalidTag
        raise DecryptionError("KEK unwrap failed") from exc


def encrypt_with_dek(plaintext: str, dek: bytes) -> str:
    """Encrypt one field (e.g. an Entra refresh_token) under its record's DEK. Returns
    base64(nonce || ciphertext)."""
    aesgcm = AESGCM(dek)
    nonce = os.urandom(NONCE_BYTES)
    ct = aesgcm.encrypt(nonce, plaintext.encode("utf-8"), None)
    return base64.b64encode(nonce + ct).decode("ascii")


def decrypt_with_dek(ciphertext_b64: str, dek: bytes) -> str:
    aesgcm = AESGCM(dek)
    raw = base64.b64decode(ciphertext_b64)
    nonce, ct = raw[:NONCE_BYTES], raw[NONCE_BYTES:]
    try:
        return aesgcm.decrypt(nonce, ct, None).decode("utf-8")
    except Exception as exc:
        raise DecryptionError("DEK decrypt failed") from exc


def new_encrypted_record(access_token: str, refresh_token: str, kek: bytes) -> dict:
    """Mint a fresh per-record DEK, encrypt both real Entra tokens under it, and return
    what the device registry stores: the wrapped DEK plus both ciphertexts. Called once
    at initial token exchange and again on every refresh (the DEK is rotated each time,
    since a fresh refresh_token is a fresh secret worth a fresh key)."""
    dek = generate_dek()
    return {
        "wrapped_dek": wrap_dek(dek, kek),
        "access_token_ciphertext": encrypt_with_dek(access_token, dek),
        "refresh_token_ciphertext": encrypt_with_dek(refresh_token, dek),
    }


def decrypt_record(record: dict, kek: bytes) -> tuple[str, str]:
    """Inverse of new_encrypted_record. Returns (access_token, refresh_token)."""
    dek = unwrap_dek(record["wrapped_dek"], kek)
    access_token = decrypt_with_dek(record["access_token_ciphertext"], dek)
    refresh_token = decrypt_with_dek(record["refresh_token_ciphertext"], dek)
    return access_token, refresh_token


def load_kek_from_env(var_name: str = "SHIM_KEK_B64") -> bytes:
    """The KEK arrives as a base64 env var (Key Vault secret reference at container
    start — see terraform/entra_shim.tf). Fails loudly and immediately if missing or the
    wrong length; a silently-wrong KEK is worse than a crash at startup."""
    raw = os.environ.get(var_name)
    if not raw:
        raise RuntimeError(f"{var_name} is not set — refusing to start without a KEK")
    kek = base64.b64decode(raw)
    if len(kek) != KEK_BYTES:
        raise RuntimeError(f"{var_name} decodes to {len(kek)} bytes, expected {KEK_BYTES}")
    return kek
