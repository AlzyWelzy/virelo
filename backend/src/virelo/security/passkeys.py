# SPDX-License-Identifier: AGPL-3.0-or-later
"""Passkeys (WebAuthn) on top of the `webauthn` library.

The relying party is the installation's public URL: RP ID = its host name, expected origin = its scheme
and host. User verification (PIN, biometrics) is required for every ceremony, so a passkey on its own
is multi-factor: something you have plus something you know or are. That is why a passkey also
satisfies the MFA requirement for administrators.

The user handle is the account's UUID (16 random bytes, no personal data), so a discoverable credential
identifies its account directly during passwordless sign-in.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import bytes_to_base64url, parse_authentication_credential_json
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    AuthenticatorTransport,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from virelo.config import get_settings

TIMEOUT_MS = 300_000
MAX_CREDENTIAL_BYTES = 64 * 1024


class PasskeyError(Exception):
    pass


@dataclass(frozen=True)
class RelyingParty:
    id: str
    name: str
    origin: str


def relying_party(public_url: str | None = None) -> RelyingParty:
    p = urlparse(public_url or get_settings().public_url)
    if not p.hostname:
        raise PasskeyError("VIRELO_PUBLIC_URL has no host name")
    return RelyingParty(id=p.hostname, name="Virelo", origin=f"{p.scheme}://{p.netloc}")


@dataclass(frozen=True)
class StoredCredential:
    credential_id: bytes
    transports: list[str]


def _descriptors(creds: list[StoredCredential]) -> list[PublicKeyCredentialDescriptor]:
    out = []
    for c in creds:
        transports = []
        for t in c.transports:
            try:
                transports.append(AuthenticatorTransport(t))
            except ValueError:
                continue
        out.append(PublicKeyCredentialDescriptor(id=c.credential_id, transports=transports or None))
    return out


def registration_options(
    rp: RelyingParty, *, user_id: uuid.UUID, email: str, display_name: str, existing: list[StoredCredential]
) -> tuple[dict[str, Any], bytes]:
    """Options for navigator.credentials.create() (JSON-ready) and the challenge to remember."""
    opts = generate_registration_options(
        rp_id=rp.id,
        rp_name=rp.name,
        user_id=user_id.bytes,
        user_name=email,
        user_display_name=display_name or email,
        timeout=TIMEOUT_MS,
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED,
            user_verification=UserVerificationRequirement.REQUIRED,
        ),
        exclude_credentials=_descriptors(existing),
    )
    return json.loads(options_to_json(opts)), opts.challenge


@dataclass(frozen=True)
class NewCredential:
    credential_id: bytes
    public_key: bytes
    sign_count: int
    aaguid: str
    backed_up: bool
    transports: list[str]


def _check_size(credential: dict[str, Any]) -> None:
    if len(json.dumps(credential)) > MAX_CREDENTIAL_BYTES:
        raise PasskeyError("The passkey response is too large.")


def verify_registration(rp: RelyingParty, credential: dict[str, Any], challenge: bytes) -> NewCredential:
    _check_size(credential)
    try:
        v = verify_registration_response(
            credential=credential,
            expected_challenge=challenge,
            expected_rp_id=rp.id,
            expected_origin=rp.origin,
            require_user_verification=True,
        )
    except (WebAuthnException, ValueError, TypeError, KeyError) as e:
        raise PasskeyError(f"registration rejected: {e}") from e
    transports = (credential.get("response") or {}).get("transports") or []
    return NewCredential(
        credential_id=v.credential_id,
        public_key=v.credential_public_key,
        sign_count=v.sign_count,
        aaguid=str(v.aaguid),
        backed_up=v.credential_backed_up,
        transports=[str(t) for t in transports if isinstance(t, str)][:10],
    )


def authentication_options(
    rp: RelyingParty, allow: list[StoredCredential] | None = None
) -> tuple[dict, bytes]:
    """Options for navigator.credentials.get(). Without `allow` the browser offers discoverable passkeys."""
    opts = generate_authentication_options(
        rp_id=rp.id,
        timeout=TIMEOUT_MS,
        allow_credentials=_descriptors(allow or []),
        user_verification=UserVerificationRequirement.REQUIRED,
    )
    return json.loads(options_to_json(opts)), opts.challenge


@dataclass(frozen=True)
class Assertion:
    credential_id: bytes
    user_handle: bytes | None


def parse_assertion(credential: dict[str, Any]) -> Assertion:
    """Read the credential id and user handle (unverified) to find the stored key."""
    _check_size(credential)
    try:
        parsed = parse_authentication_credential_json(credential)
    except (WebAuthnException, ValueError, TypeError) as e:
        raise PasskeyError(f"malformed assertion: {e}") from e
    if bytes_to_base64url(parsed.raw_id) != parsed.id:
        raise PasskeyError("id and rawId differ")
    return Assertion(credential_id=parsed.raw_id, user_handle=parsed.response.user_handle)


def user_id_from_handle(handle: bytes | None) -> uuid.UUID | None:
    if not handle or len(handle) != 16:
        return None
    return uuid.UUID(bytes=handle)


def verify_assertion(
    rp: RelyingParty, credential: dict[str, Any], challenge: bytes, *, public_key: bytes, sign_count: int
) -> int:
    """Verify signature, challenge, origin, RP ID, user presence and verification. Returns the new count."""
    try:
        v = verify_authentication_response(
            credential=credential,
            expected_challenge=challenge,
            expected_rp_id=rp.id,
            expected_origin=rp.origin,
            credential_public_key=public_key,
            credential_current_sign_count=sign_count,
            require_user_verification=True,
        )
    except (WebAuthnException, ValueError, TypeError, KeyError) as e:
        raise PasskeyError(f"assertion rejected: {e}") from e
    return v.new_sign_count
