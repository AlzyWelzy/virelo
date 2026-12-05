# SPDX-License-Identifier: AGPL-3.0-or-later
"""Retention settings, schedules and the registration of collaboration workflows, routes and job kinds."""

from __future__ import annotations

from datetime import timedelta

import pytest

from virelo.collab import maintenance


@pytest.mark.parametrize(
    ("settings", "days"),
    [
        (None, None),
        ({}, None),
        ({"retention": {"conversation_days": 30}}, 30),
        ({"retention": {"conversation_days": 0}}, None),
        ({"retention": {"conversation_days": "30"}}, None),
        ({"retention": {"conversation_days": True}}, None),
    ],
)
def test_retention_days(settings, days):
    assert maintenance.retention_days(settings) == days


def test_schedules():
    from virelo.workflows.collab import schedules

    s = schedules("virelo-main")
    assert set(s) == {"virelo-notification-digest", "virelo-collab-daily", "virelo-account-purge"}
    assert s["virelo-notification-digest"].spec.intervals[0].every == timedelta(minutes=15)
    assert s["virelo-account-purge"].spec.intervals[0].every == timedelta(hours=1)
    assert s["virelo-collab-daily"].spec.calendars[0].hour[0].start == 3
    for sched in s.values():
        assert sched.action.task_queue == "virelo-main"


def test_workflows_pass_the_sandbox():
    from temporalio.worker import Replayer

    from virelo.workflows.collab import COLLAB_WORKFLOWS

    Replayer(workflows=COLLAB_WORKFLOWS)


def test_job_kinds_registered():
    from virelo.jobs import handlers  # noqa: F401
    from virelo.jobs.base import KINDS

    assert KINDS["workspace.export"].queue == "cpu-default"
    assert KINDS["workspace.import"].input_model.model_validate(
        {"asset_id": "00000000-0000-0000-0000-000000000001"}
    )


def test_routes_registered():
    from virelo.api.app import create_app

    spec = create_app().openapi()["paths"]
    paths = {(m.upper(), path) for path, ops in spec.items() for m in ops}
    for want in [
        ("GET", "/api/comments"),
        ("POST", "/api/comments"),
        ("PATCH", "/api/comments/{comment_id}"),
        ("GET", "/api/notifications/stream"),
        ("PUT", "/api/notifications/preferences"),
        ("POST", "/api/account/export"),
        ("POST", "/api/exports/{export_id}/link"),
        ("GET", "/api/exports/{export_id}/download"),
        ("POST", "/api/workspaces/{ws_id}/import"),
        ("PUT", "/api/workspaces/{ws_id}/retention"),
        ("GET", "/api/assets/{asset_id}/lineage"),
        ("POST", "/api/account/deletion"),
        ("POST", "/api/admin/account-deletions/{user_id}/purge"),
    ]:
        assert want in paths, want


def test_comment_target_properties():
    import uuid

    from virelo.db.models_collab import Comment

    a = uuid.uuid4()
    assert Comment(asset_id=a).target_type == "asset" and Comment(asset_id=a).target_id == a
    assert Comment(document_id=a).target_type == "knowledge_document"
    assert Comment(conversation_id=a, message_id=uuid.uuid4()).target_type == "conversation"


async def test_account_deletion_reauth(monkeypatch, tmp_path):
    import base64
    import os
    import uuid

    import pyotp

    from virelo.api.routers.collab_data import DeleteAccountIn, _reauth_problem
    from virelo.config import get_settings
    from virelo.db.models import User
    from virelo.security import crypto, passwords, totp
    from virelo.services import auth_state

    class Store:  # in-memory stand-in for Valkey's SET NX
        def __init__(self) -> None:
            self.keys: set[str] = set()

        async def set(self, key, value, ex, nx=False):
            if nx and key in self.keys:
                return None
            self.keys.add(key)
            return True

    monkeypatch.setattr(auth_state, "_store", lambda s=Store(): s)
    (tmp_path / "master.key").write_text(base64.b64encode(os.urandom(32)).decode())
    monkeypatch.setenv("VIRELO_SECRETS_DIR", str(tmp_path))
    get_settings.cache_clear()
    crypto._master_keys.cache_clear()
    try:
        u = User(
            id=uuid.uuid4(), email="a@example.com", password_hash=passwords.hash_password("right-pass-1")
        )
        u.totp_enabled = False

        from virelo.api.deps import Principal

        p = Principal(user=u, session=None)

        async def ask(pw: str, code: str | None = None) -> str | None:
            body = DeleteAccountIn(password=pw, code=code, confirm=u.email)
            return (await _reauth_problem(None, u, body, p))[0]

        assert await ask("wrong-pass-1") == "Your password is incorrect."
        assert await ask("right-pass-1") is None
        secret = totp.new_secret()
        u.totp_enabled, u.totp_secret_enc = True, crypto.encrypt(secret, f"totp:{u.id}")
        assert "authenticator" in await ask("right-pass-1")
        assert "authenticator" in await ask("right-pass-1", "12345")
        code = pyotp.TOTP(secret).now()
        assert await ask("right-pass-1", code) is None
        assert "authenticator" in await ask("right-pass-1", code)  # a code works once
        assert await ask("wrong-pass-1", pyotp.TOTP(secret).now()) == "Your password is incorrect."
    finally:
        get_settings.cache_clear()
        crypto._master_keys.cache_clear()
