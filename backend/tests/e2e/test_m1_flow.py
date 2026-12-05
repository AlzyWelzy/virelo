# SPDX-License-Identifier: AGPL-3.0-or-later
"""End-to-end test of milestone 1 against a running stack, through the Traefik entrypoint.

Run with:  infrastructure/tests/e2e.sh tests/e2e

Creates throwaway accounts under @example.com and removes them afterwards.
"""

from __future__ import annotations

import json
import re
import uuid

import httpx
import pyotp
import pytest
from sqlalchemy import create_engine, text

from virelo.config import get_settings
from virelo.security import crypto
from virelo.security.passwords import hash_password

BASE = "http://traefik:8000"
PW = "correct-horse-battery-9"
# Reserved (RFC 2606: example.com and its subdomains never receive mail). Each test run gets its own subdomain,
# so its cleanup removes only its own accounts while other runs against the same stack are still going.
RUN = f"r{uuid.uuid4().hex[:10]}"
DOMAIN = f"{RUN}.example.com"
STALE_HOURS = 6  # accounts that crashed runs left behind are removed by later runs


@pytest.fixture(scope="module", autouse=True)
def reset_rate_limits():
    """All test traffic comes from one container IP; clear the limiter so repeated runs don't trip it."""
    import redis

    r = redis.from_url(get_settings().valkey_url)
    for k in r.scan_iter("rl:*"):
        r.delete(k)
    r.close()


@pytest.fixture(scope="module")
def owner_db():
    eng = create_engine(get_settings().database_owner_url)
    yield eng
    mine, stale = f"e2e-%@{DOMAIN}", "e2e-%@%example.com"
    with eng.begin() as c:
        ids = [
            r[0]
            for r in c.execute(
                text(f"""select id from users where email like :mine
                         or (email like :stale and created_at < now() - interval '{STALE_HOURS} hours')"""),
                {"mine": mine, "stale": stale},
            )
        ]
        if ids:
            c.execute(text("delete from workspaces where created_by = any(:ids)"), {"ids": ids})
            c.execute(text("delete from users where id = any(:ids)"), {"ids": ids})
        c.execute(
            text(f"""delete from email_outbox where to_address like :mine
                     or (to_address like :stale and created_at < now() - interval '{STALE_HOURS} hours')"""),
            {"mine": mine, "stale": stale},
        )
    eng.dispose()


class Client(httpx.Client):
    """The session cookie is Secure (public URL is https); inside the stack we talk plain http to Traefik,
    so re-attach it as a plain cookie after it is set."""

    def request(self, *a, **kw):  # type: ignore[override]
        r = super().request(*a, **kw)
        if "virelo_session" in r.cookies:
            self.cookies.clear()
            self.cookies.set("virelo_session", r.cookies["virelo_session"])
        return r


def client() -> httpx.Client:
    return Client(base_url=BASE, timeout=60, headers={"Origin": get_settings().public_url})


def digits(s: str) -> str:
    """Strip thousands separators and markdown/LaTeX formatting: '1{,}218 760.125' -> '1218760.125'."""
    return re.sub(r"[^\d.]", "", s.replace(". ", " "))


def outbox_token(db, email: str, path: str) -> str:
    with db.begin() as c:
        body = c.execute(
            text("select body_text from email_outbox where to_address = :e order by created_at desc limit 1"),
            {"e": email},
        ).scalar_one()
    m = re.search(rf"{re.escape(path)}\?token=([\w-]+)", body)
    assert m, body
    return m.group(1)


def make_admin(db) -> tuple[str, str]:
    email = f"e2e-admin-{uuid.uuid4().hex[:8]}@{DOMAIN}"
    secret = pyotp.random_base32()
    uid = uuid.uuid4()
    with db.begin() as c:
        c.execute(
            text("""insert into users (id, email, name, password_hash, status, is_superadmin, totp_enabled,
                          totp_secret_enc, quotas, signup_note, email_verified_at)
                          values (:id, :e, 'E2E admin', :pw, 'active', true, true, :t, '{}', '', now())"""),
            {"id": uid, "e": email, "pw": hash_password(PW), "t": crypto.encrypt(secret, f"totp:{uid}")},
        )
    return email, secret


def signup_and_activate(db, admin: httpx.Client, name: str) -> tuple[str, httpx.Client]:
    email = f"e2e-{name}-{uuid.uuid4().hex[:8]}@{DOMAIN}"
    c = client()
    r = c.post("/api/auth/signup", json={"email": email, "password": PW, "name": name})
    assert r.status_code == 201, r.text
    # Login before verification is refused with a clear reason.
    r = c.post("/api/auth/login", json={"email": email, "password": PW})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "email_unverified"
    r = c.post("/api/auth/verify-email", json={"token": outbox_token(db, email, "/verify-email")})
    assert r.json()["status"] == "pending_approval", r.text
    r = c.post("/api/auth/login", json={"email": email, "password": PW})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "pending_approval"
    users = admin.get("/api/admin/users", params={"status": "pending_approval", "q": email}).json()
    assert len(users) == 1
    r = admin.post(f"/api/admin/users/{users[0]['id']}/approve")
    assert r.status_code == 200 and r.json()["status"] == "active", r.text
    r = c.post("/api/auth/login", json={"email": email, "password": PW})
    assert r.status_code == 200 and r.json() == {"mfa_required": False}, r.text
    return email, c


def test_full_flow(owner_db):
    # --- administrator with TOTP: password alone is not enough
    a_email, a_secret = make_admin(owner_db)
    admin = client()
    assert admin.post("/api/auth/login", json={"email": a_email, "password": PW}).json() == {
        "mfa_required": True
    }
    r = admin.get("/api/admin/overview")
    assert r.status_code == 401 and r.json()["detail"]["code"] == "mfa_required"
    assert admin.post("/api/auth/login/mfa", json={"code": "000000"}).status_code == 401
    assert admin.post("/api/auth/login/mfa", json={"code": pyotp.TOTP(a_secret).now()}).status_code == 200
    assert admin.get("/api/admin/overview").status_code == 200
    # forward-auth gate for /admin and /ops
    assert admin.get("/api/internal/forward-auth/superadmin").status_code == 200

    # --- two ordinary users
    _, alice = signup_and_activate(owner_db, admin, "alice")
    _, bob = signup_and_activate(owner_db, admin, "bob")
    assert alice.get("/api/admin/overview").status_code == 403
    assert alice.get("/api/internal/forward-auth/superadmin").status_code == 401

    me = alice.get("/api/auth/me").json()
    assert len(me["workspaces"]) == 1 and me["workspaces"][0]["role"] == "owner"
    ws = me["workspaces"][0]["id"]
    conv = alice.post(f"/api/workspaces/{ws}/conversations", json={}).json()

    # --- chat turn with a tool, streamed over SSE
    r = alice.post(
        f"/api/conversations/{conv['id']}/messages",
        json={"content": "Use the calculate tool to compute 1234.5 * 987.25 and tell me the exact result."},
    )
    assert r.status_code == 201, r.text
    run_id = r.json()["run"]["id"]
    # a second message while the first is running is refused
    assert alice.post(f"/api/conversations/{conv['id']}/messages", json={"content": "hi"}).status_code == 409

    events = []
    with alice.stream("GET", f"/api/runs/{run_id}/events", timeout=300) as s:
        for line in s.iter_lines():
            if line.startswith("data: "):
                ev = json.loads(line[6:])
                events.append(ev)
                if ev["type"] == "done":
                    break
    types = [e["type"] for e in events]
    assert "tool_call" in types and "text" in types, events
    done = events[-1]
    assert done["type"] == "done" and done["run"]["status"] == "succeeded", done
    assert done["run"]["usage"]["output_tokens"] > 0

    full = alice.get(f"/api/conversations/{conv['id']}").json()
    assistant = [m for m in full["messages"] if m["role"] == "assistant"]
    assert assistant and "1218760.125" in digits(assistant[0]["content"]), assistant
    assert any(p["type"] == "tool_call" and p["name"] == "calculate" for p in assistant[0]["parts"])
    assert full["title"] != "New conversation"

    # --- follow-up turn keeps context
    r = alice.post(
        f"/api/conversations/{conv['id']}/messages",
        json={"content": "Divide that result by 5. Reply with just the number."},
    )
    run2 = r.json()["run"]["id"]
    with alice.stream("GET", f"/api/runs/{run2}/events", timeout=300) as s:
        for line in s.iter_lines():
            if line.startswith("data: ") and json.loads(line[6:])["type"] == "done":
                break
    msgs = alice.get(f"/api/conversations/{conv['id']}").json()["messages"]
    assert "243752.025" in digits(msgs[-1]["content"]), msgs[-1]

    # --- isolation: bob cannot see or touch alice's data
    assert bob.get(f"/api/conversations/{conv['id']}").status_code == 404
    assert bob.get(f"/api/workspaces/{ws}").status_code == 404
    assert bob.get(f"/api/workspaces/{ws}/conversations").status_code == 404
    assert bob.post(f"/api/conversations/{conv['id']}/messages", json={"content": "x"}).status_code == 404
    assert bob.get(f"/api/runs/{run_id}").status_code == 404
    assert bob.get(f"/api/runs/{run_id}/events").status_code == 404
    assert bob.delete(f"/api/conversations/{conv['id']}").status_code == 404
    assert bob.post(f"/api/workspaces/{ws}/members", json={"email": "x@example.com"}).status_code == 404

    # --- cross-site request with the session cookie is refused
    evil = httpx.Client(base_url=BASE, headers={"Origin": "https://evil.example"}, cookies=alice.cookies)
    assert evil.post(f"/api/workspaces/{ws}/conversations", json={}).status_code == 403

    # --- audit trail recorded the approvals
    audit = admin.get("/api/admin/audit", params={"action": "admin.user_approve"}).json()
    assert len(audit) >= 2
