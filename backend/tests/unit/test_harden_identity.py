# SPDX-License-Identifier: AGPL-3.0-or-later
"""Regression tests for the identity hardening pass: one-time TOTP codes, API-key limits on account
security routes, owner protection and membership races in workspaces, invitations for unconfirmed
addresses, suspension ending every way in, name validation, email header values and repeated sign-ups.

No database, Valkey or mail server: handlers run against the recording fake session of test_auth_flows.
"""

from __future__ import annotations

import time
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace

import pyotp
import pytest
from fastapi import HTTPException, Request
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError

from tests.unit.test_auth_flows import FakeDB, _no_audit, _request, fake_db_session
from virelo.api import deps
from virelo.api.routers import admin, auth, workspaces, workspaceui
from virelo.config import get_settings
from virelo.db.models import (
    ApiKey,
    EmailToken,
    User,
    UserStatus,
    WorkspaceMember,
    WorkspaceRole,
)
from virelo.security import crypto, totp
from virelo.services import auth_state
from virelo.services import email as email_service


class NxStore:
    """In-memory stand-in for Valkey's SET with NX and EX."""

    def __init__(self) -> None:
        self.keys: dict[str, int] = {}

    async def set(self, key: str, value: str, ex: int, nx: bool = False):
        if nx and key in self.keys:
            return None
        self.keys[key] = ex
        return True


@pytest.fixture
def store(monkeypatch) -> NxStore:
    s = NxStore()
    monkeypatch.setattr(auth_state, "_store", lambda: s)
    return s


@pytest.fixture
def master_key(monkeypatch, tmp_path):
    import base64
    import os

    from virelo.config import get_settings

    (tmp_path / "master.key").write_text(base64.b64encode(os.urandom(32)).decode())
    monkeypatch.setenv("VIRELO_SECRETS_DIR", str(tmp_path))
    get_settings.cache_clear()
    crypto._master_keys.cache_clear()
    yield
    get_settings.cache_clear()
    crypto._master_keys.cache_clear()


# ---------------------------------------------------------------------------- TOTP


def test_matched_step_finds_the_window_and_nothing_else():
    secret = totp.new_secret()
    now = 1_800_000_000.0
    t = pyotp.TOTP(secret)
    step = int(now // 30)
    assert totp.matched_step(secret, t.at(now), now) == step
    assert totp.matched_step(secret, t.at(now - 30), now) == step - 1
    assert totp.matched_step(secret, t.at(now + 30), now) == step + 1
    assert totp.matched_step(secret, t.at(now - 90), now) is None
    assert totp.matched_step(secret, " " + t.at(now)[:3] + " " + t.at(now)[3:], now) == step
    assert totp.matched_step(secret, "12345", now) is None
    assert totp.matched_step(secret, "", now) is None


async def test_a_totp_code_is_accepted_once(store, master_key):
    secret = totp.new_secret()
    uid = uuid.uuid4()
    user = SimpleNamespace(id=uid, totp_secret_enc=crypto.encrypt(secret, f"totp:{uid}"))
    code = pyotp.TOTP(secret).now()
    assert await auth.totp_ok(user, code)  # type: ignore[arg-type]
    assert not await auth.totp_ok(user, code)  # type: ignore[arg-type]  (replay)
    # The next time step's code is a different code and still works once.
    assert await auth.totp_ok(user, pyotp.TOTP(secret).at(time.time() + 30))  # type: ignore[arg-type]
    # Another user's identical-looking code is unaffected (the claim is per user).
    other = SimpleNamespace(id=uuid.uuid4(), totp_secret_enc=None)
    assert not await auth.totp_ok(other, code)  # type: ignore[arg-type]
    assert all(ttl >= 90 for ttl in store.keys.values())


async def test_login_mfa_refuses_a_replayed_code(monkeypatch, store, master_key):
    secret = totp.new_secret()
    uid = uuid.uuid4()
    user = SimpleNamespace(id=uid, totp_enabled=True, totp_secret_enc=crypto.encrypt(secret, f"totp:{uid}"))
    sessions = [SimpleNamespace(id=f"s{i}", mfa_verified=False) for i in range(2)]
    code = pyotp.TOTP(secret).now()

    async def no_limit(*a, **kw) -> None:
        return None

    async def nothing(*a, **kw):
        return False

    monkeypatch.setattr(auth, "rate_limit", no_limit)
    monkeypatch.setattr(auth, "audit", _no_audit)
    monkeypatch.setattr(auth, "ensure_personal_workspace", nothing)
    monkeypatch.setattr(auth, "cancel_deletion_on_login", nothing)
    for i, sess in enumerate(sessions):

        async def principal(request, sess=sess):
            return deps.Principal(user=user, session=sess, has_passkey=False)  # type: ignore[arg-type]

        monkeypatch.setattr(auth, "load_principal", principal)
        monkeypatch.setattr(auth, "db_session", fake_db_session(FakeDB({User: user, auth.Session: sess})))
        if i == 0:
            assert (await auth.login_mfa(auth.CodeIn(code=code), _request()))["ok"]
        else:
            with pytest.raises(HTTPException) as e:
                await auth.login_mfa(auth.CodeIn(code=code), _request())
            assert e.value.status_code == 401
    assert [s.mfa_verified for s in sessions] == [True, False]


# ---------------------------------------------------------------------------- API keys on account routes


def _key_principal(**user) -> deps.Principal:
    u = SimpleNamespace(id=uuid.uuid4(), is_superadmin=False, totp_enabled=True, **user)
    return deps.Principal(user=u, session=None, via_api_key=True)  # type: ignore[arg-type]


async def test_api_keys_cannot_change_the_password_or_turn_off_mfa():
    with pytest.raises(HTTPException) as e:
        await auth.change_password(
            auth.ChangePasswordIn(current_password="x" * 10, new_password="y" * 12),
            _request(),
            _key_principal(),
        )
    assert e.value.status_code == 403  # was an AttributeError (500): an API key has no session
    with pytest.raises(HTTPException) as e:
        await auth.totp_disable(auth.CodeIn(code="123456"), _request(), _key_principal())
    assert e.value.status_code == 403


# ---------------------------------------------------------------------------- names


@pytest.mark.parametrize("blank", ["", " ", " \t\n "])
def test_blank_names_are_refused(blank):
    with pytest.raises(ValidationError):
        auth.ApiKeyIn(name=blank)
    with pytest.raises(ValidationError):
        workspaces.WorkspaceIn(name=blank)
    from virelo.api.routers.passkeys import RenameIn

    with pytest.raises(ValidationError):
        RenameIn(name=blank)


def test_names_are_trimmed_and_bounded():
    assert workspaces.WorkspaceIn(name="  Team  ").name == "Team"
    with pytest.raises(ValidationError):
        workspaces.WorkspaceIn(name="x" * 201)
    with pytest.raises(ValidationError):
        admin.InviteIn(email="a@example.org", name="n" * 201)
    assert admin.InviteIn(email="a@example.org", name="  Ann ").name == "Ann"


def test_personal_workspace_name_fits_its_column():
    u = SimpleNamespace(name="N" * 200, email="a@example.org")
    name = auth.personal_workspace_name(u)  # type: ignore[arg-type]
    assert len(name) <= 200 and name.endswith("'s workspace")
    assert auth.personal_workspace_name(SimpleNamespace(name="", email="bo@x.org")) == "bo's workspace"  # type: ignore[arg-type]


# ---------------------------------------------------------------------------- workspace roles


def _member_db(my: WorkspaceRole, target: WorkspaceRole, owners: int) -> tuple[FakeDB, SimpleNamespace]:
    m = SimpleNamespace(role=target)
    return FakeDB({WorkspaceMember: m}, scalars=[my, owners]), m


def _p(uid: uuid.UUID | None = None) -> deps.Principal:
    return deps.Principal(user=SimpleNamespace(id=uid or uuid.uuid4()), session=None)  # type: ignore[arg-type]


@pytest.fixture
def ws_audit(monkeypatch):
    monkeypatch.setattr(workspaces, "audit", _no_audit)


@pytest.mark.parametrize("new_role", list(WorkspaceRole))
async def test_admin_cannot_change_an_owners_role(monkeypatch, ws_audit, new_role):
    db, m = _member_db(WorkspaceRole.admin, WorkspaceRole.owner, owners=2)
    monkeypatch.setattr(workspaces, "db_session", fake_db_session(db))
    with pytest.raises(HTTPException) as e:
        await workspaces.change_role(uuid.uuid4(), uuid.uuid4(), workspaces.RoleIn(role=new_role), _p())
    assert e.value.status_code == 403 and m.role == WorkspaceRole.owner
    assert "pg_advisory_xact_lock" in db.executed[0]


async def test_admin_cannot_remove_an_owner_but_owners_can_leave(monkeypatch, ws_audit):
    db, _ = _member_db(WorkspaceRole.admin, WorkspaceRole.owner, owners=2)
    monkeypatch.setattr(workspaces, "db_session", fake_db_session(db))
    with pytest.raises(HTTPException) as e:
        await workspaces.remove_member(uuid.uuid4(), uuid.uuid4(), _p())
    assert e.value.status_code == 403

    deleted = []
    db, m = _member_db(WorkspaceRole.owner, WorkspaceRole.owner, owners=2)

    async def delete(obj):
        deleted.append(obj)

    db.delete = delete  # type: ignore[attr-defined]
    monkeypatch.setattr(workspaces, "db_session", fake_db_session(db))
    me = uuid.uuid4()
    await workspaces.remove_member(uuid.uuid4(), me, _p(me))  # an owner leaves; another owner remains
    assert deleted == [m] and "pg_advisory_xact_lock" in db.executed[0]


async def test_owner_still_manages_other_owners(monkeypatch, ws_audit):
    db, m = _member_db(WorkspaceRole.owner, WorkspaceRole.owner, owners=2)
    monkeypatch.setattr(workspaces, "db_session", fake_db_session(db))
    out = await workspaces.change_role(
        uuid.uuid4(), uuid.uuid4(), workspaces.RoleIn(role=WorkspaceRole.admin), _p()
    )
    assert out["role"] == "admin" and m.role == WorkspaceRole.admin


# ---------------------------------------------------------------------------- invitations


async def test_unconfirmed_address_cannot_accept_or_list_invitations():
    u = SimpleNamespace(id=uuid.uuid4(), status=UserStatus.active, email_verified_at=None, email="a@x.org")
    p = deps.Principal(user=u, session=None)  # type: ignore[arg-type]
    with pytest.raises(HTTPException) as e:
        await workspaceui.accept_invitation(uuid.uuid4(), p)
    assert e.value.status_code == 403 and e.value.detail["code"] == "email_unverified"
    assert await workspaceui.my_invitations(p) == []


async def test_accepting_takes_the_invitation_lock_first(monkeypatch):
    u = SimpleNamespace(
        id=uuid.uuid4(), status=UserStatus.active, email_verified_at=datetime.now(UTC), email="a@x.org"
    )
    db = FakeDB()  # the invitation is not found after the lock: 404
    monkeypatch.setattr(workspaceui, "db_session", fake_db_session(db))
    with pytest.raises(HTTPException) as e:
        await workspaceui.accept_invitation(uuid.uuid4(), deps.Principal(user=u, session=None))  # type: ignore[arg-type]
    assert e.value.status_code == 404 and "pg_advisory_xact_lock" in db.executed[0]


# ---------------------------------------------------------------------------- admin actions


@pytest.mark.parametrize("action", ["suspend", "reject"])
async def test_suspend_and_reject_end_sessions_and_api_keys(monkeypatch, action):
    target = SimpleNamespace(
        id=uuid.uuid4(),
        email="t@example.org",
        name="T",
        status=UserStatus.active,
        is_superadmin=False,
        totp_enabled=False,
        created_at=None,
    )
    db = FakeDB({User: target})
    monkeypatch.setattr(admin, "db_session", fake_db_session(db))
    monkeypatch.setattr(admin, "audit", _no_audit)
    me = _p()
    me.user.is_superadmin = True  # type: ignore[attr-defined]
    out = await admin.user_action(target.id, action, _request(), me)
    assert out["status"] == ("suspended" if action == "suspend" else "rejected")
    assert any(q.startswith("DELETE FROM sessions") for q in db.executed)
    assert any(q.startswith("UPDATE api_keys SET revoked_at") for q in db.executed)


# ---------------------------------------------------------------------------- email headers


def test_header_text_removes_line_breaks_and_bounds_length():
    assert email_service.header_text("Team\r\nBcc: evil@example.com") == "Team Bcc: evil@example.com"
    assert email_service.header_text("a b\u0000c\td") == "a b c d"
    long = email_service.header_text("x" * 500)
    assert len(long) == 300 and long.endswith("…")
    assert email_service.header_text("Équipe 🚀") == "Équipe 🚀"


async def test_enqueue_stores_a_clean_subject():
    db = FakeDB()
    await email_service.enqueue(db, "a@example.org", "N" * 200 + " invited you to\n" + "W" * 200, "body")  # type: ignore[arg-type]
    row = db.added[0]
    assert len(row.subject) <= 300 and "\n" not in row.subject


async def test_deliver_cleans_old_outbox_rows_too(monkeypatch):
    sent = []
    monkeypatch.setattr(email_service, "_smtp_send", lambda cfg, secret, msg: sent.append(msg))
    cfg = {"provider": "smtp", "host": "mail.invalid", "from_address": "v@example.org", "from_name": "V\nX"}
    await email_service.deliver(cfg, {}, "a@example.org", "Hello\r\nBcc: evil@example.com", "body")
    assert sent[0]["Subject"] == "Hello Bcc: evil@example.com" and sent[0]["Bcc"] is None


# ---------------------------------------------------------------------------- repeated sign-up


class SignupDB(FakeDB):
    @asynccontextmanager
    async def begin_nested(self):
        yield
        if self.flush_error:
            raise self.flush_error


@pytest.fixture
def signup_env(monkeypatch):
    sent: list[str] = []

    async def no_limit(*a, **kw) -> None:
        return None

    async def mode(s) -> str:
        return "approval"

    async def send(s, to, subject, body) -> str:
        sent.append(to)
        return "oid"

    async def after(ids) -> None:
        return None

    monkeypatch.setattr(auth, "rate_limit", no_limit)
    monkeypatch.setattr(auth, "signup_mode", mode)
    monkeypatch.setattr(auth, "send_email", send)
    monkeypatch.setattr(auth, "notify_after_commit", after)
    monkeypatch.setattr(auth, "audit", _no_audit)
    monkeypatch.setattr(auth, "hash_password", lambda pw: f"hash:{pw}")
    return sent


def _pending(**kw) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        email="p@example.org",
        name="old",
        signup_note="",
        password_hash="hash:old-password",
        status=UserStatus.pending_verification,
        **kw,
    )


async def test_signup_again_while_the_link_is_open_changes_nothing(monkeypatch, signup_env):
    user = _pending()
    db = SignupDB(scalars=[user, "open-token"])
    monkeypatch.setattr(auth, "db_session", fake_db_session(db))
    body = auth.SignupIn(email="P@example.org", password="new-password-1", name="new")
    assert await auth.signup(body, _request()) == {"status": "check_email"}
    assert user.password_hash == "hash:old-password" and signup_env == []


async def test_signup_again_after_the_link_expired_starts_over(monkeypatch, signup_env):
    user = _pending()
    db = SignupDB(scalars=[user, None])
    monkeypatch.setattr(auth, "db_session", fake_db_session(db))
    body = auth.SignupIn(email="p@example.org", password="new-password-1", name="new")
    assert await auth.signup(body, _request()) == {"status": "check_email"}
    assert user.password_hash == "hash:new-password-1" and user.name == "new"
    assert signup_env == ["p@example.org"]
    assert any(isinstance(o, EmailToken) for o in db.added)


async def test_signup_of_an_active_account_sends_nothing(monkeypatch, signup_env):
    user = _pending()
    user.status = UserStatus.active
    db = SignupDB(scalars=[user])
    monkeypatch.setattr(auth, "db_session", fake_db_session(db))
    body = auth.SignupIn(email="p@example.org", password="new-password-1")
    assert await auth.signup(body, _request()) == {"status": "check_email"}
    assert user.password_hash == "hash:old-password" and signup_env == []


async def test_two_signups_at_once_are_not_a_500(monkeypatch, signup_env):
    db = SignupDB(scalars=[None])
    db.flush_error = IntegrityError("insert", {}, Exception("users_email_lower_key"))
    monkeypatch.setattr(auth, "db_session", fake_db_session(db))
    body = auth.SignupIn(email="race@example.org", password="new-password-1")
    assert await auth.signup(body, _request()) == {"status": "check_email"}
    assert signup_env == []


# ---------------------------------------------------------------------------- workspace deletion


class _Rows(list):
    def all(self):
        return list(self)


class DeleteDB(FakeDB):
    """Answers the key queries of delete_workspace in order."""

    def __init__(self, role, answers):
        super().__init__({workspaces.Workspace: SimpleNamespace(id="ws")})
        del self.scalars  # FakeDB keeps its scalar() queue here; this fake answers scalars() instead
        self.role = role
        self.answers = list(answers)
        self.deleted: list = []

    async def scalar(self, stmt):
        return self.role

    async def scalars(self, stmt):
        return _Rows(self.answers.pop(0))

    async def execute(self, stmt, *a, **kw):
        if str(stmt).startswith("SELECT"):
            return _Rows(self.answers.pop(0))
        return await super().execute(stmt, *a, **kw)

    async def delete(self, obj):
        self.deleted.append(obj)


async def test_deleting_a_workspace_removes_its_stored_files(monkeypatch, ws_audit):
    from virelo.services import storage

    gone: list[str] = []
    aborted: list[tuple[str, str]] = []

    async def delete(key):
        if key == "bad":
            raise RuntimeError("storage down")
        gone.append(key)

    async def abort(key, upload_id):
        aborted.append((key, upload_id))

    monkeypatch.setattr(storage, "delete", delete)
    monkeypatch.setattr(storage, "multipart_abort", abort)
    check = DeleteDB(WorkspaceRole.owner, [])
    keys = DeleteDB(None, [["a/1", "bad"], ["exp/1", ""], [("up/1", "u1")]])
    final = DeleteDB(WorkspaceRole.owner, [])
    sessions = iter([check, keys, final])

    @asynccontextmanager
    async def session(*a, **kw):
        yield next(sessions)

    monkeypatch.setattr(workspaces, "db_session", session)
    released = []

    async def collect(ws_id):
        return f"leftovers of {ws_id}"

    async def release(left):
        released.append(left)

    monkeypatch.setattr(workspaces.workspace_cleanup, "collect", collect)
    monkeypatch.setattr(workspaces.workspace_cleanup, "release", release)
    ws_id = uuid.uuid4()
    await workspaces.delete_workspace(ws_id, _p())
    assert final.deleted and gone == ["a/1", "exp/1"] and aborted == [("up/1", "u1")]
    # Sandboxes, Hub packages and running jobs are released after the commit, not before.
    assert released == [f"leftovers of {ws_id}"]


async def test_only_the_owner_deletes_and_nothing_is_read_before(monkeypatch, ws_audit):
    db = DeleteDB(WorkspaceRole.admin, [])
    monkeypatch.setattr(workspaces, "db_session", fake_db_session(db))
    with pytest.raises(HTTPException) as e:
        await workspaces.delete_workspace(uuid.uuid4(), _p())
    assert e.value.status_code == 403 and not db.deleted


# ---------------------------------------------------------------------------- /auth/me before MFA


async def test_me_hides_workspaces_until_the_second_factor(monkeypatch):
    user = SimpleNamespace(
        id=uuid.uuid4(),
        email="a@example.org",
        name="A",
        status=UserStatus.active,
        is_superadmin=False,
        totp_enabled=True,
        created_at=None,
        password_hash="h",
    )
    sess = SimpleNamespace(mfa_verified=False)

    async def principal(request):
        return deps.Principal(user=user, session=sess)  # type: ignore[arg-type]

    @asynccontextmanager
    async def no_db(*a, **kw):
        raise AssertionError("no workspace query before MFA")
        yield

    monkeypatch.setattr(auth, "load_principal", principal)
    monkeypatch.setattr(auth, "db_session", no_db)
    out = await auth.me(_request("GET"))
    assert out["mfa_verified"] is False and out["workspaces"] == [] and out["mfa_methods"] == ["totp"]


# ---------------------------------------------------------------------------- admin list limits


@pytest.mark.parametrize(
    "path", ["/api/admin/users", "/api/admin/outbox", "/api/admin/runs", "/api/admin/audit"]
)
def test_admin_lists_refuse_a_negative_limit(path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(admin.router, prefix="/api")
    app.dependency_overrides[deps.superadmin] = lambda: None
    r = TestClient(app).get(path, params={"limit": -1})
    assert r.status_code == 422  # was a database error (LIMIT must not be negative): a 500


async def test_password_change_and_totp_disable_are_rate_limited(monkeypatch):
    keys: list[str] = []

    async def limited(key, limit, window):
        keys.append(key)
        raise HTTPException(429, "Too many attempts.")

    monkeypatch.setattr(auth, "rate_limit", limited)
    u = SimpleNamespace(id=uuid.uuid4(), is_superadmin=False, totp_enabled=True)
    p = deps.Principal(user=u, session=SimpleNamespace(id="s", mfa_verified=True))  # type: ignore[arg-type]
    with pytest.raises(HTTPException) as e:
        await auth.change_password(
            auth.ChangePasswordIn(current_password="a" * 10, new_password="b" * 12), _request(), p
        )
    assert e.value.status_code == 429
    with pytest.raises(HTTPException) as e:
        await auth.totp_disable(auth.CodeIn(code="123456"), _request(), p)
    assert e.value.status_code == 429
    assert keys == [f"pw-change:{u.id}", f"mfa-disable:{u.id}"]


# ---------------------------------------------------------------------------- API keys


async def test_changing_the_password_revokes_api_keys(monkeypatch):
    user = SimpleNamespace(id=uuid.uuid4(), password_hash="old")
    db = FakeDB({User: user})
    seen: dict = {}

    async def record(*a, **kw) -> None:
        seen.update(kw)

    async def no_limit(*a, **kw) -> None:
        return None

    monkeypatch.setattr(auth, "db_session", fake_db_session(db))
    monkeypatch.setattr(auth, "audit", record)
    monkeypatch.setattr(auth, "rate_limit", no_limit)
    monkeypatch.setattr(auth, "verify_password", lambda h, pw: True)
    monkeypatch.setattr(auth, "hash_password", lambda pw: "new")
    p = deps.Principal(user=user, session=SimpleNamespace(id="s1"))  # type: ignore[arg-type]
    out = await auth.change_password(
        auth.ChangePasswordIn(current_password="x" * 10, new_password="Correct-horse-9"), _request(), p
    )
    assert out == {"ok": True, "api_keys_revoked": 0}
    assert any(q.startswith("UPDATE api_keys SET revoked_at") for q in db.executed)
    assert "api_keys_revoked" in seen


async def test_an_api_key_can_revoke_only_itself(monkeypatch):
    p = _key_principal()
    p.api_key_id = uuid.uuid4()
    other = SimpleNamespace(id=uuid.uuid4(), user_id=p.user.id, revoked_at=None)
    monkeypatch.setattr(auth, "db_session", fake_db_session(FakeDB({ApiKey: other})))
    monkeypatch.setattr(auth, "audit", _no_audit)
    with pytest.raises(HTTPException) as e:
        await auth.revoke_api_key(other.id, _request("DELETE"), p)
    assert e.value.status_code == 403
    assert other.revoked_at is None
    own = SimpleNamespace(id=p.api_key_id, user_id=p.user.id, revoked_at=None)
    monkeypatch.setattr(auth, "db_session", fake_db_session(FakeDB({ApiKey: own})))
    await auth.revoke_api_key(own.id, _request("DELETE"), p)
    assert own.revoked_at is not None


def _origin_request(auth_header: str) -> Request:
    headers = [(b"authorization", auth_header.encode()), (b"origin", b"https://evil.example")]
    return Request({"type": "http", "method": "POST", "path": "/", "headers": headers, "query_string": b""})


def test_only_virelo_keys_skip_the_origin_check(monkeypatch):
    monkeypatch.setenv("VIRELO_PUBLIC_URL", "https://virelo.example.org")
    get_settings.cache_clear()
    deps.check_origin(_origin_request("Bearer vk_abc"))
    with pytest.raises(HTTPException) as e:
        deps.check_origin(_origin_request("Bearer something-else"))
    assert e.value.status_code == 403
    get_settings.cache_clear()
