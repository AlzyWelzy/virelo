# SPDX-License-Identifier: AGPL-3.0-or-later
"""Encryption at rest for secrets stored in the database (OAuth tokens, SMTP passwords, TOTP seeds).

AES-256-GCM. Per-purpose keys are derived from the installation master key with HKDF, so a key for one
purpose ("workspace:<id>", "system", "totp") never decrypts another. The master key lives in a root-owned
file outside the database: a database dump alone does not reveal secrets.

Format: b"v1" + key_version(1 byte) + nonce(12) + ciphertext. Key rotation: add master.key.<n> files and
set the current version; old versions stay readable.
"""

from __future__ import annotations

import base64
import os
from functools import lru_cache
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from virelo.config import get_settings

MAGIC = b"v1"


@lru_cache
def _master_keys() -> dict[int, bytes]:
    d: Path = get_settings().secrets_dir
    keys: dict[int, bytes] = {}
    base = d / "master.key"
    if base.exists():
        keys[0] = base64.b64decode(base.read_text().strip())
    for p in d.glob("master.key.*"):
        suffix = p.name.rsplit(".", 1)[-1]
        if suffix.isdigit():
            keys[int(suffix)] = base64.b64decode(p.read_text().strip())
    if not keys:
        raise RuntimeError(f"No master key found in {d}; run install.sh")
    for v, k in keys.items():
        if len(k) != 32:
            raise RuntimeError(f"master key version {v} must be 32 bytes")
    return keys


def _current_version() -> int:
    return max(_master_keys())


def _derive(version: int, purpose: str) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=b"virelo-at-rest", info=purpose.encode()).derive(
        _master_keys()[version]
    )


def encrypt(plaintext: bytes | str, purpose: str) -> bytes:
    if isinstance(plaintext, str):
        plaintext = plaintext.encode()
    version = _current_version()
    nonce = os.urandom(12)
    ct = AESGCM(_derive(version, purpose)).encrypt(nonce, plaintext, purpose.encode())
    return MAGIC + bytes([version]) + nonce + ct


def decrypt(blob: bytes, purpose: str) -> bytes:
    if blob[:2] != MAGIC:
        raise ValueError("unknown ciphertext format")
    version, nonce, ct = blob[2], blob[3:15], blob[15:]
    return AESGCM(_derive(version, purpose)).decrypt(nonce, ct, purpose.encode())


def decrypt_str(blob: bytes, purpose: str) -> str:
    return decrypt(blob, purpose).decode()
