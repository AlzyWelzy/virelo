# SPDX-License-Identifier: AGPL-3.0-or-later
"""Identity hardening, round 2: outbox bodies and setup links only while email can't be sent, password reset
revoking API keys, login failures counted per address and network, account deletion confirmed with a passkey
or a fresh single sign-on, serialized second-factor removal, and the owner-rows migration.

No database, Valkey or mail server (recording fakes, as in test_auth_flows).
"""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from tests.unit.test_auth_flows import FakeDB, _no_audit, _request, fake_db_session
from virelo.api import deps
from virelo.api.routers import admin, auth, collab_data, passkeys, sso
from virelo.db.models import EmailToken, Session, TokenPurpose, User, UserStatus
from virelo.services import auth_state

# ---------------------------------------------------------------------------- fakes


class FakeValkey:
    """incr / expire / get / set (with nx) / getdel, enough for rate limits and auth_state."""

    def __init__(self) -> None:
        self.data: dict[str, int | str] = {}

    async def incr(self, key):
        self.data[key] = int(self.data.get(key, 0)) + 1
        return self.data[key]

    async def expire(self, key, s):
        return True

    async def get(self, key):
        v = self.data.get(key)
        return None if v is None else str(v)

    async def set(self, key, value, ex=None, nx=False):
        if nx and key in self.data:
            return None
        self.data[key] = value
        return True

    async def getdel(self, key):
        return self.data.pop(key, None)


@pytest.fixture
def kv(monkeypatch) -> FakeValkey:
    v = FakeValkey()
    monkeypatch.setattr(deps, "valkey", lambda: v)
    monkeypatch.setattr(auth_state, "_store", lambda: v)
    return v


class Rows(list):
    def all(self):
        return list(self)


class ListDB(FakeDB):
    def __init__(self, rows=(), **kw):
        super().__init__(**kw)
        del self.scalars  # the queue attribute would shadow the method below
        self.rows = list(rows)

    async def scalars(self, stmt):
        return Rows(self.rows)


# ---------------------------------------------------------------------------- 1. outbox and setup links


def _outbox_row():
    return SimpleNamespace(
        id=uuid.uuid4(),
        to_address="a@example.org",
        subject="Reset your Virelo password",
        body_text="Choose a new password: https://v.example/reset-password?token=SECRET",
        status="queued",
        provider="",
        error="",
        attempts=0,
        created_at=SimpleNamespace(isoformat=lambda: "2026-01-01T00:00:00+00:00"),
        sent_at=None,
    )


@pytest.mark.parametrize(("provider", "hidden"), [("", False), ("smtp", True), ("resend", True)])
async def test_outbox_bodies_only_while_no_provider_is_configured(monkeypatch, provider, hidden):
    async def cfg(s):
        return {"provider": provider}, {}

    monkeypatch.setattr(admin.email_service, "load_config", cfg)
    monkeypatch.setattr(admin, "db_session", fake_db_session(ListDB([_outbox_row()])))
    [item] = await admin.outbox(limit=10)
    assert (
        item["to"] == "a@example.org" and item["subject"].startswith("Reset") and item["status"] == "queued"
    )
    assert item["body_hidden"] is hidden
    assert (item["body"] is None) is hidden
    assert ("SECRET" in str(item)) is not hidden


@pytest.mark.parametrize(("provider", "shown"), [("", True), ("brevo", False)])
async def test_invite_setup_link_only_while_email_cant_be_sent(monkeypatch, provider, shown):
    async def cfg(s):
        return {"provider": provider}, {}

    async def send(s, to, subject, body):
        return "oid"

    async def nothing(*a, **kw):
        return None

    async def token(s, u, purpose):
        return "TOKEN"

    monkeypatch.setattr(admin.email_service, "load_config", cfg)
    monkeypatch.setattr(admin, "send_email", send)
    monkeypatch.setattr(admin, "notify_after_commit", nothing)
    monkeypatch.setattr(admin, "issue_email_token", token)
    monkeypatch.setattr(admin, "audit", _no_audit)
    db = FakeDB(scalars=[None])

    async def flush():
        for o in db.added:
            o.id = o.id or uuid.uuid4()

    db.flush = flush  # type: ignore[method-assign]
    monkeypatch.setattr(admin, "db_session", fake_db_session(db))
    me = deps.Principal(user=SimpleNamespace(id=uuid.uuid4()), session=None)  # type: ignore[arg-type]
    out = await admin.invite_user(admin.InviteIn(email="new@example.org"), _request(), me)
    assert (out["setup_link"] is not None) is shown and out["emailed"] is not shown
    if shown:
        assert out["setup_link"].endswith("token=TOKEN")


def test_audit_never_gets_links():
    # Every audit() call in the identity routers passes metadata only: no keyword that could carry an emailed
    # link, a token or a message body.
    names = ("admin", "admin_identity", "auth", "collab_data", "passkeys", "sso", "workspaces", "workspaceui")
    folder = Path(admin.__file__).parent
    src = "\n".join((folder / f"{n}.py").read_text() for n in names)
    calls = src.split("await audit(")[1:]
    assert len(calls) > 30
    for chunk in calls:
        call = chunk[: chunk.find("\n    )") if "\n    )" in chunk else 600]
        for bad in ("link=", "url=", "token=", "setup=", "body=", "body_text="):
            assert f" {bad}" not in call and f"({bad}" not in call, (bad, call[:200])


# ---------------------------------------------------------------------------- 2. reset revokes API keys


async def test_password_reset_revokes_api_keys_and_says_so(monkeypatch):
    user = SimpleNamespace(
        id=uuid.uuid4(), status=UserStatus.active, email_verified_at="x", password_hash="old"
    )
    row = SimpleNamespace(purpose=TokenPurpose.reset_password, used_at=None, expires_at=None, user_id=user.id)

    class ResetDB(FakeDB):
        async def execute(self, stmt, *a, **kw):
            await super().execute(stmt, *a, **kw)
            return SimpleNamespace(rowcount=3 if str(stmt).startswith("UPDATE api_keys") else 1)

    db = ResetDB({EmailToken: row, User: user})
    audits: list[dict] = []

    async def record(s, action, **kw):
        audits.append({"action": action, **kw})

    async def consume(s, token, purpose):
        return user

    async def no_limit(*a, **kw):
        return None

    monkeypatch.setattr(auth, "db_session", fake_db_session(db))
    monkeypatch.setattr(auth, "consume_token", consume)
    monkeypatch.setattr(auth, "rate_limit", no_limit)
    monkeypatch.setattr(auth, "audit", record)
    monkeypatch.setattr(auth, "hash_password", lambda pw: "new")
    out = await auth.reset(auth.ResetIn(token="t", password="a-long-password-1"), _request())
    assert out == {"ok": True, "api_keys_revoked": 3}
    assert any(q.startswith("DELETE FROM sessions") for q in db.executed)
    assert any(q.startswith("UPDATE api_keys SET revoked_at") for q in db.executed)
    assert audits[-1]["action"] == "auth.password_set" and audits[-1]["api_keys_revoked"] == 3


# ---------------------------------------------------------------------------- 3. login failures


def _login_env(monkeypatch, *, ok_password: str = "right-password-1"):
    user = SimpleNamespace(
        id=uuid.uuid4(),
        email="victim@example.org",
        password_hash="h",
        status=UserStatus.active,
        totp_enabled=False,
        last_login_at=None,
    )

    @asynccontextmanager
    async def session(*a, **kw):
        yield FakeDB({User: user}, scalars=[user, False])

    async def nothing(*a, **kw):
        return False

    async def no_passkey(s, uid):
        return False

    monkeypatch.setattr(auth, "db_session", session)
    monkeypatch.setattr(auth, "verify_password", lambda h, pw: pw == ok_password)
    monkeypatch.setattr(auth, "needs_rehash", lambda h: False)
    monkeypatch.setattr(auth, "audit", _no_audit)
    monkeypatch.setattr(auth, "set_actor", nothing)
    monkeypatch.setattr(auth, "user_has_passkey", no_passkey)
    monkeypatch.setattr(auth, "cancel_deletion_on_login", nothing)
    monkeypatch.setattr(auth, "ensure_personal_workspace", nothing)
    return user


def _from(ip: str):
    return _request_with({"cf-connecting-ip": ip})


def _request_with(headers: dict[str, str]):
    from starlette.requests import Request

    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/",
            "headers": [(k.encode(), v.encode()) for k, v in headers.items()],
            "query_string": b"",
        }
    )


async def _try(ip: str, pw: str) -> int:
    from starlette.responses import Response

    try:
        await auth.login(auth.LoginIn(email="victim@example.org", password=pw), _from(ip), Response())
        return 200
    except HTTPException as e:
        return e.status_code


async def test_failures_elsewhere_dont_lock_the_owner_out(monkeypatch, kv):
    _login_env(monkeypatch)
    codes = [await _try("203.0.113.9", f"guess-{i}-xxxx") for i in range(11)]
    assert codes[:10] == [401] * 10 and codes[10] == 429
    # The owner, on another network, still signs in.
    assert await _try("198.51.100.7", "right-password-1") == 200
    # Successful sign-ins don't count as failures.
    for _ in range(12):
        assert await _try("198.51.100.7", "right-password-1") in (200, 429)


async def test_slow_guessing_from_many_networks_hits_the_address_ceiling(monkeypatch, kv):
    _login_env(monkeypatch)
    for i in range(auth.LOGIN_FAILURES_PER_ADDRESS):
        assert await _try(f"203.0.113.{i}", "wrong-password-x") == 401
    assert await _try("192.0.2.200", "wrong-password-x") == 429
    assert await _try("192.0.2.201", "right-password-1") == 429  # the ceiling holds for 10 minutes


def test_failure_keys_use_the_same_client_ip_as_everything_else():
    r = _request_with({"cf-connecting-ip": "203.0.113.5", "x-real-ip": "10.0.0.2"})
    ip = deps.client_ip(r)
    assert ip == "203.0.113.5"
    keys = [k for k, _ in auth.login_failure_keys("a@example.org", ip)]
    assert keys == ["login-fail:a@example.org:203.0.113.5", "login-fail-email:a@example.org"]


# ---------------------------------------------------------------------------- 4. deletion re-authentication


def _del_user(**kw):
    base = dict(
        id=uuid.uuid4(), email="d@example.org", password_hash=None, totp_enabled=False, totp_secret_enc=None
    )
    return SimpleNamespace(**(base | kw))


def _p(user, session_id="sid"):
    return deps.Principal(user=user, session=SimpleNamespace(id=session_id, mfa_verified=True))  # type: ignore[arg-type]


async def test_passkey_confirms_deletion_without_a_password(monkeypatch):
    seen = {}

    async def check(s, p, credential):
        seen["credential"] = credential
        return credential == {"good": True}

    monkeypatch.setattr(collab_data, "check_reauth", check)
    u = _del_user()
    body = collab_data.DeleteAccountIn(passkey={"good": True}, confirm=u.email)
    assert await collab_data._reauth_problem(None, u, body, _p(u)) == (None, "passkey")
    body = collab_data.DeleteAccountIn(passkey={"good": False}, confirm=u.email)
    problem, method = await collab_data._reauth_problem(None, u, body, _p(u))
    assert problem and method == "passkey"


async def test_fresh_sso_confirms_deletion_but_totp_still_applies(monkeypatch, kv):
    u = _del_user()
    body = collab_data.DeleteAccountIn(confirm=u.email)
    problem, method = await collab_data._reauth_problem(None, u, body, _p(u))
    assert problem and "password" in problem and method == "none"
    await auth_state.put("sso-fresh", "sid", {"provider": "acme"}, sso.SSO_FRESH_S)
    assert await collab_data._reauth_problem(None, u, body, _p(u)) == (None, "sso")
    # only for the session that signed in
    assert (await collab_data._reauth_problem(None, u, body, _p(u, "other")))[0]
    # an authenticator app still has to be answered
    u2 = _del_user(totp_enabled=True, totp_secret_enc=b"x")

    async def bad_code(user, code):
        return False

    monkeypatch.setattr(collab_data, "totp_ok", bad_code)
    problem, method = await collab_data._reauth_problem(None, u2, body, _p(u2))
    assert problem == collab_data._TOTP_NEEDED and method == "sso"


async def test_password_path_is_unchanged(monkeypatch, kv):
    from virelo.security import passwords

    u = _del_user(password_hash=passwords.hash_password("right-pass-1"))
    await auth_state.put("sso-fresh", "sid", {"provider": "acme"}, 300)
    # A wrong password is still wrong, even with a fresh single sign-on on the session.
    body = collab_data.DeleteAccountIn(password="wrong-pass-1", confirm=u.email)
    assert (await collab_data._reauth_problem(None, u, body, _p(u)))[0] == "Your password is incorrect."


async def test_reauth_challenge_is_single_use_and_session_bound(monkeypatch, kv):
    calls = []

    async def check(s, user_id, credential, challenge):
        calls.append(challenge)
        return SimpleNamespace(), None

    monkeypatch.setattr(passkeys, "check_own_assertion", check)
    u = _del_user()
    await auth_state.put("passkey-reauth", "sid", {"challenge": passkeys._b64(b"c" * 32)}, 300)
    assert not await passkeys.check_reauth(None, _p(u, "other"), {})
    assert await passkeys.check_reauth(None, _p(u), {})
    assert not await passkeys.check_reauth(None, _p(u), {})  # used up
    assert calls == [b"c" * 32]


async def test_fresh_sso_mark_expires_with_its_ttl(kv):
    await auth_state.put("sso-fresh", "sid", {"provider": "acme"}, sso.SSO_FRESH_S)
    assert await sso.fresh_sso("sid") == "acme"
    assert await sso.fresh_sso("nope") is None
    assert sso.SSO_FRESH_S == 300


# ---------------------------------------------------------------------------- (b) second factors race


async def test_totp_disable_rechecks_the_passkey_under_the_lock(monkeypatch):
    admin_user = SimpleNamespace(id=uuid.uuid4(), is_superadmin=True, totp_enabled=True, totp_secret_enc=b"x")
    db = FakeDB({User: admin_user})

    async def no_limit(*a, **kw):
        return None

    async def gone(s, uid):  # the passkey was deleted by a concurrent request
        return False

    monkeypatch.setattr(auth, "db_session", fake_db_session(db))
    monkeypatch.setattr(auth, "rate_limit", no_limit)
    monkeypatch.setattr(auth, "user_has_passkey", gone)
    # The request itself was authorized while the passkey still existed.
    p = deps.Principal(user=admin_user, session=SimpleNamespace(id="s", mfa_verified=True), has_passkey=True)  # type: ignore[arg-type]
    with pytest.raises(HTTPException) as e:
        await auth.totp_disable(auth.CodeIn(code="123456"), _request(), p)
    assert e.value.status_code == 400 and admin_user.totp_enabled is True
    assert "pg_advisory_xact_lock" in db.executed[0] and "second-factors" not in db.executed[0]


async def test_passkey_delete_takes_the_same_lock(monkeypatch):
    db = FakeDB()  # the passkey isn't found after the lock: 404
    monkeypatch.setattr(passkeys, "db_session", fake_db_session(db))
    u = SimpleNamespace(id=uuid.uuid4())
    with pytest.raises(HTTPException) as e:
        await passkeys.delete_passkey(
            uuid.uuid4(), _request(), deps.Principal(user=u, session=SimpleNamespace(id="s"))
        )  # type: ignore[arg-type]
    assert e.value.status_code == 404 and "pg_advisory_xact_lock" in db.executed[0]


async def test_lock_key_is_per_user():
    seen = []

    class DB:
        async def execute(self, stmt, params):
            seen.append(params["k"])

    a, b = uuid.uuid4(), uuid.uuid4()
    await deps.lock_second_factors(DB(), a)
    await deps.lock_second_factors(DB(), b)
    assert seen == [f"second-factors:{a}", f"second-factors:{b}"]


# ---------------------------------------------------------------------------- (a) migration


def test_owner_rows_migration_chains_and_guards_owners():
    path = next(
        Path(__file__).resolve().parents[2].glob("src/virelo/db/migrations/versions/harden_identity_01_*.py")
    )
    src = path.read_text()
    assert 'revision = "harden_identity_01"' in src and 'down_revision = "byok_01"' in src
    from importlib import util

    spec = util.spec_from_file_location("m", path)
    m = util.module_from_spec(spec)
    spec.loader.exec_module(m)  # type: ignore[union-attr]
    for policy in ("wm_insert", "wm_update", "wm_delete"):
        assert f"CREATE POLICY {policy} ON workspace_members" in m.UPGRADE_SQL
        assert f"CREATE POLICY {policy} ON workspace_members" in m.DOWNGRADE_SQL
    upd = m.UPGRADE_SQL[m.UPGRADE_SQL.index("CREATE POLICY wm_update") :]
    assert "WITH CHECK" in upd.split("CREATE POLICY wm_delete")[0]
    assert "role <> 'owner'" in m.UPGRADE_SQL
    sql = Path(__file__).resolve().parents[3] / "tests/sql/rls_workspace_owners.sql"
    assert "SELECT 'PASS:" in sql.read_text()


def test_session_model_unchanged():
    # Fresh single sign-on is recorded in Valkey by session id, not in a new column.
    assert "sso" not in " ".join(c.name for c in Session.__table__.columns)
