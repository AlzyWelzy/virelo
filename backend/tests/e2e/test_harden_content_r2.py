# SPDX-License-Identifier: AGPL-3.0-or-later
"""Live probes for the second content hardening pass: the job-kind allowlist, direct submission of feature
kinds, the webhook token in traces, high-risk approvals, the outbound URL rule, the retention setting, fast
chunked-upload completion, webhook idempotency, knowledge clean-up on file deletion and account deletion races.

Every test asserts the correct behaviour. Run with:
    infrastructure/tests/e2e.sh tests/e2e/test_harden_content_r2.py

Only throwaway accounts of this run are used (owner_db removes them). Nothing is sent outside the server: the
only outbound URLs are on an unused private address (10.255.255.1), and a public http:// URL is only ever
stored after the save-time check proved the new rule is live (the send is then refused before connecting).
The retention setting is read and written back unchanged, in a finally block.
"""

from __future__ import annotations

import concurrent.futures as cf
import hashlib
import os
import secrets
import threading
import time
import uuid

import httpx
import pytest
from sqlalchemy import text

from tests.e2e.test_m1_flow import (  # noqa: F401  (fixtures)
    PW,
    client,
    owner_db,
    reset_rate_limits,
    signup_and_activate,
)
from tests.e2e.test_m2_flow import admin_client

LAN_URL = "http://10.255.255.1/e2e-never-reached"  # private, unused; never one of Virelo's own networks
DONE = ("succeeded", "failed", "cancelled")


@pytest.fixture(scope="module")
def env(owner_db):  # noqa: F811
    admin = admin_client(owner_db)
    _, alice = signup_and_activate(owner_db, admin, "alice")
    bob_email, bob = signup_and_activate(owner_db, admin, "bob")
    _, carol = signup_and_activate(owner_db, admin, "carol")
    ws = alice.get("/api/auth/me").json()["workspaces"][0]["id"]
    carol_ws = carol.get("/api/auth/me").json()["workspaces"][0]["id"]
    r = alice.post(f"/api/workspaces/{ws}/members", json={"email": bob_email, "role": "member"})
    assert r.status_code == 201, r.text
    return {"admin": admin, "alice": alice, "bob": bob, "carol": carol, "ws": ws, "carol_ws": carol_ws,
            "db": owner_db}  # fmt: skip


def node(id_: str, type_: str, **config) -> dict:
    return {"id": id_, "type": type_, "config": config}


def edge(src: str, dst: str, branch: str | None = None) -> dict:
    return {"id": f"{src}-{dst}", "source": src, "target": dst, "branch": branch}


def graph(nodes: list, edges: list) -> dict:
    return {"nodes": nodes, "edges": edges}


def wait_run(c, run_id: str, until=DONE, timeout: float = 120) -> dict:
    deadline = time.time() + timeout
    d: dict = {}
    while time.time() < deadline:
        d = c.get(f"/api/automation-runs/{run_id}").json()
        if d["run"]["status"] in until:
            return d
        time.sleep(1)
    raise AssertionError(f"run {run_id} did not reach {until}: {d.get('run')}")


# ---------------------------------------------------------------------------- 1, 2. job kinds


def test_background_job_steps_offer_and_accept_only_directly_submittable_kinds(env):
    alice, ws = env["alice"], env["ws"]
    kinds = {k["kind"]: k for k in alice.get("/api/jobs/kinds").json()}
    offered = {k["kind"] for k in alice.get("/api/automation/node-types").json()["job_kinds"]}
    assert offered, "the editor offers no job kinds at all"
    assert all(kinds[k]["direct"] for k in offered), sorted(k for k in offered if not kinds[k]["direct"])
    for refused in ("knowledge.ingest", "hub.import", "eval.run", "workspace.export", "agents.draft"):
        if refused in kinds:
            assert refused not in offered, refused
    g = graph(
        [node("m", "trigger.manual"), node("j", "job.submit", kind="knowledge.ingest", input={})],
        [edge("m", "j")],
    )
    r = alice.post("/api/automation/validate", json={"graph": g})
    assert r.status_code == 200 and not r.json()["ok"], r.text
    assert "own page" in str(r.json()), r.text
    # An automation that uses such a kind is kept (not deleted) but cannot run: a clear message, no job.
    r = alice.post(f"/api/workspaces/{ws}/automations", json={"name": "E2E refused kind", "graph": g})
    assert r.status_code == 201, r.text
    aid = r.json()["id"]
    assert "own page" in str(r.json()["problems"]), r.json()["problems"]
    r = alice.post(f"/api/automations/{aid}/runs", json={"input": {}})
    assert r.status_code == 422 and "own page" in r.text, r.text
    assert alice.get(f"/api/automations/{aid}").status_code == 200


@pytest.mark.parametrize(
    ("kind", "inp"),
    [
        ("workspace.export", {"export_id": str(uuid.uuid4())}),
        ("workspace.import", {"asset_id": str(uuid.uuid4())}),
        ("agents.draft", {"description": "an agent"}),
    ],
)
def test_feature_kinds_cannot_be_submitted_directly(env, kind, inp):
    # The member of a workspace could start these through the generic endpoint, bypassing the owner/admin
    # checks of the export, import and draft endpoints.
    bob, ws = env["bob"], env["ws"]
    r = bob.post(f"/api/workspaces/{ws}/jobs", json={"kind": kind, "input": inp})
    assert r.status_code == 403, r.text
    r = env["alice"].post(f"/api/workspaces/{ws}/jobs", json={"kind": kind, "input": inp})
    assert r.status_code == 403, r.text


# ---------------------------------------------------------------------------- 3. traces


def test_traces_do_not_record_the_incoming_webhook_token(env):
    marker = "whk_" + secrets.token_urlsafe(24)
    trace_id, span_id = secrets.token_hex(16), secrets.token_hex(8)
    anon = client()
    r = anon.post(f"/api/hooks/{marker}", json={}, headers={"traceparent": f"00-{trace_id}-{span_id}-01"})
    assert r.status_code == 404, r.text
    body = ""
    deadline = time.time() + 60
    with httpx.Client(timeout=10) as tempo:
        while time.time() < deadline:
            try:
                t = tempo.get(
                    f"http://tempo:3200/api/traces/{trace_id}", headers={"Accept": "application/json"}
                )
            except httpx.HTTPError:
                pytest.skip("Tempo is not reachable from the test container")
            if t.status_code == 200 and "/api/hooks" in t.text:
                body = t.text
                break
            time.sleep(3)
    if not body:
        pytest.skip("the trace was not exported (tracing off?)")
    assert marker not in body and marker[4:] not in body, "the webhook token is in the trace"
    assert "/api/hooks/[token]" in body


# ---------------------------------------------------------------------------- 4. high-risk approvals


def test_members_cannot_decide_high_risk_automation_approvals(env):
    alice, bob, ws = env["alice"], env["bob"], env["ws"]

    def start(name: str, after: dict) -> tuple[str, dict]:
        g = graph(
            [
                node("m", "trigger.manual"),
                node("ok", "approval", title=name, timeout_hours=1, notify=False),
                after,
            ],
            [edge("m", "ok"), edge("ok", after["id"], "approved")],
        )
        r = alice.post(f"/api/workspaces/{ws}/automations", json={"name": name, "graph": g})
        assert r.status_code == 201 and r.json()["problems"] == [], r.text
        rid = alice.post(f"/api/automations/{r.json()['id']}/runs", json={"input": {}}).json()["id"]
        wait_run(alice, rid, until=("waiting",))
        pending = [
            a for a in bob.get(f"/api/workspaces/{ws}/automation-approvals").json() if a["run_id"] == rid
        ]
        assert len(pending) == 1, pending  # members still see it
        return rid, pending[0]

    rid, high = start("E2E high", node("h", "http.request", method="POST", url=LAN_URL))
    assert high["risk"] == "high", high
    r = bob.post(f"/api/automation-approvals/{high['id']}/decide", json={"approve": True})
    assert r.status_code == 403 and "owners and admins" in r.text, r.text
    r = bob.post(f"/api/automation-approvals/{high['id']}/decide", json={"approve": False})
    assert r.status_code == 403, r.text
    r = alice.post(f"/api/automation-approvals/{high['id']}/decide", json={"approve": False, "comment": "no"})
    assert r.status_code == 200 and r.json()["status"] == "rejected", r.text
    assert wait_run(alice, rid)["run"]["status"] in DONE

    rid, low = start("E2E low", node("t", "transform", template="fine"))
    assert low["risk"] == "low", low
    r = bob.post(f"/api/automation-approvals/{low['id']}/decide", json={"approve": True})
    assert r.status_code == 200 and r.json()["status"] == "approved", r.text
    assert wait_run(alice, rid)["run"]["status"] == "succeeded"


def test_members_cannot_waive_approval_for_high_risk_tools(env):
    alice, bob, ws = env["alice"], env["bob"], env["ws"]
    waived = {"tools": ["http_request"], "approval_tools": []}
    r = bob.post(f"/api/workspaces/{ws}/agents", json={"name": "E2E waived", "config": waived})
    assert r.status_code == 403 and "owners and admins" in r.text, r.text
    r = bob.post(
        f"/api/workspaces/{ws}/agents",
        json={"name": "E2E kept", "config": {"tools": ["http_request"], "approval_tools": ["http_request"]}},
    )
    assert r.status_code == 201, r.text
    kept = r.json()["id"]
    r = alice.post(f"/api/workspaces/{ws}/agents", json={"name": "E2E owner waived", "config": waived})
    assert r.status_code == 201, r.text
    owner_agent = r.json()["id"]
    for aid in (kept, owner_agent):
        assert alice.delete(f"/api/agents/{aid}").status_code == 204


# ---------------------------------------------------------------------------- 5. outbound URLs


def test_outbound_url_rule_at_save_time(env):
    carol, ws = env["carol"], env["carol_ws"]

    def save(url: str) -> httpx.Response:
        return carol.post(
            f"/api/workspaces/{ws}/webhooks",
            json={"name": "e2e", "url": url, "events": ["social.post.published"], "active": False},
        )

    r = save("http://1.1.1.1/hook")  # public host over http: refused before anything is sent
    assert r.status_code == 422 and "https://" in r.text, r.text
    for url in (
        "http://127.0.0.1/x",
        "http://169.254.169.254/latest",
        "http://[::1]/x",
        "http://100.64.0.1/x",
        "http://[::ffff:127.0.0.1]/x",
        "http://postgres:5432/x",  # private addresses of Virelo's own networks are not "the LAN"
        "https://api:8000/x",
    ):
        r = save(url)
        assert r.status_code == 422, (url, r.text)
    r = save(LAN_URL)  # http:// to a host on the local network is allowed
    assert r.status_code == 201, r.text
    assert carol.delete(f"/api/webhooks/{r.json()['id']}").status_code == 204
    # automation HTTP request steps follow the same rule when saved
    g = graph(
        [node("m", "trigger.manual"), node("h", "http.request", url="http://1.1.1.1/x")], [edge("m", "h")]
    )
    r = carol.post(f"/api/workspaces/{ws}/automations", json={"name": "E2E http", "graph": g})
    assert r.status_code == 422 and "https://" in r.text, r.text
    g["nodes"][1]["config"]["url"] = LAN_URL
    r = carol.post(f"/api/workspaces/{ws}/automations", json={"name": "E2E lan", "graph": g})
    assert r.status_code == 201, r.text


def test_an_existing_public_http_webhook_is_refused_when_sending_and_kept(env):
    carol, ws, db = env["carol"], env["carol_ws"], env["db"]
    # Guard: only go on if the save-time rule is live (so the send below is refused before connecting).
    r = carol.post(
        f"/api/workspaces/{ws}/webhooks",
        json={"name": "legacy", "url": LAN_URL, "events": ["social.post.published"], "active": False},
    )
    assert r.status_code == 201, r.text
    hid = r.json()["id"]
    with db.begin() as c:  # what a webhook saved before the rule looks like
        c.execute(
            text("update webhooks set url = 'http://1.1.1.1/hook', active = true where id = :i"), {"i": hid}
        )
    r = carol.post(f"/api/webhooks/{hid}/ping")
    assert r.status_code == 202, r.text
    deadline, d = time.time() + 60, {}
    while time.time() < deadline:
        d = carol.get(f"/api/webhook-deliveries/{r.json()['id']}").json()
        if d.get("finished_at"):
            break
        time.sleep(1)
    assert d.get("finished_at") and d["status"] != "succeeded", d
    assert d["error"].startswith("Not sent") and "https://" in d["error"], d
    h = carol.get(f"/api/webhooks/{hid}").json()  # kept, switched off, with the reason shown
    assert h["active"] is False and h["disabled_reason"].startswith("Switched off"), h
    r = carol.patch(f"/api/webhooks/{hid}", json={"active": True})  # cannot be switched back on as it is
    assert r.status_code == 422 and "https://" in r.text, r.text
    assert carol.delete(f"/api/webhooks/{hid}").status_code == 204


# ---------------------------------------------------------------------------- 6. retention setting


def test_retention_setting(env):
    admin, alice = env["admin"], env["alice"]
    assert alice.get("/api/admin/settings/retention").status_code == 403
    r = admin.get("/api/admin/settings/retention")
    assert r.status_code == 200, r.text
    before = r.json()
    assert before["default_days"] == 90 and isinstance(before["history_days"], int), before
    try:
        for bad in (-1, 3651, "x", True, "90"):
            r = admin.put("/api/admin/settings/retention", json={"history_days": bad})
            assert r.status_code == 422, (bad, r.text)
        r = admin.put("/api/admin/settings/retention", json={"history_days": before["history_days"]})
        assert r.status_code == 200, r.text
    finally:
        admin.put("/api/admin/settings/retention", json={"history_days": before["history_days"]})
    assert admin.get("/api/admin/settings/retention").json()["history_days"] == before["history_days"]


# ---------------------------------------------------------------------------- 8. chunked upload completion


def test_completing_a_chunked_upload_is_quick_and_the_checksum_follows(env):
    carol, ws = env["carol"], env["carol_ws"]
    r = carol.post(f"/api/workspaces/{ws}/uploads", json={"name": "big.bin", "size_bytes": 1, "mime": "x/y"})
    part = r.json()["part_size"]
    carol.delete(f"/api/uploads/{r.json()['id']}")
    data = os.urandom(part + 4096)  # two parts
    up = carol.post(
        f"/api/workspaces/{ws}/uploads",
        json={"name": "big.bin", "size_bytes": len(data), "mime": "application/octet-stream"},
    ).json()
    assert up["part_count"] == 2, up
    for n in (1, 2):
        chunk = data[(n - 1) * part : n * part]
        r = carol.put(f"/api/uploads/{up['id']}/parts/{n}", content=chunk)
        assert r.status_code in (200, 204), r.text
    # Two completions at once (a retried request): one asset, no 500.
    with cf.ThreadPoolExecutor(2) as ex:
        res = list(ex.map(lambda _: carol.post(f"/api/uploads/{up['id']}/complete"), range(2)))
    codes = sorted(r.status_code for r in res)
    assert codes[0] == 201 and codes[1] in (201, 404, 409), [(r.status_code, r.text[:200]) for r in res]
    asset = next(r.json() for r in res if r.status_code == 201)
    assert asset["size_bytes"] == len(data)
    want = hashlib.sha256(data).hexdigest()
    deadline = time.time() + 120
    while time.time() < deadline and asset.get("sha256") != want:
        time.sleep(2)
        asset = carol.get(f"/api/assets/{asset['id']}").json()
    assert asset["sha256"] == want, asset
    names = [a["name"] for a in carol.get(f"/api/workspaces/{ws}/assets", params={"q": "big.bin"}).json()]
    assert names.count("big.bin") == 1, names
    assert carol.delete(f"/api/assets/{asset['id']}").status_code == 204


# ---------------------------------------------------------------------------- 9. webhook idempotency


def test_incoming_webhook_idempotency_key(env):
    alice, ws = env["alice"], env["ws"]
    g = graph([node("h", "trigger.webhook"), node("t", "transform", template="ok")], [edge("h", "t")])
    aid = alice.post(f"/api/workspaces/{ws}/automations", json={"name": "E2E idem", "graph": g}).json()["id"]
    url = alice.post(f"/api/automations/{aid}/enabled", json={"enabled": True}).json()["webhook_url"]
    path = url[url.index("/api/hooks/") :]
    anon = client()
    try:
        key = f"e2e-{uuid.uuid4()}"
        first = anon.post(path, json={"n": 1}, headers={"Idempotency-Key": key})
        assert first.status_code == 202, first.text
        again = anon.post(path, json={"n": 1}, headers={"Idempotency-Key": key})
        assert again.status_code == 200, again.text
        assert again.json()["run_id"] == first.json()["run_id"] and again.json()["duplicate"] is True
        # two copies of a new delivery at once start one run
        key2 = f"e2e-{uuid.uuid4()}"
        with cf.ThreadPoolExecutor(2) as ex:
            res = list(
                ex.map(lambda _: anon.post(path, json={}, headers={"Idempotency-Key": key2}), range(2))
            )
        assert sorted(r.status_code for r in res) == [200, 202], [r.text for r in res]
        assert len({r.json()["run_id"] for r in res}) == 1
        other = anon.post(path, json={"n": 1}, headers={"Idempotency-Key": f"e2e-{uuid.uuid4()}"})
        assert other.status_code == 202 and other.json()["run_id"] != first.json()["run_id"]
        plain = anon.post(path, json={"n": 1})
        assert plain.status_code == 202, plain.text
        bad = anon.post(path, json={}, headers={"Idempotency-Key": "has spaces"})
        assert bad.status_code == 400, bad.text
        runs = alice.get(f"/api/automations/{aid}/runs").json()
        items = runs["items"] if isinstance(runs, dict) else runs
        assert len(items) == 4, items
    finally:
        alice.post(f"/api/automations/{aid}/enabled", json={"enabled": False})


# ---------------------------------------------------------------------------- 10. knowledge


def _wait_doc(c, doc_id: str, timeout: float = 240) -> dict:
    deadline, d = time.time() + timeout, {}
    while time.time() < deadline:
        d = c.get(f"/api/knowledge/documents/{doc_id}").json()
        if d.get("status") in ("ready", "failed"):
            return d
        time.sleep(2)
    raise AssertionError(f"document {doc_id} still {d.get('status')}")


def _search(c, ws: str, q: str) -> list[dict]:
    r = c.post(f"/api/workspaces/{ws}/knowledge/search", json={"query": q, "k": 10, "rerank": False})
    assert r.status_code == 200, r.text
    return r.json()["results"]


def _ingest_jobs_active(db, doc_id: str) -> int:
    with db.begin() as c:
        return c.execute(
            text("""select count(*) from jobs where kind = 'knowledge.ingest'
                     and input->>'document_id' = :d and status in ('queued', 'running')"""),
            {"d": doc_id},
        ).scalar_one()


def _chunks(db, doc_id: str) -> int:
    with db.begin() as c:
        return c.execute(
            text("select count(*) from knowledge_chunks where document_id = :d"), {"d": doc_id}
        ).scalar_one()


def test_deleted_files_leave_knowledge_search(env):
    alice, ws, db = env["alice"], env["ws"], env["db"]
    word = f"quorvintal{secrets.token_hex(3)}"
    col = alice.post(f"/api/workspaces/{ws}/knowledge", json={"name": "E2E deletion"}).json()
    up = alice.post(
        f"/api/workspaces/{ws}/assets",
        files={
            "file": ("fact.txt", f"The {word} lighthouse stands on a granite reef.".encode(), "text/plain")
        },
    ).json()
    doc = alice.post(f"/api/knowledge/{col['id']}/documents", json={"asset_id": up["id"]}).json()
    assert _wait_doc(alice, doc["id"])["status"] == "ready"
    assert any(h["document_id"] == doc["id"] for h in _search(alice, ws, f"{word} lighthouse"))
    assert alice.delete(f"/api/assets/{up['id']}").status_code == 204
    assert alice.get(f"/api/knowledge/documents/{doc['id']}").status_code == 404
    assert not any(h["document_id"] == doc["id"] for h in _search(alice, ws, f"{word} lighthouse"))
    assert _chunks(db, doc["id"]) == 0

    # deleted while it is being indexed
    word2 = f"brennistal{secrets.token_hex(3)}"
    body = "\n\n".join(f"Paragraph {i}: the {word2} harbour keeps record number {i}." for i in range(3000))
    up = alice.post(
        f"/api/workspaces/{ws}/assets", files={"file": ("long.txt", body.encode(), "text/plain")}
    ).json()
    doc = alice.post(f"/api/knowledge/{col['id']}/documents", json={"asset_id": up["id"]}).json()
    time.sleep(1)
    assert alice.delete(f"/api/assets/{up['id']}").status_code == 204
    assert alice.get(f"/api/knowledge/documents/{doc['id']}").status_code == 404
    deadline = time.time() + 240
    while time.time() < deadline and _ingest_jobs_active(db, doc["id"]):
        time.sleep(2)
    assert _chunks(db, doc["id"]) == 0
    assert not any(h["document_id"] == doc["id"] for h in _search(alice, ws, f"{word2} harbour"))

    # deleting a collection takes its documents out of search too
    up = alice.post(
        f"/api/workspaces/{ws}/assets",
        files={"file": ("c.txt", f"The {word} bell rings at noon.".encode(), "text/plain")},
    ).json()
    doc = alice.post(f"/api/knowledge/{col['id']}/documents", json={"asset_id": up["id"]}).json()
    assert _wait_doc(alice, doc["id"])["status"] == "ready"
    assert alice.delete(f"/api/knowledge/{col['id']}").status_code == 204
    assert not any(h["document_id"] == doc["id"] for h in _search(alice, ws, f"{word} bell"))
    assert _chunks(db, doc["id"]) == 0


# ---------------------------------------------------------------------------- 11. account deletion races


def _wait_gone(db, uid: str, timeout: float = 120) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with db.begin() as c:
            if c.execute(text("select count(*) from users where id = :i"), {"i": uid}).scalar_one() == 0:
                return
        time.sleep(1)
    raise AssertionError(f"user {uid} was not purged")


def test_two_deletion_requests_and_two_purges_at_once(env):
    admin, db = env["admin"], env["db"]
    email, dave = signup_and_activate(db, admin, "dave")
    uid = dave.get("/api/auth/me").json()["user"]["id"]
    with cf.ThreadPoolExecutor(2) as ex:
        res = list(
            ex.map(
                lambda _: dave.post("/api/account/deletion", json={"password": PW, "confirm": email}),
                range(2),
            )
        )
    codes = sorted(r.status_code for r in res)
    assert codes[0] == 202 and codes[1] in (202, 401, 409), [(r.status_code, r.text[:200]) for r in res]
    with db.begin() as c:
        n = c.execute(
            text("select count(*) from account_deletions where user_id = :i"), {"i": uid}
        ).scalar_one()
    assert n == 1
    with cf.ThreadPoolExecutor(2) as ex:
        res = list(
            ex.map(
                lambda _: admin.post(
                    f"/api/admin/account-deletions/{uid}/purge", json={"confirm_email": email}
                ),
                range(2),
            )
        )
    assert all(r.status_code in (202, 404) for r in res), [(r.status_code, r.text[:200]) for r in res]
    assert any(r.status_code == 202 for r in res)
    _wait_gone(db, uid)
    r = admin.post(f"/api/admin/account-deletions/{uid}/purge", json={"confirm_email": email})
    assert r.status_code == 404, r.text


def test_purging_an_account_while_it_is_busy_leaves_nothing_behind(env):
    admin, db = env["admin"], env["db"]
    email, erin = signup_and_activate(db, admin, "erin")
    me = erin.get("/api/auth/me").json()
    uid, ws = me["user"]["id"], me["workspaces"][0]["id"]
    marker = f"e2e-race-{secrets.token_hex(4)}"
    stop, codes, lock = threading.Event(), [], threading.Lock()

    def busy(i: int) -> None:
        n = 0
        while not stop.is_set() and n < 60:
            n += 1
            if i == 0:
                r = erin.post("/api/workspaces", json={"name": f"{marker}-{n}"})
            else:
                r = erin.post(
                    f"/api/workspaces/{ws}/assets",
                    files={"file": (f"{marker}-{n}.txt", b"x" * 64, "text/plain")},
                )
            with lock:
                codes.append((("workspace", "upload")[i], r.status_code, r.text[:120]))
            if r.status_code in (401, 403):
                break
            time.sleep(0.15)

    with cf.ThreadPoolExecutor(2) as ex:
        futs = [ex.submit(busy, i) for i in range(2)]
        time.sleep(1.5)
        r = admin.post(f"/api/admin/account-deletions/{uid}/purge", json={"confirm_email": email})
        assert r.status_code == 202, r.text
        _wait_gone(db, uid)
        time.sleep(1)
        stop.set()
        for f in futs:
            f.result()
    assert codes and all(c < 500 for _, c, _ in codes), [x for x in codes if x[1] >= 500]
    with db.begin() as c:
        left_ws = c.execute(
            text("select count(*) from workspaces where name like :m"), {"m": f"{marker}%"}
        ).scalar_one()
        left_files = c.execute(
            text("select count(*) from assets where name like :m"), {"m": f"{marker}%"}
        ).scalar_one()
        members = c.execute(
            text("select count(*) from workspace_members where user_id = :i"), {"i": uid}
        ).scalar_one()
    assert (left_ws, left_files, members) == (0, 0, 0)
