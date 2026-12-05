# SPDX-License-Identifier: AGPL-3.0-or-later
"""Second hardening pass (media, creative, social, coding, operations): live probes against a running stack.

Only throwaway e2e accounts and their workspaces; no real social platform (a fake Mastodon server runs in the
test container); no GPU work. Installation-wide settings are only read, or changed and restored.

Run with:  infrastructure/tests/e2e.sh tests/e2e/test_harden_mediaops_r2.py
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import io
import json
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text

from tests.e2e.fake_mastodon import FakeMastodon
from tests.e2e.test_harden_mediaops import WS_BASE, admin_client, wait_for, wait_job
from tests.e2e.test_m1_flow import (  # noqa: F401  (fixtures)
    client,
    make_admin,
    owner_db,
    reset_rate_limits,
    signup_and_activate,
)
from virelo.config import get_settings


@pytest.fixture(scope="module")
def env(owner_db):  # noqa: F811
    admin = admin_client(owner_db)
    _, alice = signup_and_activate(owner_db, admin, "alice")
    ws = alice.get("/api/auth/me").json()["workspaces"][0]["id"]
    return {"admin": admin, "alice": alice, "ws": ws}


# ---------------------------------------------------------------------------- social


@pytest.fixture(scope="module")
def social(env):
    admin, alice, ws = env["admin"], env["alice"], env["ws"]
    before = admin.get("/api/admin/social/platforms").json()["private_hosts"]
    with FakeMastodon() as fake:
        try:
            r = admin.put("/api/admin/social/network", json={"private_hosts": sorted({*before, fake.host})})
            assert r.status_code == 200, r.text
            token = "e2e-harden-r2-" + uuid.uuid4().hex
            fake.state.tokens.add(token)
            r = alice.post(
                f"/api/workspaces/{ws}/social/accounts/connect",
                json={"platform": "mastodon", "instance_url": fake.base, "access_token": token},
            )
            assert r.status_code in (200, 201), r.text
            acc = alice.get(f"/api/workspaces/{ws}/social/accounts").json()[0]
            yield {"fake": fake, "account": acc}
        finally:
            admin.put("/api/admin/social/network", json={"private_hosts": before})


def test_posts_due_at_once_respect_the_accounts_gap(env, social):
    """Three posts to one account, all due now, with a 60-minute minimum gap: exactly one is sent now."""
    alice, ws, acc, fake = env["alice"], env["ws"], social["account"], social["fake"]
    r = alice.patch(f"/api/social/accounts/{acc['id']}", json={"min_gap_minutes": 60})
    assert r.status_code == 200, r.text
    sent_before = len(fake.state.statuses)
    ids = []
    for i in range(3):
        r = alice.post(f"/api/workspaces/{ws}/social/posts",
                       json={"body": f"E2E r2 gap {i} {uuid.uuid4().hex[:6]}", "targets": [{"account_id": acc["id"]}],
                             "dry_run": False})  # fmt: skip
        assert r.status_code == 201, r.text
        ids.append(r.json()["id"])
    with concurrent.futures.ThreadPoolExecutor(3) as pool:
        codes = list(
            pool.map(lambda pid: alice.post(f"/api/social/posts/{pid}/schedule", json={}).status_code, ids)
        )
    assert codes == [200, 200, 200], codes
    wait_for(lambda: len(fake.state.statuses) > sent_before, timeout=120)
    time.sleep(20)  # time for any other post to (wrongly) go out
    assert len(fake.state.statuses) - sent_before == 1, list(fake.state.statuses.values())
    posts = [alice.get(f"/api/social/posts/{pid}").json() for pid in ids]
    assert sorted(p["status"] for p in posts) == ["published", "publishing", "publishing"], posts
    # A post held by the rate limit, with nothing sent yet, can still be taken back (it used to be stuck,
    # neither unschedulable nor deletable, until the limit allowed it to go out).
    for p in posts:
        r = alice.post(f"/api/social/posts/{p['id']}/unschedule")
        if p["status"] == "published":
            assert r.status_code == 409, r.text
        else:
            assert r.status_code == 200 and r.json()["status"] == "draft", r.text
            assert alice.delete(f"/api/social/posts/{p['id']}").status_code == 204
    time.sleep(10)  # their schedulers wake, find drafts (then nothing) and stop without sending
    assert len(fake.state.statuses) - sent_before == 1


def test_tiktok_text_is_counted_in_utf16_units(env, owner_db):  # noqa: F811
    """A TikTok account row in this test workspace (no TikTok app is configured, nothing is ever sent)."""
    alice, ws = env["alice"], env["ws"]
    aid = str(uuid.uuid4())
    with owner_db.begin() as c:
        c.execute(
            text("""insert into social_accounts (id, workspace_id, platform, external_id, handle, status)
                    values (:id, :ws, 'tiktok', :ext, '@e2e-r2', 'active')"""),
            {"id": aid, "ws": ws, "ext": f"e2e-{aid}"},
        )
    try:

        def problems(body: str) -> list[str]:
            r = alice.post(f"/api/workspaces/{ws}/social/preview",
                           json={"body": body, "targets": [{"account_id": aid}]})  # fmt: skip
            assert r.status_code == 200, r.text
            [row] = r.json()
            return [p for p in row["problems"] if p.startswith("Text")]

        assert problems("😀" * 1100) == []  # 2,200 UTF-16 units: exactly the limit
        assert problems("😀" * 1100 + "a")[0].startswith("Text is 2201")
        assert problems("a" * 2199 + "é")[0].startswith("Text is 2201")  # a combining accent counts
    finally:
        with owner_db.begin() as c:
            c.execute(text("delete from social_accounts where id = :id"), {"id": aid})


def test_mastodon_server_on_the_internet_needs_https(env):
    r = env["alice"].post(f"/api/workspaces/{env['ws']}/social/accounts/connect",
                          json={"platform": "mastodon", "instance_url": "http://93.184.215.14"})  # fmt: skip
    assert r.status_code == 422 and "https" in r.json()["detail"], r.text


# ---------------------------------------------------------------------------- media preparation


def test_video_is_prepared_for_tiktok_on_disk(env):
    alice, ws = env["alice"], env["ws"]
    with tempfile.TemporaryDirectory() as d:
        src = Path(d) / "clip.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=160x90:rate=10:duration=1",
                        "-pix_fmt", "yuv420p", str(src)], check=True)  # fmt: skip
        r = alice.post(
            f"/api/workspaces/{ws}/assets", files={"file": ("clip.mp4", src.read_bytes(), "video/mp4")}
        )
    assert r.status_code == 201, r.text
    asset = r.json()
    r = alice.post(f"/api/workspaces/{ws}/social/media/prepare",
                   json={"asset_id": asset["id"], "platform": "tiktok", "aspect": "9:16"})  # fmt: skip
    assert r.status_code == 202, r.text
    job = wait_job(alice, r.json()["id"], timeout=300)
    assert job["status"] == "succeeded", job
    out = alice.get(f"/api/assets/{job['output']['asset_id']}").json()
    assert out["mime"] == "video/mp4" and out["name"] == "clip-tiktok-9x16.mp4" and out["size_bytes"] > 0


# ---------------------------------------------------------------------------- brand kit fonts


def _ttf(family: str) -> bytes:
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen

    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder([".notdef", "A"])
    fb.setupCharacterMap({65: "A"})
    pen = TTGlyphPen(None)
    pen.moveTo((0, 0)), pen.lineTo((500, 0)), pen.lineTo((250, 700)), pen.closePath()
    glyph = pen.glyph()
    fb.setupGlyf({".notdef": glyph, "A": glyph})
    fb.setupHorizontalMetrics({".notdef": (500, 0), "A": (500, 0)})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": family, "styleName": "Regular"})
    fb.setupOS2()
    fb.setupPost()
    buf = io.BytesIO()
    fb.save(buf)
    return buf.getvalue()


def _kit_with_font(alice, ws: str) -> tuple[str, str]:
    r = alice.post(f"/api/workspaces/{ws}/brand-kits", json={"name": f"E2E r2 {uuid.uuid4().hex[:6]}"})
    assert r.status_code == 201, r.text
    kit = r.json()["id"]
    r = alice.post(f"/api/brand-kits/{kit}/fonts", files={"file": ("e2e.ttf", _ttf("E2E Sans"), "font/ttf")},
                   data={"role": "body"})  # fmt: skip
    assert r.status_code == 201, r.text
    return kit, r.json()["asset"]["id"]


def test_brand_kit_font_files_go_with_the_kit(env):
    alice, ws = env["alice"], env["ws"]
    kit, font = _kit_with_font(alice, ws)
    assert alice.get(f"/api/assets/{font}").status_code == 200
    assert alice.delete(f"/api/brand-kits/{kit}").status_code == 204
    assert alice.get(f"/api/assets/{font}").status_code == 404
    # Removing the font from a kit deletes its file too.
    kit, font = _kit_with_font(alice, ws)
    r = alice.delete(f"/api/brand-kits/{kit}/fonts/{font}")
    assert r.status_code == 200 and r.json()["fonts"] == [], r.text
    assert alice.get(f"/api/assets/{font}").status_code == 404
    # Deleting the font file removes it from the kit.
    font2 = alice.post(f"/api/brand-kits/{kit}/fonts", files={"file": ("f.ttf", _ttf("E2E Two"), "font/ttf")},
                       data={"role": "caption"}).json()["asset"]["id"]  # fmt: skip
    assert alice.delete(f"/api/assets/{font2}").status_code == 204
    assert alice.get(f"/api/brand-kits/{kit}").json()["fonts"] == []
    alice.delete(f"/api/brand-kits/{kit}")


# ---------------------------------------------------------------------------- coding terminals


@pytest.fixture(scope="module")
def project(env):
    alice, ws = env["alice"], env["ws"]
    r = alice.post(
        f"/api/workspaces/{ws}/code/projects",
        json={"name": "harden-r2", "source": {"type": "template", "template": "python"}},
    )
    assert r.status_code == 201, r.text
    proj = r.json()
    job = wait_job(alice, proj["job"]["id"])
    assert job["status"] == "succeeded", job
    yield proj["id"]
    alice.delete(f"/api/code/projects/{proj['id']}")


async def _terminal_opens(c, pid: str) -> str:
    import websockets

    headers = {"Cookie": f"virelo_session={c.cookies['virelo_session']}"}
    try:
        async with websockets.connect(
            f"{WS_BASE}/api/code/projects/{pid}/terminal?cols=80&rows=24",
            additional_headers=headers,
            origin=get_settings().public_url,
            open_timeout=120,
        ) as ws:
            first = await asyncio.wait_for(ws.recv(), 90)
            if isinstance(first, str) and '"type": "error"' in first:
                return first
            return "open"
    except websockets.exceptions.ConnectionClosed as e:
        return f"closed {e.rcvd.code if e.rcvd else ''}"


def test_terminals_of_dead_sessions_do_not_lock_a_person_out(env, project):
    """Sessions an API process lost (it was restarted) used to count for 9 hours."""
    import redis

    alice = env["alice"]
    uid = alice.get("/api/auth/me").json()["user"]["id"]
    r = redis.from_url(get_settings().valkey_url, decode_responses=True)
    stale = json.dumps({"project": project, "seen": time.time() - 3600})
    try:
        r.set(f"tty-open:{uid}", 4, ex=600)  # the old counter, left at the limit
        r.hset(f"tty-sessions:{uid}", mapping={f"dead{i}": stale for i in range(4)})
        r.expire(f"tty-sessions:{uid}", 600)
        assert asyncio.run(_terminal_opens(alice, project)) == "open"
    finally:
        r.delete(f"tty-open:{uid}", f"tty-sessions:{uid}")


# ---------------------------------------------------------------------------- operations


def test_alert_webhook_to_a_public_host_must_use_https(env):
    admin = env["admin"]
    before = admin.get("/api/admin/ops/alert-webhook")
    assert before.status_code == 200, before.text
    if before.json()["url_set"]:
        pytest.skip("an alert webhook is configured on this installation; not touching it")
    try:
        r = admin.put(
            "/api/admin/ops/alert-webhook", json={"enabled": False, "url": "http://93.184.215.14/hook"}
        )
        assert r.status_code == 422, r.status_code  # (never print the body: it would hold a signing secret)
        assert "https://" in r.json()["detail"]
    finally:
        if admin.get("/api/admin/ops/alert-webhook").json()["url_set"]:
            admin.delete("/api/admin/ops/alert-webhook")  # restore "not configured"
