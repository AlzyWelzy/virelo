# SPDX-License-Identifier: AGPL-3.0-or-later
"""The abandoned-post sweep on a running stack: posts left in "publishing" by a scheduler that no longer runs
are settled by the real `virelo-social-recover` schedule; a post whose scheduler still runs is left alone.

Uses the local fake Mastodon server (never a real platform). A daily limit of one holds the later posts in
"publishing"; terminating a post's scheduler in Temporal is what a lost or killed workflow leaves behind.

Run with:  infrastructure/tests/e2e.sh tests/e2e/test_social_recover.py
"""

from __future__ import annotations

import asyncio
import time
from http.cookies import SimpleCookie
from urllib.parse import urlsplit

import httpx
from sqlalchemy import text

from tests.e2e.test_m1_flow import BASE, owner_db, reset_rate_limits, signup_and_activate  # noqa: F401
from tests.e2e.test_social import admin, fake, post_in, wait_for  # noqa: F401  (fixtures)
from virelo.config import get_settings


def connect(alice, ws: str, fake_server) -> dict:
    """Connect the fake Mastodon account through the real OAuth redirect flow."""
    r = alice.post(f"/api/workspaces/{ws}/social/accounts/connect",
                   json={"platform": "mastodon", "instance_url": fake_server.base})  # fmt: skip
    assert r.status_code == 200, r.text
    bind = SimpleCookie()
    for h in r.headers.get_list("set-cookie"):
        bind.load(h)
    [(name, morsel)] = [(k, m) for k, m in bind.items() if k.startswith("virelo_social_")]
    query = urlsplit(httpx.get(r.json()["authorize_url"], follow_redirects=False).headers["location"]).query
    r = httpx.get(f"{BASE}/api/social/oauth/callback?{query}", follow_redirects=False, headers={
        "cookie": f"{name}={morsel.value}; virelo_session={alice.cookies['virelo_session']}",
        "origin": get_settings().public_url})  # fmt: skip
    assert "connected=1" in r.headers["location"], r.headers["location"]
    [acc] = alice.get(f"/api/workspaces/{ws}/social/accounts").json()
    return acc


def temporal(coro_fn):
    async def run():
        from virelo.temporal_client import get_client

        return await coro_fn(await get_client())

    return asyncio.run(run())


def test_abandoned_posts_are_settled_by_the_schedule(owner_db, fake, admin):  # noqa: F811
    assert admin.put("/api/admin/social/network", json={"private_hosts": [fake.host]}).status_code == 200
    _, alice = signup_and_activate(owner_db, admin, "recover")
    ws = alice.get("/api/auth/me").json()["workspaces"][0]["id"]
    acc = connect(alice, ws, fake)
    assert alice.patch(f"/api/social/accounts/{acc['id']}", json={"max_per_day": 1}).status_code == 200

    def new_post(body: str) -> str:
        p = alice.post(f"/api/workspaces/{ws}/social/posts",
                       json={"body": body, "targets": [{"account_id": acc["id"]}]}).json()  # fmt: skip
        assert alice.post(f"/api/social/posts/{p['id']}/schedule", json={}).status_code == 200
        return p["id"]

    first = new_post("Recover check: the one post today")
    assert post_in(alice, first, "published", "failed", timeout=120)["status"] == "published"
    # The limit holds the next three in "publishing", each with its scheduler waiting.
    lost_pending, lost_claimed, waiting = (new_post(f"Recover check: held {i}") for i in range(3))
    for pid in (lost_pending, lost_claimed, waiting):
        held = post_in(alice, pid, "publishing", timeout=60)
        wait_for(
            lambda pid=pid: alice.get(f"/api/social/posts/{pid}").json()["targets"][0]["status"] == "pending",
            60,
        )
        assert held["targets"][0]["status"] in ("pending", "publishing"), held

    # Two schedulers are lost (terminated, as a killed or forgotten workflow would be); one keeps waiting.
    async def terminate(client):
        for pid in (lost_pending, lost_claimed):
            await client.get_workflow_handle(f"social-post-{pid}").terminate(reason="e2e: abandoned post")

    temporal(terminate)
    with owner_db.begin() as c:
        # One of the lost posts was in the middle of sending when it was lost: its target holds a claim.
        c.execute(text("update social_post_targets set status = 'publishing', attempts = 1 "
                       "where post_id = :p"), {"p": lost_claimed})  # fmt: skip
        # The sweep only looks at posts stuck for over an hour.
        c.execute(text("update social_posts set updated_at = now() - interval '2 hours' where id = any(:ids)"),
                  {"ids": [lost_pending, lost_claimed, waiting]})  # fmt: skip

    # Run the real schedule now instead of waiting up to 15 minutes for it.
    async def trigger(client):
        h = client.get_schedule_handle("virelo-social-recover")
        before = len((await h.describe()).info.recent_actions)
        await h.trigger()
        return before

    before = temporal(trigger)

    async def runs(client):
        return len((await client.get_schedule_handle("virelo-social-recover").describe()).info.recent_actions)

    wait_for(lambda: temporal(runs) > before or before >= 10, 60)

    p = post_in(alice, lost_pending, "failed", timeout=120)
    t = p["targets"][0]
    assert t["status"] == "failed" and "nothing was sent" in t["error"], t
    p = post_in(alice, lost_claimed, "failed", timeout=120)
    t = p["targets"][0]
    assert t["status"] == "failed" and "may or may not have been published" in t["error"], t
    # The waiting post's scheduler still runs: left alone.
    time.sleep(5)
    p = alice.get(f"/api/social/posts/{waiting}").json()
    assert p["status"] == "publishing" and p["targets"][0]["status"] == "pending", p

    async def status(client):
        return (await client.get_workflow_handle(f"social-post-{waiting}").describe()).status.name

    assert temporal(status) == "RUNNING"
    # The owner hears about the failed posts.
    failed = {
        n["data"]["post_id"]
        for n in alice.get("/api/notifications").json()["items"]
        if n["type"] == "social_failed"
    }
    assert {lost_pending, lost_claimed} <= failed, failed

    # Clean up: removing the account stops the waiting scheduler and returns its post to drafts.
    assert alice.delete(f"/api/social/accounts/{acc['id']}").status_code == 204
    assert post_in(alice, waiting, "draft", timeout=60)["targets"] == []
