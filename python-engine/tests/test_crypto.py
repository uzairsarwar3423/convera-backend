"""Tests for AES-256-GCM secret envelope decryption and log redaction."""

from __future__ import annotations

import os

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from convera_engine.core.crypto import decrypt_aes_gcm, redact_sensitive
from convera_engine.core.errors import PermanentJobError


def test_decrypt_aes_gcm_roundtrip_matches_nestjs_format() -> None:
    key = os.urandom(32)
    hex_key = key.hex()
    iv = os.urandom(12)
    plaintext = "SecretPDFPass#2026"
    combined = AESGCM(key).encrypt(iv, plaintext.encode("utf-8"), None)
    ciphertext, auth_tag = combined[:-16], combined[-16:]

    envelope = f"{iv.hex()}:{auth_tag.hex()}:{ciphertext.hex()}"
    assert decrypt_aes_gcm(envelope, hex_key) == plaintext


def test_decrypt_aes_gcm_rejects_tampered_payload() -> None:
    hex_key = os.urandom(32).hex()
    with pytest.raises(PermanentJobError):
        decrypt_aes_gcm("00" * 12 + ":" + "11" * 16 + ":" + "22" * 8, hex_key)


def test_redact_sensitive_masks_passwords_recursively() -> None:
    data = {
        "jobId": "job-1",
        "options": {"userPassword": "abc", "preset": "balanced"},
        "encryptedSecrets": {"userPassword": "deadbeef"},
    }
    redacted = redact_sensitive(data)
    assert redacted["options"]["userPassword"] == "[REDACTED]"
    assert redacted["options"]["preset"] == "balanced"
    assert redacted["encryptedSecrets"] == "[REDACTED]"
