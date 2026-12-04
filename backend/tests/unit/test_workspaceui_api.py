# SPDX-License-Identifier: AGPL-3.0-or-later
"""Workspace experience API: search helpers, invitation output, request validation, routes and the migration."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from virelo.api.routers import workspaceui as wu
from virelo.db.models import WorkspaceRole


def test_like_pattern_escapes_wildcards_and_collapses_space():
    assert wu.like_pattern("  q3   report ") == "%q3 report%"
    assert wu.like_pattern("100%_done\\") == "%100\\%\\_done\\\\%"


def test_snippet_centres_on_the_match():
    text = ("lorem ipsum " * 30) + "the Quarterly Budget was approved " + ("dolor sit " * 30)
    s = wu.snippet(text, "quarterly  budget", width=60)
    assert "Quarterly Budget" in s and s.startswith("…") and s.endswith("…") and len(s) <= 62
    assert wu.snippet("short text", "absent") == "short text"
    assert wu.snippet("a\n\nb", "b") == "a b"


def _inv(**kw):
    base = dict(
        id=uuid.uuid4(),
        workspace_id=uuid.uuid4(),
        workspace_name="Finance",
        email="Ann@Example.com",
        role=WorkspaceRole.member,
        status="pending",
        created_at=datetime.now(UTC),
        expires_at=datetime.now(UTC) + timedelta(days=1),
        responded_at=None,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def test_invitation_out_marks_expired_and_hides_nothing_secret():
    who = SimpleNamespace(id=uuid.uuid4(), name="Bo", email="bo@example.com", password_hash="x")
    out = wu.invitation_out(_inv(), who)
    assert out["status"] == "pending" and out["role"] == "member" and out["workspace_name"] == "Finance"
    assert out["invited_by"] == {"id": str(who.id), "name": "Bo", "email": "bo@example.com"}
    assert wu.invitation_out(_inv(expires_at=datetime.now(UTC) - timedelta(seconds=1)))["status"] == "expired"
    assert (
        wu.invitation_out(_inv(status="accepted", expires_at=datetime.now(UTC) - timedelta(days=9)))["status"]
        == "accepted"
    )


def test_invite_email_tells_how_to_join():
    subject, text = wu._invite_email(SimpleNamespace(name="", email="bo@example.com"), "Finance", "viewer")
    assert subject == "bo@example.com invited you to Finance on Virelo"
    assert "/signup" in text and "viewer" in text and f"{wu.INVITE_DAYS} days" in text


def test_retry_body_validation():
    assert wu.RetryIn().content is None and wu.RetryIn().attachments is None
    assert wu.RetryIn(content="again", attachments=[]).attachments == []
    with pytest.raises(ValidationError):
        wu.RetryIn(content="")
    with pytest.raises(ValidationError):
        wu.RetryIn(attachments=[uuid.uuid4() for _ in range(11)])
    with pytest.raises(ValidationError):
        wu.InviteIn(email="not-an-email")
    assert wu.InviteIn(email="a@example.com").role == WorkspaceRole.member


def test_message_body_accepts_attachments():
    from virelo.api.routers.chat import MessageIn

    a = uuid.uuid4()
    assert MessageIn(content="hi").attachments == []
    assert MessageIn(content="hi", attachments=[str(a)]).attachments == [a]
    with pytest.raises(ValidationError):
        MessageIn(content="hi", attachments=["nope"])


def test_routes_are_registered():
    from virelo.api.app import create_app

    paths = create_app().openapi()["paths"]
    for p, methods in {
        "/api/workspaces/{ws_id}/home": {"get"},
        "/api/workspaces/{ws_id}/search": {"get"},
        "/api/me/usage": {"get"},
        "/api/me/onboarding": {"get"},
        "/api/me/invitations": {"get"},
        "/api/conversations/{conv_id}/retry": {"post"},
        "/api/workspaces/{ws_id}/invitations": {"get", "post"},
        "/api/invitations/{inv_id}": {"delete"},
        "/api/invitations/{inv_id}/accept": {"post"},
        "/api/invitations/{inv_id}/decline": {"post"},
    }.items():
        assert methods <= set(paths[p]), p


def test_search_rejects_unknown_types_before_touching_the_database(monkeypatch):
    import asyncio

    from fastapi import HTTPException

    def boom(*a, **kw):
        raise AssertionError("no database access expected")

    monkeypatch.setattr(wu, "db_session", boom)
    p = SimpleNamespace(user=SimpleNamespace(id=uuid.uuid4()))
    with pytest.raises(HTTPException) as e:
        asyncio.run(wu.search_workspace(uuid.uuid4(), q="x", types="files,secrets", limit=5, p=p))
    assert e.value.status_code == 422 and "secrets" in e.value.detail
    with pytest.raises(HTTPException) as e:
        asyncio.run(wu.search_workspace(uuid.uuid4(), q="   ", types="", limit=5, p=p))
    assert e.value.status_code == 422


def test_migration_enables_rls_and_chains_correctly():
    from virelo.db.models_workspaceui import WorkspaceInvitation

    path = next(
        Path(__file__).resolve().parents[2].glob("src/virelo/db/migrations/versions/workspaceui_01_*.py")
    )
    src = path.read_text()
    assert 'revision = "workspaceui_01"' in src
    assert "ENABLE ROW LEVEL SECURITY" in src and "TO virelo_app" in src
    assert "GRANT UPDATE (status, responded_at) ON workspace_invitations" in src
    for policy in (
        "wsinv_read",
        "wsinv_insert",
        "wsinv_update_manager",
        "wsinv_update_invitee",
        "wsinv_delete",
    ):
        assert f"CREATE POLICY {policy} ON workspace_invitations" in src
    # Accepting is allowed only for the caller's own row, with the invited role, while the invitation is open.
    accept = src[src.index("CREATE POLICY wm_insert_invited") :]
    for clause in (
        "user_id = app_user_id()",
        "i.role = workspace_members.role",
        "i.status = 'pending'",
        "i.expires_at > now()",
    ):
        assert clause in accept
    assert "DROP POLICY IF EXISTS wm_insert_invited" in src
    assert WorkspaceInvitation.__tablename__ == "workspace_invitations"
