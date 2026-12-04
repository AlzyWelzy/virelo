# SPDX-License-Identifier: AGPL-3.0-or-later
"""Package signatures (ed25519) and the installation's publisher key.

A signature covers the exact bytes of manifest.json. The manifest lists the sha256 and size of every other
file, and the archive reader refuses files that are missing, unlisted or different, so a valid signature
vouches for the whole package.

    signature.json = {"format": "virelo-signature/1", "algorithm": "ed25519",
                      "public_key": base64(32 raw bytes), "signature": base64(64 bytes),
                      "publisher": "name shown to importers"}

The signer's fingerprint is the sha256 of the raw public key (hex). Each installation has one publisher key,
created on first use; its private half is stored only encrypted (system setting `hub.publisher`, encrypted
with the installation master key) and never leaves the server.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat

from virelo.hub.manifest import SIGNATURE_FORMAT

SETTING_KEY = "hub.publisher"


def fingerprint(public_raw: bytes) -> str:
    return hashlib.sha256(public_raw).hexdigest()


def short_fingerprint(fp: str) -> str:
    """The first 128 bits in groups of four, for people to compare (e.g. 'a1b2:c3d4:…')."""
    return ":".join(fp[i : i + 4] for i in range(0, 32, 4))


def new_keypair() -> tuple[bytes, bytes]:
    key = Ed25519PrivateKey.generate()
    private_raw = key.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
    public_raw = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return private_raw, public_raw


def sign_manifest(private_raw: bytes, manifest_bytes: bytes, publisher: str) -> dict[str, Any]:
    key = Ed25519PrivateKey.from_private_bytes(private_raw)
    public_raw = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return {
        "format": SIGNATURE_FORMAT,
        "algorithm": "ed25519",
        "public_key": base64.b64encode(public_raw).decode(),
        "signature": base64.b64encode(key.sign(manifest_bytes)).decode(),
        "publisher": publisher[:200],
    }


@dataclass
class SignatureCheck:
    status: Literal["unsigned", "invalid", "valid"]
    fingerprint: str = ""
    public_key: str = ""
    publisher: str = ""
    problem: str = ""

    def public(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "fingerprint": self.fingerprint,
            "short_fingerprint": short_fingerprint(self.fingerprint) if self.fingerprint else "",
            "public_key": self.public_key,
            "publisher": self.publisher,
            "problem": self.problem,
        }


def verify(manifest_bytes: bytes, signature: dict[str, Any] | None) -> SignatureCheck:
    """Check a signature document against the manifest bytes. Never raises."""
    if signature is None:
        return SignatureCheck("unsigned")
    publisher = str(signature.get("publisher") or "")[:200]
    if signature.get("format") != SIGNATURE_FORMAT or signature.get("algorithm") != "ed25519":
        return SignatureCheck("invalid", publisher=publisher, problem="unsupported signature format")
    try:
        public_raw = base64.b64decode(str(signature.get("public_key", "")), validate=True)
        sig = base64.b64decode(str(signature.get("signature", "")), validate=True)
    except (binascii.Error, ValueError):
        return SignatureCheck("invalid", publisher=publisher, problem="the signature is not valid base64")
    if len(public_raw) != 32 or len(sig) != 64:
        return SignatureCheck("invalid", publisher=publisher, problem="wrong key or signature length")
    fp = fingerprint(public_raw)
    b64 = base64.b64encode(public_raw).decode()
    try:
        Ed25519PublicKey.from_public_bytes(public_raw).verify(sig, manifest_bytes)
    except (InvalidSignature, ValueError):
        return SignatureCheck(
            "invalid", fp, b64, publisher, "the signature does not match the manifest (modified package?)"
        )
    return SignatureCheck("valid", fp, b64, publisher)


# ---------------------------------------------------------------------------- the installation key


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


async def publisher_info(s) -> dict[str, Any] | None:
    """The public half of the installation key. Administrative session (system settings are admin-only)."""
    from virelo.db.models import SystemSetting

    row = await s.get(SystemSetting, SETTING_KEY)
    return dict(row.value or {}) if row and row.value else None


async def _store(s, private_raw: bytes, public_raw: bytes, name: str, actor: uuid.UUID | None) -> dict:
    from sqlalchemy.dialects.postgresql import insert

    from virelo.db.models_hub import HubPublisher
    from virelo.services.settings_store import put_setting

    fp = fingerprint(public_raw)
    value = {
        "public_key": base64.b64encode(public_raw).decode(),
        "fingerprint": fp,
        "short_fingerprint": short_fingerprint(fp),
        "name": name,
        "created_at": _now(),
    }
    await put_setting(
        s, SETTING_KEY, value, {"private_key": base64.b64encode(private_raw).decode()}, actor=actor
    )
    await s.execute(
        insert(HubPublisher)
        .values(
            fingerprint=fp,
            public_key=value["public_key"],
            name=name,
            trust="own",
            note="This installation's publisher key",
            decided_by=actor,
        )
        .on_conflict_do_update(index_elements=["fingerprint"], set_={"trust": "own", "name": name})
    )
    return value


async def ensure_publisher_key(s, *, actor: uuid.UUID | None, name: str = "") -> dict[str, Any]:
    """Create the installation key if there is none. `s` must be an administrative session."""
    from virelo.config import get_settings

    current = await publisher_info(s)
    if current:
        return current
    private_raw, public_raw = new_keypair()
    default = name or get_settings().hub_publisher_name or _host_name()
    return await _store(s, private_raw, public_raw, default, actor)


async def rotate_publisher_key(s, *, actor: uuid.UUID | None, name: str | None = None) -> dict[str, Any]:
    """Replace the installation key. The old key stays on the trusted list, so packages it signed still
    verify as trusted. Administrative session."""
    from sqlalchemy import update

    from virelo.db.models_hub import HubPublisher

    old = await publisher_info(s)
    if old:
        await s.execute(
            update(HubPublisher)
            .where(HubPublisher.fingerprint == old["fingerprint"])
            .values(trust="trusted", note=f"Former key of this installation (replaced {_now()[:10]})")
        )
    private_raw, public_raw = new_keypair()
    return await _store(s, private_raw, public_raw, name or (old or {}).get("name") or _host_name(), actor)


async def rename_publisher(s, *, actor: uuid.UUID | None, name: str) -> dict[str, Any] | None:
    from virelo.db.models import SystemSetting
    from virelo.db.models_hub import HubPublisher

    row = await s.get(SystemSetting, SETTING_KEY)
    if row is None:
        return None
    row.value = {**(row.value or {}), "name": name}
    row.updated_by = actor
    pub = await s.get(HubPublisher, row.value["fingerprint"])
    if pub is not None:
        pub.name = name
    return dict(row.value)


async def installation_signer(s) -> Any:
    """A `signer(manifest_bytes)` for build_package that signs with the installation key, creating the key
    on first use. `s` must be an administrative session; the private key never leaves this process."""
    from virelo.services.settings_store import get_setting

    await ensure_publisher_key(s, actor=None)
    value, secret = await get_setting(s, SETTING_KEY)
    private_raw = base64.b64decode(secret["private_key"])
    name = str(value.get("name") or "")

    def signer(manifest_bytes: bytes) -> dict[str, Any]:
        return sign_manifest(private_raw, manifest_bytes, name)

    return signer


def _host_name() -> str:
    from urllib.parse import urlparse

    from virelo.config import get_settings

    host = urlparse(get_settings().public_url).hostname or "virelo"
    return f"Virelo at {host}"
