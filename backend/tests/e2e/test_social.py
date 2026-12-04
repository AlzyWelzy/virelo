# SPDX-License-Identifier: AGPL-3.0-or-later
"""End-to-end test of social publishing against a running stack and a local fake Mastodon server.

Never contacts a real social platform: the only platform is `fake_mastodon.py`, started in this test container
and allow-listed by an administrator as a local server. Covers the admin settings, connecting through the real
OAuth redirect flow (PKCE and browser binding), composing with an image, publishing now, idempotent retries
after a server error, scheduling and rescheduling, dry runs, approvals with notifications, the kill switch,
engagement, audit and events, and isolation between workspaces and roles.

Run with:  infrastructure/tests/e2e.sh tests/e2e/test_social.py
"""

from __future__ import annotations

import io
import time
import uuid
from datetime import UTC, datetime, timedelta
from http.cookies import SimpleCookie
from urllib.parse import urlsplit

import httpx
import pyotp
import pytest
from PIL import Image
from sqlalchemy import text

from tests.e2e.fake_mastodon import FakeMastodon
from tests.e2e.test_m1_flow import (  # noqa: F401  (fixtures)
    BASE,
    PW,
    client,
    make_admin,
    owner_db,
    reset_rate_limits,
    signup_and_activate,
)
from virelo.config import get_settings


def admin_client(db):
    email, secret = make_admin(db)
    admin = client()
    admin.post("/api/auth/login", json={"email": email, "password": PW})
    assert admin.post("/api/auth/login/mfa", json={"code": pyotp.TOTP(secret).now()}).status_code == 200
    return admin


def wait_for(fn, timeout: float = 180, every: float = 1.0):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = fn()
        if last:
            return last
        time.sleep(every)
    raise AssertionError(f"timed out; last value: {last!r}")


def post_in(c, post_id: str, *statuses: str, timeout: float = 180) -> dict:
    return wait_for(
        lambda: (p := c.get(f"/api/social/posts/{post_id}").json())["status"] in statuses and p, timeout
    )


def notifications(c) -> list[dict]:
    return c.get("/api/notifications").json()["items"]


def png(w: int = 640, h: int = 480) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (30, 120, 200)).save(buf, "PNG")
    return buf.getvalue()


@pytest.fixture(scope="module")
def fake():
    with FakeMastodon() as f:
        yield f


@pytest.fixture(scope="module")
def admin(owner_db):  # noqa: F811  (fixture imported above)
    a = admin_client(owner_db)
    yield a
    a.put("/api/admin/social/network", json={"private_hosts": []})


def test_social(owner_db, fake, admin):  # noqa: F811  (fixture imported above)
    # --- administrator: external platforms are off until configured; local servers must be allow-listed
    plats = {p["key"]: p for p in admin.get("/api/admin/social/platforms").json()["platforms"]}
    assert plats["mastodon"]["usable"] and plats["bluesky"]["usable"]
    assert not any(
        plats[k]["usable"] for k in ("linkedin", "x", "facebook", "instagram", "youtube", "tiktok")
    )
    r = admin.put("/api/admin/social/platforms/linkedin", json={"enabled": True})
    assert r.status_code == 400, r.text
    r = admin.put(
        "/api/admin/social/platforms/linkedin", json={"client_id": "cid", "client_secret": "top-secret"}
    )
    assert r.status_code == 200 and r.json()["client_secret_set"] and "top-secret" not in r.text
    assert (
        admin.put(
            "/api/admin/social/platforms/linkedin", json={"client_id": "", "client_secret": ""}
        ).status_code
        == 200
    )

    _, alice = signup_and_activate(owner_db, admin, "alice")
    _, bob = signup_and_activate(owner_db, admin, "bob")
    dave_email, dave = signup_and_activate(owner_db, admin, "dave")
    carol_email, carol = signup_and_activate(owner_db, admin, "carol")
    assert alice.put("/api/admin/social/network", json={"private_hosts": [fake.host]}).status_code in (
        401,
        403,
    )
    ws = alice.get("/api/auth/me").json()["workspaces"][0]["id"]
    bob_ws = bob.get("/api/auth/me").json()["workspaces"][0]["id"]
    for email, role in ((dave_email, "member"), (carol_email, "viewer")):
        assert (
            alice.post(f"/api/workspaces/{ws}/members", json={"email": email, "role": role}).status_code
            == 201
        )

    avail = {p["key"]: p["available"] for p in alice.get("/api/social/platforms").json()}
    assert avail["mastodon"] and not avail["linkedin"]
    r = alice.post(f"/api/workspaces/{ws}/social/accounts/connect", json={"platform": "linkedin"})
    assert r.status_code == 409
    # A private address is refused until an administrator allows that exact server.
    r = alice.post(f"/api/workspaces/{ws}/social/accounts/connect",
                   json={"platform": "mastodon", "instance_url": fake.base})  # fmt: skip
    assert r.status_code == 422 and "https" in r.json()["detail"], r.text
    r = admin.put("/api/admin/social/network", json={"private_hosts": [fake.host]})
    assert r.status_code == 200 and r.json() == {"private_hosts": [fake.host]}

    # --- connect: Virelo registers an app on the server, then the browser goes through OAuth
    assert dave.post(f"/api/workspaces/{ws}/social/accounts/connect",
                     json={"platform": "mastodon", "instance_url": fake.base}).status_code == 403  # fmt: skip
    assert bob.post(f"/api/workspaces/{ws}/social/accounts/connect",
                    json={"platform": "mastodon", "instance_url": fake.base}).status_code == 404  # fmt: skip
    r = alice.post(f"/api/workspaces/{ws}/social/accounts/connect",
                   json={"platform": "mastodon", "instance_url": fake.base})  # fmt: skip
    assert r.status_code == 200, r.text
    authorize_url = r.json()["authorize_url"]
    assert authorize_url.startswith(f"{fake.base}/oauth/authorize?") and "code_challenge=" in authorize_url
    bind = SimpleCookie()
    for h in r.headers.get_list("set-cookie"):
        bind.load(h)
    [(bind_name, morsel)] = [(k, m) for k, m in bind.items() if k.startswith("virelo_social_")]
    assert morsel["httponly"] and morsel["path"] == "/api/social/oauth"
    back = httpx.get(authorize_url, follow_redirects=False)  # the "browser" at the fake server
    assert back.status_code == 302
    callback = urlsplit(back.headers["location"])
    assert callback.path == "/api/social/oauth/callback"
    query = callback.query
    # The browser comes back with its cookies (sent explicitly: the session and binding cookies are Secure
    # when the public URL is https, and this test talks plain http to the stack).
    session = alice.cookies["virelo_session"]

    def browser(cookies: str) -> httpx.Response:
        return httpx.get(f"{BASE}/api/social/oauth/callback?{query}", headers={"cookie": cookies,
                         "origin": get_settings().public_url}, follow_redirects=False)  # fmt: skip

    # Another browser (no binding cookie), even with the same person's session, achieves nothing.
    r = browser(f"virelo_session={session}")
    assert r.status_code == 303 and "connect_error=expired" in r.headers["location"]
    # Someone else's session with the right binding cookie is refused too (and uses the state up).
    r = browser(f"{bind_name}={morsel.value}; virelo_session={bob.cookies['virelo_session']}")
    assert r.status_code == 303 and "connect_error=signed_out" in r.headers["location"], r.headers["location"]
    assert alice.get(f"/api/workspaces/{ws}/social/accounts").json() == []
    # So start again, and come back properly.
    r = alice.post(f"/api/workspaces/{ws}/social/accounts/connect",
                   json={"platform": "mastodon", "instance_url": fake.base})  # fmt: skip
    bind = SimpleCookie()
    for h in r.headers.get_list("set-cookie"):
        bind.load(h)
    [(bind_name, morsel)] = [(k, m) for k, m in bind.items() if k.startswith("virelo_social_")]
    query = urlsplit(httpx.get(r.json()["authorize_url"], follow_redirects=False).headers["location"]).query
    r = browser(f"{bind_name}={morsel.value}; virelo_session={session}")
    assert r.status_code == 303 and f"/w/{ws}/social" in r.headers["location"], r.headers.get("location")
    assert "connected=1" in r.headers["location"], r.headers["location"]
    # The code and state are single-use.
    r = browser(f"{bind_name}={morsel.value}; virelo_session={session}")
    assert "connect_error" in r.headers["location"]

    accounts = alice.get(f"/api/workspaces/{ws}/social/accounts").json()
    assert len(accounts) == 1
    acc = accounts[0]
    assert acc["platform"] == "mastodon" and acc["handle"] == f"@alice@{fake.ip}" and acc["char_limit"] == 500
    assert acc["instance_url"] == fake.base and acc["status"] == "active"
    tokens = set(fake.state.tokens)
    raw = alice.get(f"/api/workspaces/{ws}/social/accounts").text
    assert tokens and not any(t in raw for t in tokens)
    with owner_db.begin() as c:
        enc = c.execute(text("select secret_enc from social_credentials where account_id = :a"),
                        {"a": acc["id"]}).scalar_one()  # fmt: skip
    assert not any(t.encode() in bytes(enc) for t in tokens)  # encrypted at rest

    # --- isolation: other workspaces and roles
    assert bob.get(f"/api/workspaces/{ws}/social/accounts").status_code == 404
    assert bob.patch(f"/api/social/accounts/{acc['id']}", json={"max_per_day": 1}).status_code == 404
    assert bob.delete(f"/api/social/accounts/{acc['id']}").status_code == 404
    r = bob.post(f"/api/workspaces/{bob_ws}/social/posts",
                 json={"body": "hijack", "targets": [{"account_id": acc["id"]}]})  # fmt: skip
    assert r.status_code == 422, r.text
    assert carol.get(f"/api/workspaces/{ws}/social/accounts").status_code == 200
    assert carol.post(f"/api/workspaces/{ws}/social/posts", json={"body": "x"}).status_code == 403
    assert (
        carol.patch(f"/api/workspaces/{ws}/social/settings", json={"require_approval": False}).status_code
        == 403
    )
    assert dave.patch(f"/api/social/accounts/{acc['id']}", json={"max_per_day": 1}).status_code == 403

    # --- compose with an image, preview, publish now
    up = alice.post(f"/api/workspaces/{ws}/assets", files={"file": ("e2e-social.png", png(), "image/png")})
    assert up.status_code == 201, up.text
    asset = up.json()
    draft = {"body": "Launch day! Read more:", "hashtags": ["launch", "#Virelo"], "link_url": "https://example.com/news",
             "media": [{"asset_id": asset["id"], "alt": "A blue square"}],
             "targets": [{"account_id": acc["id"]}]}  # fmt: skip
    [pv] = alice.post(f"/api/workspaces/{ws}/social/preview", json=draft).json()
    assert pv["text"] == "Launch day! Read more:\n\nhttps://example.com/news\n\n#launch #Virelo"
    assert pv["limit"] == 500 and pv["characters"] == len("Launch day! Read more:\n\n") + 23 + len(
        "\n\n#launch #Virelo"
    )
    assert pv["problems"] == []
    post = alice.post(f"/api/workspaces/{ws}/social/posts", json=draft).json()
    assert post["status"] == "draft"
    assert bob.get(f"/api/social/posts/{post['id']}").status_code == 404
    assert bob.post(f"/api/social/posts/{post['id']}/schedule", json={}).status_code == 404
    r = alice.post(f"/api/social/posts/{post['id']}/schedule", json={})
    assert r.status_code == 200 and r.json()["status"] == "scheduled" and r.json()["scheduler_started"], (
        r.text
    )
    done = post_in(alice, post["id"], "published", "failed")
    assert done["status"] == "published", done
    [t] = done["targets"]
    assert t["url"].startswith(f"{fake.base}/@alice/") and t["attempts"] == 1
    [sent] = [s for s in fake.state.statuses.values() if s["url"] == t["url"]]
    assert sent["content"] == pv["text"] and sent["visibility"] == "public" and len(sent["media_ids"]) == 1
    media = fake.state.media[sent["media_ids"][0]]
    assert media["description"] == "A blue square" and media["head"] == b"\x89PNG"
    assert fake.state.status_requests[-1]["idempotency_key"] == f"virelo-{t['id']}"

    # audit and event
    with owner_db.begin() as c:
        actions = [
            r[0] for r in c.execute(text("select action from audit_log where workspace_id = :w"), {"w": ws})
        ]
    assert (
        "social.publish" in actions
        and "social.account_connect" in actions
        and "social.post_schedule" in actions
    )
    ev = wait_for(lambda: next((e for e in alice.get(f"/api/workspaces/{ws}/events", params={"type": "social.*"}).json()
                                if e["data"].get("post_id") == post["id"]), None), 60)  # fmt: skip
    assert ev["type"] == "social.post.published" and ev["data"]["url"] == t["url"]

    # engagement on demand (a job on the worker), then analytics
    r = alice.post(f"/api/social/posts/{post['id']}/metrics")
    assert r.status_code == 202, r.text
    job = wait_for(lambda: (j := alice.get(f"/api/jobs/{r.json()['id']}").json())["status"] in
                   ("succeeded", "failed") and j, 120)  # fmt: skip
    assert job["status"] == "succeeded", job
    m = alice.get(f"/api/social/posts/{post['id']}").json()["targets"][0]["metrics"]
    assert m == {"likes": 7, "reposts": 3, "replies": 2}
    stats = carol.get(f"/api/workspaces/{ws}/social/analytics").json()
    assert stats["accounts"][0]["likes"] == 7 and stats["top"][0]["url"] == t["url"]
    assert bob.get(f"/api/workspaces/{ws}/social/analytics").status_code == 404

    # --- a server error is retried with backoff; the Idempotency-Key makes the retry safe
    fake.state.fail_next = 1
    p2 = alice.post(f"/api/workspaces/{ws}/social/posts",
                    json={"body": "Second post", "targets": [{"account_id": acc["id"]}]}).json()  # fmt: skip
    alice.post(f"/api/social/posts/{p2['id']}/schedule", json={})
    done = post_in(alice, p2["id"], "published", "failed", timeout=240)
    assert done["status"] == "published" and done["targets"][0]["attempts"] == 2, done
    keys = [s["idempotency_key"] for s in fake.state.status_requests if s["body"]["status"] == "Second post"]
    assert len(keys) == 2 and len(set(keys)) == 1

    # --- dry run: everything but the platform call
    before = len(fake.state.status_requests)
    p3 = alice.post(f"/api/workspaces/{ws}/social/posts",
                    json={"body": "Rehearsal", "dry_run": True, "targets": [{"account_id": acc["id"]}]}).json()  # fmt: skip
    alice.post(f"/api/social/posts/{p3['id']}/schedule", json={})
    done = post_in(alice, p3["id"], "published", "failed")
    assert done["status"] == "published" and done["dry_run"] and done["targets"][0]["url"] is None
    assert done["targets"][0]["result"]["dry_run"] is True
    assert done["targets"][0]["result"]["request"]["text"] == "Rehearsal"
    assert len(fake.state.status_requests) == before
    assert alice.post(f"/api/social/posts/{p3['id']}/metrics").status_code == 409

    # --- scheduling and rescheduling: a durable timer, moved by the calendar
    later = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    p4 = alice.post(f"/api/workspaces/{ws}/social/posts",
                    json={"body": "Tomorrow", "targets": [{"account_id": acc["id"]}]}).json()  # fmt: skip
    assert (
        alice.post(f"/api/social/posts/{p4['id']}/schedule", json={"scheduled_at": later}).json()["status"]
        == "scheduled"
    )
    cal = alice.get(f"/api/workspaces/{ws}/social/posts", params={
        "start": datetime.now(UTC).isoformat(), "end": (datetime.now(UTC) + timedelta(days=2)).isoformat()}).json()  # fmt: skip
    assert [p["id"] for p in cal] == [p4["id"]]
    time.sleep(5)
    assert alice.get(f"/api/social/posts/{p4['id']}").json()["status"] == "scheduled"
    assert (
        carol.post(f"/api/social/posts/{p4['id']}/reschedule", json={"scheduled_at": later}).status_code
        == 403
    )
    r = alice.post(
        f"/api/social/posts/{p4['id']}/reschedule", json={"scheduled_at": datetime.now(UTC).isoformat()}
    )
    assert r.status_code == 200, r.text
    assert post_in(alice, p4["id"], "published", "failed", timeout=90)["status"] == "published"

    # --- approvals: a member's post waits for an owner; the owner is notified, then the author
    assert alice.patch(f"/api/workspaces/{ws}/social/settings", json={"require_approval": True}).json()[
        "require_approval"
    ]
    p5 = dave.post(f"/api/workspaces/{ws}/social/posts",
                   json={"body": "Member post", "targets": [{"account_id": acc["id"]}]}).json()  # fmt: skip
    r = dave.post(f"/api/social/posts/{p5['id']}/schedule", json={})
    assert r.status_code == 200 and r.json()["status"] == "pending_approval", r.text
    assert dave.post(f"/api/social/posts/{p5['id']}/approve", json={}).status_code == 403
    assert bob.post(f"/api/social/posts/{p5['id']}/approve", json={}).status_code == 404
    note = wait_for(
        lambda: next((n for n in notifications(alice) if n["type"] == "social_approval"), None), 30
    )
    assert p5["id"] in note["link"] and note["workspace_id"] == ws
    time.sleep(3)
    assert (
        alice.get(f"/api/social/posts/{p5['id']}").json()["status"] == "pending_approval"
    )  # nothing published
    r = alice.post(f"/api/social/posts/{p5['id']}/approve", json={"comment": "Looks good"})
    assert r.status_code == 200 and r.json()["status"] == "scheduled", r.text
    assert post_in(alice, p5["id"], "published", "failed")["status"] == "published"
    review = wait_for(
        lambda: next((n for n in notifications(dave) if n["type"] == "social_review"), None), 30
    )
    assert "approved" in review["title"]
    # a rejected post returns to drafts
    p6 = dave.post(f"/api/workspaces/{ws}/social/posts",
                   json={"body": "Too bold", "targets": [{"account_id": acc["id"]}]}).json()  # fmt: skip
    dave.post(f"/api/social/posts/{p6['id']}/schedule", json={})
    r = alice.post(f"/api/social/posts/{p6['id']}/reject", json={"comment": "Not this week"})
    assert r.json()["status"] == "draft" and r.json()["review_comment"] == "Not this week"
    alice.patch(f"/api/workspaces/{ws}/social/settings", json={"require_approval": False})

    # --- kill switch: nothing leaves while paused; resuming publishes overdue posts when asked
    assert dave.post(f"/api/workspaces/{ws}/social/pause").status_code == 403
    assert bob.post(f"/api/workspaces/{ws}/social/pause").status_code == 404
    assert alice.post(f"/api/workspaces/{ws}/social/pause").json()["paused"] is True
    before = len(fake.state.status_requests)
    p7 = alice.post(f"/api/workspaces/{ws}/social/posts",
                    json={"body": "While paused", "targets": [{"account_id": acc["id"]}]}).json()  # fmt: skip
    assert alice.post(f"/api/social/posts/{p7['id']}/schedule", json={}).json()["status"] == "scheduled"
    time.sleep(8)
    assert alice.get(f"/api/social/posts/{p7['id']}").json()["status"] in ("scheduled", "publishing")
    assert len(fake.state.status_requests) == before
    r = alice.post(f"/api/workspaces/{ws}/social/resume", json={"publish_overdue": True})
    assert r.status_code == 200 and r.json()["paused"] is False
    assert post_in(alice, p7["id"], "published", "failed", timeout=120)["status"] == "published"

    # --- account policy: a daily limit holds further posts back (rate limited, not failed)
    r = alice.patch(f"/api/social/accounts/{acc['id']}", json={"max_per_day": 5, "visibility": "unlisted"})
    assert r.status_code == 200 and r.json()["policy"]["max_per_day"] == 5, r.text
    p8 = alice.post(f"/api/workspaces/{ws}/social/posts",
                    json={"body": "Over the limit", "targets": [{"account_id": acc["id"]}]}).json()  # fmt: skip
    alice.post(f"/api/social/posts/{p8['id']}/schedule", json={})
    time.sleep(8)
    held = alice.get(f"/api/social/posts/{p8['id']}").json()
    assert held["status"] == "publishing" and held["targets"][0]["status"] == "pending", held
    assert not any(s["body"]["status"].startswith("Over the limit") for s in fake.state.status_requests)
    # deleting or unscheduling a post that is publishing is refused
    assert alice.delete(f"/api/social/posts/{p8['id']}").status_code in (404, 409)

    # --- removing the account revokes its token at the server
    r = alice.delete(f"/api/social/accounts/{acc['id']}")
    assert r.status_code == 204
    wait_for(lambda: fake.state.revoked, 30)
    assert alice.get(f"/api/workspaces/{ws}/social/accounts").json() == []
    # the post held by the limit had no other account: it returns to drafts and its scheduler stops
    held = post_in(alice, p8["id"], "draft", timeout=60)
    assert held["targets"] == [] and "removed" in held["error"]
    assert not any(s["body"]["status"].startswith("Over the limit") for s in fake.state.status_requests)


def test_unknown_post_and_account_ids_are_404(owner_db, admin):  # noqa: F811
    _, eve = signup_and_activate(owner_db, admin, "eve")
    nobody = str(uuid.uuid4())
    assert eve.get(f"/api/social/posts/{nobody}").status_code == 404
    assert eve.patch(f"/api/social/accounts/{nobody}", json={}).status_code == 404
    assert eve.get(f"/api/workspaces/{nobody}/social/posts").status_code == 404
    # The OAuth callback with a forged state does nothing and reveals nothing.
    r = eve.get("/api/social/oauth/callback?code=x&state=forged", follow_redirects=False)
    assert r.status_code == 303 and "connect_error=expired" in r.headers["location"]
    # Public media links need a valid token.
    assert eve.get("/api/social/media/not-a-token/x.jpg").status_code == 404
