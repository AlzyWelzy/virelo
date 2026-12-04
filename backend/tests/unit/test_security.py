# SPDX-License-Identifier: AGPL-3.0-or-later
"""Encryption at rest, password hashing, tokens and TOTP."""

from __future__ import annotations

import base64
import os

import pyotp
import pytest
from cryptography.exceptions import InvalidTag

from virelo.config import get_settings
from virelo.security import crypto, passwords, tokens, totp


@pytest.fixture
def keys(tmp_path, monkeypatch):
    (tmp_path / "master.key").write_text(base64.b64encode(os.urandom(32)).decode())
    monkeypatch.setenv("VIRELO_SECRETS_DIR", str(tmp_path))
    get_settings.cache_clear()
    crypto._master_keys.cache_clear()
    yield tmp_path
    get_settings.cache_clear()
    crypto._master_keys.cache_clear()


def test_roundtrip_and_format(keys):
    blob = crypto.encrypt("smtp-password", "setting:email")
    assert blob[:2] == b"v1" and blob[2] == 0
    assert b"smtp-password" not in blob
    assert crypto.decrypt_str(blob, "setting:email") == "smtp-password"
    assert crypto.encrypt("x", "p") != crypto.encrypt("x", "p")  # random nonce


def test_purpose_binding(keys):
    blob = crypto.encrypt("totp-secret", "totp:user-a")
    with pytest.raises(InvalidTag):
        crypto.decrypt(blob, "totp:user-b")


def test_tamper_detected(keys):
    blob = bytearray(crypto.encrypt("hello", "p"))
    blob[-1] ^= 1
    with pytest.raises(InvalidTag):
        crypto.decrypt(bytes(blob), "p")


def test_key_rotation(keys):
    old = crypto.encrypt("before rotation", "p")
    (keys / "master.key.1").write_text(base64.b64encode(os.urandom(32)).decode())
    crypto._master_keys.cache_clear()
    new = crypto.encrypt("after rotation", "p")
    assert new[2] == 1  # new data uses the newest key
    assert crypto.decrypt_str(old, "p") == "before rotation"  # old data still readable
    assert crypto.decrypt_str(new, "p") == "after rotation"


def test_bad_key_length(keys):
    (keys / "master.key").write_text(base64.b64encode(b"short").decode())
    crypto._master_keys.cache_clear()
    with pytest.raises(RuntimeError):
        crypto.encrypt("x", "p")


def test_passwords():
    h = passwords.hash_password("correct-horse-battery-9")
    assert h.startswith("$argon2id$")
    assert passwords.verify_password(h, "correct-horse-battery-9")
    assert not passwords.verify_password(h, "wrong-password-123")
    assert not passwords.verify_password(None, "anything-at-all")
    assert passwords.password_problem("short") is not None
    assert passwords.password_problem("password123") is not None
    assert passwords.password_problem("a-long-enough-passphrase") is None


def test_tokens():
    t = tokens.new_token()
    assert len(t) >= 40 and tokens.token_hash(t) == tokens.token_hash(t) and tokens.token_hash(t) != t
    key, prefix, digest = tokens.new_api_key()
    assert key.startswith("vk_") and key.startswith(prefix) and digest == tokens.token_hash(key)


def test_totp():
    secret = totp.new_secret()
    assert totp.verify(secret, pyotp.TOTP(secret).now())
    wrong = f"{(int(pyotp.TOTP(secret).now()) + 500000) % 1000000:06d}"
    assert not totp.verify(secret, wrong)
    assert not totp.verify(secret, "abc")
    assert "issuer=Virelo" in totp.provisioning_uri(secret, "a@example.com")


def test_chat_event_stream_capability_is_importable():
    # The API subscribes to run events through the chat agent's durability capability.
    from virelo.agents.chat import EVENT_TOPIC, durability

    assert EVENT_TOPIC == "chat-events" and durability is not None


def test_permanent_email_failures_are_not_retried():
    import smtplib

    from virelo.services.email import is_permanent

    assert is_permanent(smtplib.SMTPRecipientsRefused({"a@example.com": (501, b"5.1.5 reserved")}))
    assert not is_permanent(smtplib.SMTPRecipientsRefused({"a@example.org": (451, b"try later")}))
    assert not is_permanent(TimeoutError())
