# SPDX-License-Identifier: AGPL-3.0-or-later
"""Passkey (WebAuthn) ceremonies verified end to end against a software authenticator."""

from __future__ import annotations

import base64
import json
import uuid

import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from tests.unit.softauthn import SoftAuthenticator, b64u, unb64u
from virelo.security import passkeys as wa

URL = "https://virelo.example.org"


@pytest.fixture
def rp() -> wa.RelyingParty:
    return wa.relying_party(URL)


def _auth(rp: wa.RelyingParty, **kw) -> SoftAuthenticator:
    return SoftAuthenticator(rp_id=rp.id, origin=rp.origin, **kw)


def _register(rp: wa.RelyingParty, a: SoftAuthenticator, user_id: uuid.UUID | None = None):
    options, challenge = wa.registration_options(
        rp, user_id=user_id or uuid.uuid4(), email="alice@example.org", display_name="Alice", existing=[]
    )
    return wa.verify_registration(rp, a.create(options), challenge)


def test_relying_party_from_public_url():
    rp = wa.relying_party("https://ai.example.org:8443/some/path")
    assert rp.id == "ai.example.org" and rp.origin == "https://ai.example.org:8443"
    assert wa.relying_party("http://localhost:8080").origin == "http://localhost:8080"
    with pytest.raises(wa.PasskeyError):
        wa.relying_party("not a url")


def test_registration_options_require_discoverable_and_user_verification(rp):
    uid = uuid.uuid4()
    existing = [wa.StoredCredential(credential_id=b"\x01" * 16, transports=["usb", "bogus"])]
    options, challenge = wa.registration_options(
        rp, user_id=uid, email="a@example.org", display_name="", existing=existing
    )
    assert options["rp"] == {"id": rp.id, "name": "Virelo"}
    assert unb64u(options["user"]["id"]) == uid.bytes  # user handle = account UUID, no personal data
    assert options["user"]["displayName"] == "a@example.org"
    sel = options["authenticatorSelection"]
    assert sel["residentKey"] == "required" and sel["userVerification"] == "required"
    assert options["excludeCredentials"][0]["id"] == b64u(b"\x01" * 16)
    assert options["excludeCredentials"][0]["transports"] == ["usb"]
    assert unb64u(options["challenge"]) == challenge and len(challenge) >= 32
    assert {"type": "public-key", "alg": -7} in options["pubKeyCredParams"]


def test_register_then_sign_in(rp):
    a = _auth(rp)
    uid = uuid.uuid4()
    cred = _register(rp, a, uid)
    assert cred.credential_id == a.credential_id
    assert cred.backed_up is True and cred.transports == ["internal", "hybrid"]
    assert cred.aaguid == "00112233-4455-6677-8899-aabbccddeeff"

    options, challenge = wa.authentication_options(rp)
    assert options["userVerification"] == "required" and options["allowCredentials"] == []
    assertion = a.get(options)
    parsed = wa.parse_assertion(assertion)
    assert parsed.credential_id == a.credential_id
    assert wa.user_id_from_handle(parsed.user_handle) == uid
    new_count = wa.verify_assertion(rp, assertion, challenge, public_key=cred.public_key, sign_count=0)
    assert new_count == 1

    # MFA step: allow-list restricted to the user's credentials
    options, challenge = wa.authentication_options(
        rp, allow=[wa.StoredCredential(a.credential_id, ["internal"])]
    )
    assert options["allowCredentials"][0]["id"] == b64u(a.credential_id)
    assert wa.verify_assertion(rp, a.get(options), challenge, public_key=cred.public_key, sign_count=1) == 2


def test_registration_rejects_wrong_challenge_origin_rp_or_missing_uv(rp):
    def attempt(a: SoftAuthenticator, **kw):
        options, challenge = wa.registration_options(
            rp, user_id=uuid.uuid4(), email="a@example.org", display_name="A", existing=[]
        )
        resp = a.create(options, **{k: v for k, v in kw.items() if k in ("origin", "rp_id")})
        return wa.verify_registration(rp, resp, kw.get("challenge", challenge))

    attempt(_auth(rp))  # control
    with pytest.raises(wa.PasskeyError):
        attempt(_auth(rp), challenge=b"x" * 32)
    with pytest.raises(wa.PasskeyError):
        attempt(_auth(rp), origin="https://evil.example.net")
    with pytest.raises(wa.PasskeyError):
        attempt(_auth(rp), rp_id="evil.example.net")
    with pytest.raises(wa.PasskeyError):
        attempt(_auth(rp, user_verified=False))


def test_assertion_rejections(rp):
    a = _auth(rp)
    cred = _register(rp, a)

    def fresh():
        return wa.authentication_options(rp)

    # wrong challenge
    options, _ = fresh()
    with pytest.raises(wa.PasskeyError):
        wa.verify_assertion(rp, a.get(options), b"y" * 32, public_key=cred.public_key, sign_count=0)
    # phishing origin
    options, challenge = fresh()
    with pytest.raises(wa.PasskeyError):
        wa.verify_assertion(
            rp, a.get(options, origin="https://virelo.example.org.evil.net"), challenge,
            public_key=cred.public_key, sign_count=0,
        )  # fmt: skip
    # signed for another relying party
    options, challenge = fresh()
    with pytest.raises(wa.PasskeyError):
        wa.verify_assertion(
            rp, a.get(options, rp_id="other.example"), challenge, public_key=cred.public_key, sign_count=0
        )
    # replayed / cloned authenticator: the counter did not move forward
    options, challenge = fresh()
    resp = a.get(options)
    with pytest.raises(wa.PasskeyError):
        wa.verify_assertion(rp, resp, challenge, public_key=cred.public_key, sign_count=a.sign_count)
    # signature by a different key for the same credential id
    impostor = _auth(rp, key=ec.generate_private_key(ec.SECP256R1()), credential_id=a.credential_id)
    options, challenge = fresh()
    with pytest.raises(wa.PasskeyError):
        wa.verify_assertion(rp, impostor.get(options), challenge, public_key=cred.public_key, sign_count=0)
    # tampered authenticator data: raise the counter after signing, so only the signature can catch it
    options, challenge = fresh()
    resp = a.get(options)
    data = bytearray(unb64u(resp["response"]["authenticatorData"]))
    data[33:37] = (10_000).to_bytes(4, "big")
    resp["response"]["authenticatorData"] = b64u(bytes(data))
    with pytest.raises(wa.PasskeyError, match="signature"):
        wa.verify_assertion(rp, resp, challenge, public_key=cred.public_key, sign_count=0)
    # correctly signed, counter fine, but the user was not verified (no PIN / biometrics)
    lazy = _auth(rp, user_verified=False, key=a.key, credential_id=a.credential_id, sign_count=500)
    options, challenge = fresh()
    with pytest.raises(wa.PasskeyError, match="[Vv]erif"):
        wa.verify_assertion(rp, lazy.get(options), challenge, public_key=cred.public_key, sign_count=1)
    # control: the same response from a verifying authenticator passes
    honest = _auth(rp, key=a.key, credential_id=a.credential_id, sign_count=600)
    options, challenge = fresh()
    assert (
        wa.verify_assertion(rp, honest.get(options), challenge, public_key=cred.public_key, sign_count=1)
        == 601
    )


def test_parse_assertion_validation(rp):
    a = _auth(rp)
    _register(rp, a)
    options, _ = wa.authentication_options(rp)
    resp = a.get(options, include_user_handle=False)
    assert wa.parse_assertion(resp).user_handle is None
    assert wa.user_id_from_handle(None) is None
    assert wa.user_id_from_handle(b"short") is None
    bad = json.loads(json.dumps(resp))
    bad["rawId"] = b64u(b"other-id")
    with pytest.raises(wa.PasskeyError):
        wa.parse_assertion(bad)
    with pytest.raises(wa.PasskeyError):
        wa.parse_assertion({"id": "x"})
    huge = json.loads(json.dumps(resp))
    huge["response"]["clientDataJSON"] = base64.urlsafe_b64encode(b"x" * 70_000).decode()
    with pytest.raises(wa.PasskeyError):
        wa.parse_assertion(huge)
