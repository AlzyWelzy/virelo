# SPDX-License-Identifier: AGPL-3.0-or-later
"""Edge cases from the pre-launch hardening pass over jobs, media, creative, coding, social, Hub and operations.

Run with:  infrastructure/tests/e2e.sh tests/e2e/test_harden_mediaops.py

Throwaway @example.com accounts only. Installation-wide settings (the social private-host allow list) are
restored in `finally`. GPU work: at most one tiny image job, cancelled at once. Never contacts a real
social platform (a fake Mastodon server runs in the test container) and never a real web site (link
previews use the reserved `.invalid` domain, which never resolves).
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import io
import time
import uuid
import zipfile

import pyotp
import pytest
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

WS_BASE = BASE.replace("http://", "ws://")


def admin_client(db):
    email, secret = make_admin(db)
    admin = client()
    admin.post("/api/auth/login", json={"email": email, "password": PW})
    assert admin.post("/api/auth/login/mfa", json={"code": pyotp.TOTP(secret).now()}).status_code == 200
    return admin


def wait_job(c, job_id: str, timeout: float = 600) -> dict:
    deadline = time.time() + timeout
    j: dict = {}
    while time.time() < deadline:
        j = c.get(f"/api/jobs/{job_id}").json()
        if j["status"] in ("succeeded", "failed", "cancelled"):
            return j
        time.sleep(2)
    raise AssertionError(f"job {job_id} did not finish: {j}")


def wait_for(fn, timeout: float = 120, every: float = 1.0):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = fn()
        if last:
            return last
        time.sleep(every)
    raise AssertionError(f"timed out; last value: {last!r}")


@pytest.fixture(scope="module")
def env(owner_db):  # noqa: F811
    admin = admin_client(owner_db)
    _, alice = signup_and_activate(owner_db, admin, "alice")
    d_email, dave = signup_and_activate(owner_db, admin, "dave")
    ws = alice.get("/api/auth/me").json()["workspaces"][0]["id"]
    r = alice.post(f"/api/workspaces/{ws}/members", json={"email": d_email, "role": "member"})
    assert r.status_code == 201, r.text
    return {"admin": admin, "alice": alice, "dave": dave, "ws": ws}


# ---------------------------------------------------------------------------- jobs


def test_jobs_api_input_edges(env):
    alice, ws = env["alice"], env["ws"]
    # Bad list parameters are a 422, not a 500.
    for params in ({"limit": -1}, {"limit": 0}, {"status": "bogus"}):
        r = alice.get(f"/api/workspaces/{ws}/jobs", params=params)
        assert r.status_code == 422, (params, r.status_code, r.text[:200])
    assert alice.get(f"/api/workspaces/{ws}/jobs", params={"limit": 10**6}).status_code == 200
    # Setting up a code project is started by its own endpoint only (it could reset another project).
    r = alice.post(
        f"/api/workspaces/{ws}/jobs", json={"kind": "coding.init", "input": {"project_id": str(uuid.uuid4())}}
    )
    assert r.status_code == 403, r.text
    r = alice.post(
        f"/api/workspaces/{ws}/jobs",
        json={
            "kind": "coding.push",
            "input": {"project_id": str(uuid.uuid4()), "branch": "x", "repo": "a/b"},
        },
    )
    assert r.status_code == 403, r.text
    # Blank speech text is refused up front (it used to be admitted, counted and then fail in the service).
    for t in ("   ", "\n\t"):
        r = alice.post(f"/api/workspaces/{ws}/jobs", json={"kind": "speech.tts", "input": {"text": t}})
        assert r.status_code == 422, r.text


def test_image_sizes_round_to_16_pixels(env):
    """The image models work in 16-pixel blocks: 264x270 used to be accepted and then fail on the GPU worker."""
    alice, ws = env["alice"], env["ws"]
    r = alice.post(
        f"/api/workspaces/{ws}/jobs",
        json={
            "kind": "image.generate",
            "input": {"prompt": "a small grey square", "width": 264, "height": 270},
        },
    )
    if r.status_code == 409:
        pytest.skip("GPU job kinds are off on this installation")
    assert r.status_code == 201, r.text
    job = r.json()
    with contextlib.suppress(Exception):
        alice.post(f"/api/jobs/{job['id']}/cancel")  # no GPU work needed for this check
    assert (job["input"]["width"], job["input"]["height"]) == (256, 256)


# ---------------------------------------------------------------------------- creative


def test_template_fill_that_empties_a_text_is_a_422(env):
    alice, ws = env["alice"], env["ws"]
    for texts in ({"title": ""}, {"title": "   "}):
        r = alice.post(
            f"/api/workspaces/{ws}/video-projects",
            json={"name": "E2E slideshow", "template_id": "builtin:slideshow", "texts": texts},
        )
        assert r.status_code == 422, (texts, r.status_code, r.text[:300])
    r = alice.post(
        f"/api/workspaces/{ws}/video-projects",
        json={"name": "E2E slideshow", "template_id": "builtin:slideshow", "texts": {"title": "Spring"}},
    )
    assert r.status_code == 201, r.text


# ---------------------------------------------------------------------------- coding


@pytest.fixture(scope="module")
def project(env):
    alice, ws = env["alice"], env["ws"]
    r = alice.post(
        f"/api/workspaces/{ws}/code/projects",
        json={"name": "harden", "source": {"type": "template", "template": "python"}},
    )
    assert r.status_code == 201, r.text
    proj = r.json()
    job = wait_job(alice, proj["job"]["id"])
    assert job["status"] == "succeeded", job
    yield proj["id"]
    alice.delete(f"/api/code/projects/{proj['id']}")


def _run(c, pid: str, command: str) -> dict:
    r = c.post(f"/api/code/projects/{pid}/run", json={"command": command, "timeout_s": 60})
    assert r.status_code == 200, r.text
    return r.json()


def test_coding_git_option_injection_is_refused(env, project):
    alice = env["alice"]
    r = alice.post(
        f"/api/code/projects/{project}/git/branch", json={"name": "x1", "start": "--discard-changes"}
    )
    assert r.status_code == 400, r.text


def test_coding_git_dir_can_not_be_written_through_a_link(env, project):
    alice = env["alice"]
    _run(alice, project, "ln -sfn .git h && ln -sfn .git/config cfg")
    before = _run(alice, project, "cat .git/config")["stdout"]
    for path in ("h/config", "h/hooks/post-checkout", "cfg"):
        r = alice.put(f"/api/code/projects/{project}/file", json={"path": path, "content": "[core]\n"})
        assert r.status_code == 400, (path, r.status_code, r.text)
    assert _run(alice, project, "cat .git/config")["stdout"] == before
    _run(alice, project, "rm -f h cfg")


def test_coding_large_files_and_odd_names(env, project):
    alice = env["alice"]
    _run(alice, project, "python3 -c \"open('big.txt','w').write('x'*1500000)\"")
    r = alice.get(f"/api/code/projects/{project}/file", params={"path": "big.txt"})
    assert r.status_code == 200, (r.status_code, r.text[:300])
    body = r.json()
    assert body["truncated"] and body["content"].startswith("xxxx")
    _run(alice, project, "python3 -c \"open('ctrl.txt','w').write(chr(1)*300000)\"")
    r = alice.get(f"/api/code/projects/{project}/file", params={"path": "ctrl.txt"})
    assert r.status_code == 200, (r.status_code, r.text[:300])
    # A file name that is not UTF-8 (from an unzip, a clone) must not break the whole file tree.
    _run(alice, project, "touch \"$(printf 'caf\\351.txt')\"")
    r = alice.get(f"/api/code/projects/{project}/tree")
    assert r.status_code == 200, (r.status_code, r.text[:300])
    assert any(e["path"].startswith("caf") for e in r.json()["entries"])
    _run(alice, project, "rm -f big.txt ctrl.txt caf*.txt")


async def _open_terminal(c, pid: str, hold: asyncio.Event) -> str:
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
            await hold.wait()
            return "open"
    except websockets.exceptions.ConnectionClosed as e:
        return f"closed {e.rcvd.code if e.rcvd else ''}"


def test_terminals_per_user_are_capped(env, project):
    async def main() -> list[str]:
        hold = asyncio.Event()
        tasks = []
        for _ in range(5):  # one after the other, so the fifth is the one refused
            tasks.append(asyncio.create_task(_open_terminal(env["alice"], project, hold)))
            await asyncio.sleep(3)
        await asyncio.wait(tasks, timeout=30)
        hold.set()
        return list(await asyncio.gather(*tasks))

    out = asyncio.run(main())
    assert sum(o == "open" for o in out) == 4, out
    assert any("terminals open" in o for o in out), out


# ---------------------------------------------------------------------------- operations


def test_ops_edges(env, owner_db):  # noqa: F811
    admin = env["admin"]
    for path in ("/api/admin/outbox", "/api/admin/runs", "/api/admin/audit"):
        r = admin.get(path, params={"limit": -1})
        assert r.status_code in (200, 422), (path, r.status_code, r.text[:200])
    r = admin.get("/api/admin/jobs", params={"offset": 2**63})
    assert r.status_code == 422, r.text[:200]
    inc_id = str(uuid.uuid4())
    with owner_db.begin() as c:
        c.execute(
            text("""insert into ops_incidents (id, key, component, category, title, severity, summary)
                    values (:id, :k, :k, 'endpoint', 'E2E hardening incident', 'warning', 'synthetic')"""),
            {"id": inc_id, "k": f"e2e-harden-{inc_id[:8]}"},
        )
    try:
        assert (
            admin.post(f"/api/admin/ops/incidents/{inc_id}/resolve", json={"note": "e2e"}).status_code == 200
        )
        r = admin.post(f"/api/admin/ops/incidents/{inc_id}/acknowledge")
        assert r.status_code == 409, r.text
    finally:
        with owner_db.begin() as c:
            c.execute(text("delete from ops_incidents where id = :i"), {"i": inc_id})


# ---------------------------------------------------------------------------- Hub


def test_hub_apply_twice_at_once_starts_one_import(env):
    alice = env["alice"]
    ws_a = alice.post("/api/workspaces", json={"name": "Hub harden source"}).json()["id"]
    ws_b = alice.post("/api/workspaces", json={"name": "Hub harden target"}).json()["id"]
    r = alice.post(
        f"/api/workspaces/{ws_a}/hub/library",
        json={
            "kind": "prompt_library",
            "name": "Harden",
            "data": {"prompts": [{"title": "T", "text": "Say hi."}]},
        },
    )
    assert r.status_code == 201, r.text
    r = alice.post(
        f"/api/workspaces/{ws_a}/hub/exports",
        json={"name": "e2e-harden", "version": "1.0.0", "licence": "Apache-2.0", "author": "E2E",
              "items": {"library_items": [r.json()["id"]]}},
    )  # fmt: skip
    assert r.status_code == 202, r.text
    job = wait_job(alice, r.json()["job_id"])
    assert job["status"] == "succeeded", job
    data = alice.get(f"/api/assets/{job['output']['asset_id']}/content", params={"download": "true"}).content
    assert zipfile.ZipFile(io.BytesIO(data)).namelist()
    r = alice.post(f"/api/workspaces/{ws_b}/hub/imports", files={"file": ("p.vpkg", data, "application/zip")})
    assert r.status_code == 201, r.text
    imp = r.json()["id"]
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        codes = list(
            pool.map(lambda _: alice.post(f"/api/hub/imports/{imp}/apply", json={}).status_code, range(4))
        )
    assert sorted(codes) == [202, 409, 409, 409], codes
    done = wait_for(
        lambda: (i := alice.get(f"/api/hub/imports/{imp}").json())["status"] != "applying" and i, 300
    )
    assert done["status"] == "applied", done
    jobs = alice.get(f"/api/workspaces/{ws_b}/jobs", params={"kind": "hub.import"}).json()
    assert len(jobs) == 1, jobs


# ---------------------------------------------------------------------------- social


@pytest.fixture(scope="module")
def social(env, owner_db):  # noqa: F811
    admin, alice, ws = env["admin"], env["alice"], env["ws"]
    before = admin.get("/api/admin/social/platforms").json()["private_hosts"]
    with FakeMastodon() as fake:
        try:
            r = admin.put("/api/admin/social/network", json={"private_hosts": sorted({*before, fake.host})})
            assert r.status_code == 200, r.text
            token = "e2e-harden-" + uuid.uuid4().hex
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


def _soon(days: int) -> str:
    from datetime import UTC, datetime, timedelta

    return (datetime.now(UTC) + timedelta(days=days)).replace(microsecond=0).isoformat()


def _api_key(c, ws: str) -> str:
    r = c.post("/api/auth/api-keys", json={"name": "e2e harden"})
    assert r.status_code in (200, 201), r.text
    return r.json()["key"]


def test_social_link_preview_of_a_missing_host_is_a_422(env):
    r = env["alice"].post(
        f"/api/workspaces/{env['ws']}/social/link-preview", json={"url": "https://nonexistent-e2e.invalid/x"}
    )
    assert r.status_code == 422, (r.status_code, r.text[:200])


def test_social_api_key_can_not_skip_approval(env, social):
    alice, ws, acc = env["alice"], env["ws"], social["account"]
    key = _api_key(alice, ws)
    bot = client()
    bot.headers["Authorization"] = f"Bearer {key}"
    # A person's draft, scheduled by the API key for later: it waits for a person's approval.
    r = alice.post(f"/api/workspaces/{ws}/social/posts",
                   json={"body": "E2E harden draft", "targets": [{"account_id": acc["id"]}], "dry_run": True})  # fmt: skip
    assert r.status_code == 201, r.text
    post = r.json()
    later = _soon(30)
    r = bot.post(f"/api/social/posts/{post['id']}/schedule", json={"scheduled_at": later})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "pending_approval", r.json()["status"]
    # The key can't loosen the guardrails either.
    assert bot.patch(f"/api/social/accounts/{acc['id']}", json={"autonomous": True}).status_code == 403
    r = alice.patch(f"/api/workspaces/{ws}/social/settings", json={"require_approval": True})
    assert r.status_code == 200, r.text
    try:
        assert (
            bot.patch(f"/api/workspaces/{ws}/social/settings", json={"require_approval": False}).status_code
            == 403
        )
        assert bot.post(f"/api/workspaces/{ws}/social/resume", json={}).status_code == 403
    finally:
        alice.patch(f"/api/workspaces/{ws}/social/settings", json={"require_approval": False})
    alice.delete(f"/api/social/posts/{post['id']}")


def test_social_edit_and_approval_edges(env, social):
    alice, dave, ws, acc = env["alice"], env["dave"], env["ws"], social["account"]
    assert (
        alice.patch(f"/api/workspaces/{ws}/social/settings", json={"require_approval": True}).status_code
        == 200
    )
    try:
        r = alice.post(f"/api/workspaces/{ws}/social/posts",
                       json={"body": "E2E harden approved", "targets": [{"account_id": acc["id"]}], "dry_run": True})  # fmt: skip
        post = r.json()
        r = alice.post(f"/api/social/posts/{post['id']}/schedule", json={"scheduled_at": _soon(31)})
        assert r.status_code == 200 and r.json()["status"] == "scheduled", r.text
        # A member's edit of an approved post (even turning the dry run off) goes back for approval; no 500.
        r = dave.patch(f"/api/social/posts/{post['id']}", json={"dry_run": False})
        assert r.status_code == 200, (r.status_code, r.text[:300])
        assert r.json()["status"] == "pending_approval"
        version = r.json()["version"]
        # An empty edit changes nothing.
        r = dave.patch(f"/api/social/posts/{post['id']}", json={})
        assert r.status_code == 200 and r.json()["version"] == version, r.text
        # The approver saw an older version: refused.
        r = alice.post(f"/api/social/posts/{post['id']}/approve", json={"version": version - 1})
        assert r.status_code == 409, r.text
        r = alice.post(f"/api/social/posts/{post['id']}/reject", json={"version": version})
        assert r.status_code == 200 and r.json()["status"] == "draft", r.text
        # Times at the edge of the calendar and in the past.
        r = alice.patch(f"/api/social/posts/{post['id']}", json={"scheduled_at": "9999-12-31T23:00:00-05:00"})
        assert r.status_code == 422, (r.status_code, r.text[:200])
        r = alice.post(f"/api/social/posts/{post['id']}/schedule", json={"scheduled_at": _soon(31)})
        assert r.status_code == 200 and r.json()["status"] == "scheduled", r.text
        r = alice.patch(f"/api/social/posts/{post['id']}", json={"scheduled_at": "2020-01-01T00:00:00Z"})
        assert r.status_code == 422, r.text
        # Too long for Mastodon (500 characters): refused while scheduled, not only when it is published.
        r = alice.patch(f"/api/social/posts/{post['id']}", json={"body": "x" * 600})
        assert r.status_code == 422, r.text
        assert alice.get(f"/api/social/posts/{post['id']}").json()["body"] == "E2E harden approved"
        alice.delete(f"/api/social/posts/{post['id']}")
    finally:
        alice.patch(f"/api/workspaces/{ws}/social/settings", json={"require_approval": False})
