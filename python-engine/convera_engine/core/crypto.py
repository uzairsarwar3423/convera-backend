"""Cryptographic decryption (matching NestJS AES-256-GCM) and secret redaction utilities."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from convera_engine.core.errors import PermanentJobError

SENSITIVE_KEYS = frozenset(
    {
        "password",
        "userpassword",
        "ownerpassword",
        "encryptedsecrets",
        "authorization",
        "apikey",
        "apisecret",
    }
)


def decrypt_aes_gcm(payload: str, hex_key: str) -> str:
    """Decrypt `iv:authTag:ciphertext` (hex) produced by NestJS `encryptAesGcm`."""
    if not hex_key or len(hex_key) != 64:
        raise PermanentJobError(
            "CRYPTO_CONFIG_ERROR",
            "JOB_PAYLOAD_ENCRYPTION_KEY must be a 64-character hex string.",
        )

    parts = payload.split(":")
    if len(parts) != 3:
        raise PermanentJobError("INVALID_ENCRYPTED_PAYLOAD", "Malformed encrypted secret envelope.")

    try:
        iv = bytes.fromhex(parts[0])
        auth_tag = bytes.fromhex(parts[1])
        ciphertext = bytes.fromhex(parts[2])
        key = bytes.fromhex(hex_key)
        plaintext_bytes = AESGCM(key).decrypt(iv, ciphertext + auth_tag, None)
        return plaintext_bytes.decode("utf-8")
    except Exception as exc:
        raise PermanentJobError(
            "INVALID_ENCRYPTED_PAYLOAD", "Failed to decrypt transient secret payload."
        ) from exc


def sha256_file(path: Path) -> str:
    """Compute SHA-256 hex digest of a file in 64 KiB chunks."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(65536):
            digest.update(chunk)
    return digest.hexdigest()


def redact_sensitive(value: Any, depth: int = 0) -> Any:
    """Recursively mask sensitive fields prior to logging."""
    if depth > 8 or value is None:
        return value
    if isinstance(value, list):
        return [redact_sensitive(item, depth + 1) for item in value]
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for key, val in value.items():
            if str(key).lower() in SENSITIVE_KEYS:
                sanitized[key] = "[REDACTED]"
            else:
                sanitized[key] = redact_sensitive(val, depth + 1)
        return sanitized
    return value
