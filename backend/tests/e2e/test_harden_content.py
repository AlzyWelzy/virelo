# SPDX-License-Identifier: AGPL-3.0-or-later
"""Edge cases of chat, files, knowledge, jobs, automations, external AI and evaluations (hardening pass).

Every test asserts the correct behaviour. Run with:
    infrastructure/tests/e2e.sh tests/e2e/test_harden_content.py

Only throwaway accounts of this run are used (owner_db removes them). No installation-wide setting changes;
one test sets a per-user storage allowance on its own throwaway user. The local model is the only model used.
"""

from __future__ import annotations

import concurrent.futures as cf
import json
import time
import uuid

import pytest
from sqlalchemy import text

from tests.e2e.test_m1_flow import (  # noqa: F401  (fixtures)
    client,
    owner_db,
    reset_rate_limits,
    signup_and_activate,
)
from tests.e2e.test_workspaceui import admin_client, wait_done

ACTIVE = ("queued", "running")


@pytest.fixture(scope="module")
def env(owner_db):  # noqa: F811
    admin = admin_client(owner_db)
    _, alice = signup_and_activate(owner_db, admin, "alice")
    _, bob = signup_and_activate(owner_db, admin, "bob")
    ws = alice.get("/api/auth/me").json()["workspaces"][0]["id"]
    bob_ws = bob.get("/api/auth/me").json()["workspaces"][0]["id"]
    return {"admin": admin, "alice": alice, "bob": bob, "ws": ws, "bob_ws": bob_ws, "db": owner_db}


def new_conv(c, ws: str) -> str:
    r = c.post(f"/api/workspaces/{ws}/conversations", json={})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def wait_status(c, run_id: str, timeout: float = 120) -> dict:
    deadline = time.time() + timeout
    r: dict = {}
    while time.time() < deadline:
        r = c.get(f"/api/runs/{run_id}").json()
        if r["status"] not in ACTIVE:
            return r
        time.sleep(1)
    raise AssertionError(f"run {run_id} still {r.get('status')} after {timeout} s")


# ---------------------------------------------------------------------------- chat


def test_chat_input_edges(env):
    alice, ws = env["alice"], env["ws"]
    cid = new_conv(alice, ws)
    # blank messages are refused, not answered
    r = alice.post(f"/api/conversations/{cid}/messages", json={"content": " \n\t "})
    assert r.status_code == 422, r.text
    # NUL characters: a clear 422, not a 500
    r = alice.post(f"/api/workspaces/{ws}/conversations", json={"title": "a\u0000b"})
    assert r.status_code == 422, r.text
    r = alice.post(f"/api/conversations/{cid}/messages", json={"content": "a\u0000b"})
    assert r.status_code == 422, r.text
    r = alice.get(f"/api/workspaces/{ws}/conversations", params={"limit": -1})
    assert r.status_code == 422, r.text
    # retry with nothing to answer
    r = alice.post(f"/api/conversations/{cid}/retry", json={})
    assert r.status_code == 409, r.text
    # an attachment from nowhere
    r = alice.post(
        f"/api/conversations/{cid}/messages", json={"content": "x", "attachments": [str(uuid.uuid4())]}
    )
    assert r.status_code in (404, 422), r.text
    assert alice.get(f"/api/conversations/{cid}").json()["messages"] == []


def test_double_submit_starts_one_run(env):
    alice, ws = env["alice"], env["ws"]
    cid = new_conv(alice, ws)

    def send(i):
        return alice.post(f"/api/conversations/{cid}/messages", json={"content": f"Reply with just: ok {i}"})

    with cf.ThreadPoolExecutor(4) as ex:
        codes = sorted(r.status_code for r in ex.map(send, range(4)))
    full = alice.get(f"/api/conversations/{cid}").json()
    for run in full["active_runs"]:
        wait_status(alice, run["id"])
    assert codes == [201, 409, 409, 409], codes
    assert sum(1 for m in full["messages"] if m["role"] == "user") == 1


def test_stop_ends_the_run_and_frees_the_conversation(env):
    alice, bob, ws = env["alice"], env["bob"], env["ws"]
    cid = new_conv(alice, ws)
    r = alice.post(
        f"/api/conversations/{cid}/messages",
        json={
            "content": "Write a long, detailed essay (at least 1500 words) about the history of lighthouses."
        },
    )
    assert r.status_code == 201, r.text
    rid = r.json()["run"]["id"]
    time.sleep(3)
    # another workspace cannot see, follow or stop it
    assert bob.get(f"/api/runs/{rid}").status_code == 404
    assert bob.get(f"/api/runs/{rid}/events").status_code == 404
    assert bob.post(f"/api/runs/{rid}/cancel").status_code == 404
    assert alice.post(f"/api/runs/{rid}/cancel").status_code == 200
    assert alice.post(f"/api/runs/{rid}/cancel").status_code == 200  # twice is fine
    run = wait_status(alice, rid, timeout=90)
    assert run["status"] in ("cancelled", "succeeded"), run  # it may have finished just before the stop
    assert alice.post(f"/api/runs/{rid}/cancel").status_code == 200  # stopping a finished run is a no-op
    # the conversation accepts the next message
    r = alice.post(f"/api/conversations/{cid}/messages", json={"content": "Reply with just: ok"})
    assert r.status_code == 201, r.text
    assert wait_done(alice, r.json()["run"]["id"])["status"] == "succeeded"


def test_delete_conversation_during_a_run(env):
    alice, ws = env["alice"], env["ws"]
    cid = new_conv(alice, ws)
    r = alice.post(f"/api/conversations/{cid}/messages", json={"content": "Count from 1 to 30."})
    assert r.status_code == 201, r.text
    rid = r.json()["run"]["id"]
    time.sleep(1)
    assert alice.delete(f"/api/conversations/{cid}").status_code == 204
    assert alice.get(f"/api/conversations/{cid}").status_code == 404
    assert alice.get(f"/api/runs/{rid}").status_code == 404
    assert alice.post(f"/api/conversations/{cid}/retry", json={}).status_code == 404
    assert alice.post(f"/api/conversations/{cid}/messages", json={"content": "x"}).status_code == 404


def test_a_history_longer_than_the_context_still_gets_answers(env):
    alice, ws, db = env["alice"], env["ws"], env["db"]
    cid = new_conv(alice, ws)
    r = alice.post(f"/api/conversations/{cid}/messages", json={"content": "Reply with just: hi"})
    first = wait_done(alice, r.json()["run"]["id"])
    assert first["status"] == "succeeded", first
    # An earlier turn far beyond any context length (about 100k tokens).
    big = "lorem ipsum dolor sit amet " * 20000
    turn = [
        {
            "kind": "request",
            "parts": [{"part_kind": "user-prompt", "content": big, "timestamp": "2026-01-01T00:00:00Z"}],
        },
        {"kind": "response", "parts": [{"part_kind": "text", "content": "Noted."}]},
    ]
    with db.begin() as c:
        c.execute(
            text("update runs set model_messages = cast(:m as jsonb) || model_messages where id = :i"),
            {"m": json.dumps(turn), "i": first["id"]},
        )
    r = alice.post(f"/api/conversations/{cid}/messages", json={"content": "Reply with just: hi again"})
    assert r.status_code == 201, r.text
    second = wait_done(alice, r.json()["run"]["id"])
    assert second["status"] == "succeeded", second


# ---------------------------------------------------------------------------- files, jobs, knowledge


def test_list_filters_refuse_bad_values(env):
    alice, ws = env["alice"], env["ws"]
    for path, params in (
        (f"/api/workspaces/{ws}/assets", {"limit": -1}),
        (f"/api/workspaces/{ws}/assets", {"before": "garbage"}),
        (f"/api/workspaces/{ws}/jobs", {"limit": -1}),
        (f"/api/workspaces/{ws}/jobs", {"status": "bogus"}),
    ):
        r = alice.get(path, params=params)
        assert r.status_code == 422, (path, params, r.status_code, r.text)
    for path, params in (
        (f"/api/workspaces/{ws}/assets", {"q": "a\x00"}),
        (f"/api/workspaces/{ws}/search", {"q": "a\x00"}),
        (f"/api/workspaces/{ws}/events", {"type": "a\x00"}),
    ):
        r = alice.get(path, params=params)
        assert r.status_code in (200, 422), (path, r.status_code, r.text)
    # LIKE wildcards in a file search are literal
    r = alice.post(
        f"/api/workspaces/{ws}/assets", files={"file": ("plain.txt", b"hello there", "text/plain")}
    )
    assert r.status_code == 201, r.text
    names = [a["name"] for a in alice.get(f"/api/workspaces/{ws}/assets", params={"q": "%"}).json()]
    assert "plain.txt" not in names


def test_knowledge_edges_and_isolation(env):
    alice, bob, ws, bob_ws = env["alice"], env["bob"], env["ws"], env["bob_ws"]
    col = alice.post(
        f"/api/workspaces/{ws}/knowledge", json={"name": "Edges", "description": "keep me"}
    ).json()
    r = alice.patch(f"/api/knowledge/{col['id']}", json={"name": "Edges 2"})
    assert r.status_code == 200 and r.json()["description"] == "keep me", r.text
    r = alice.post(f"/api/knowledge/{col['id']}/documents", json={"url": "http://[::1"})
    assert r.status_code == 422, r.text
    r = alice.get(f"/api/knowledge/documents/{uuid.uuid4()}/chunks", params={"limit": -1})
    assert r.status_code in (404, 422), r.text
    # Bob's document cannot be indexed through Alice's workspace (knowledge.ingest is not a direct job)
    bcol = bob.post(f"/api/workspaces/{bob_ws}/knowledge", json={"name": "B"}).json()
    up = bob.post(
        f"/api/workspaces/{bob_ws}/assets",
        files={"file": ("b.txt", b"Bob's private text " * 5, "text/plain")},
    ).json()
    bdoc = bob.post(f"/api/knowledge/{bcol['id']}/documents", json={"asset_id": up["id"]}).json()
    r = alice.post(
        f"/api/workspaces/{ws}/jobs", json={"kind": "knowledge.ingest", "input": {"document_id": bdoc["id"]}}
    )
    assert r.status_code == 403, r.text
    kinds = {k["kind"]: k for k in alice.get("/api/jobs/kinds").json()}
    assert kinds["knowledge.ingest"]["direct"] is False
    # a damaged file fails clearly, it is not left pending
    up = alice.post(
        f"/api/workspaces/{ws}/assets",
        files={"file": ("broken.docx", b"PK\x03\x04 broken", "application/octet-stream")},
    ).json()
    d = alice.post(f"/api/knowledge/{col['id']}/documents", json={"asset_id": up["id"]})
    assert d.status_code == 201, d.text
    deadline = time.time() + 120
    doc = d.json()
    while time.time() < deadline and doc["status"] in ("pending", "processing"):
        time.sleep(2)
        doc = alice.get(f"/api/knowledge/documents/{doc['id']}").json()
    assert doc["status"] == "failed" and doc["error"], doc
    # reindex twice at once starts one job
    with cf.ThreadPoolExecutor(2) as ex:
        codes = sorted(
            r.status_code
            for r in ex.map(lambda _: alice.post(f"/api/knowledge/documents/{doc['id']}/reindex"), range(2))
        )
    assert codes == [200, 409], codes


def test_open_chunked_uploads_count_against_the_storage_allowance(env):
    admin, db = env["admin"], env["db"]
    _, carol = signup_and_activate(db, admin, "carol")
    me = carol.get("/api/auth/me").json()
    ws = me["workspaces"][0]["id"]
    r = admin.put(f"/api/admin/users/{me['user']['id']}/quotas", json={"max_storage_gb": 1})
    assert r.status_code == 200, r.text
    size = 600 * 1024**2  # two of these exceed 1 GB
    first = carol.post(f"/api/workspaces/{ws}/uploads", json={"name": "a.bin", "size_bytes": size})
    assert first.status_code == 201, first.text
    second = carol.post(f"/api/workspaces/{ws}/uploads", json={"name": "b.bin", "size_bytes": size})
    assert second.status_code == 413, second.text
    assert carol.delete(f"/api/uploads/{first.json()['id']}").status_code == 204
    assert carol.delete(f"/api/uploads/{first.json()['id']}").status_code == 404  # aborting twice
    again = carol.post(f"/api/workspaces/{ws}/uploads", json={"name": "b.bin", "size_bytes": size})
    assert again.status_code == 201, again.text
    assert carol.delete(f"/api/uploads/{again.json()['id']}").status_code == 204


# ---------------------------------------------------------------------------- automations


def test_automation_edges(env):
    alice, ws = env["alice"], env["ws"]
    bad = {
        "nodes": [
            {"id": "s", "type": "trigger.schedule", "config": {"cron": "0 7 * * *", "x": 1}},
            {"id": "t", "type": "transform", "config": {"template": "x"}},
        ],
        "edges": [{"id": "e", "source": "s", "target": "t"}],
    }
    r = alice.post(f"/api/workspaces/{ws}/automations", json={"name": "Bad schedule", "graph": bad})
    assert r.status_code == 201 and r.json()["problems"], r.text
    assert alice.get(f"/api/workspaces/{ws}/automations").status_code == 200
    assert alice.get(f"/api/automations/{r.json()['id']}").status_code == 200
    assert alice.delete(f"/api/automations/{r.json()['id']}").status_code == 204
    sup = json.loads(json.dumps(bad))
    sup["nodes"][0]["config"] = {"cron": "² 7 * * *"}
    r = alice.post("/api/automation/validate", json={"graph": sup})
    assert r.status_code == 200 and not r.json()["ok"], r.text

    hook = {
        "nodes": [
            {"id": "h", "type": "trigger.webhook", "config": {}},
            {"id": "t", "type": "transform", "config": {"template": "got {{ trigger.body.a }}"}},
        ],
        "edges": [{"id": "e", "source": "h", "target": "t"}],
    }
    hid = alice.post(f"/api/workspaces/{ws}/automations", json={"name": "Hook", "graph": hook}).json()["id"]
    url = alice.post(f"/api/automations/{hid}/enabled", json={"enabled": True}).json()["webhook_url"]
    path = url[url.index("/api/hooks/") :]
    anon = client()
    try:
        ct = {"content-type": "application/json"}
        r = anon.post(path, content=b'{"a": "\\u0000"}', headers=ct)
        assert r.status_code in (202, 422), r.text
        assert anon.post(path, content=b'{"a": NaN}', headers=ct).status_code == 400
        r = anon.post(path, json={"a": 1}, headers={"X-Gitlab-Token": "e2e-shared-secret", "X-Event": "push"})
        assert r.status_code == 202, r.text
        run = alice.get(f"/api/automation-runs/{r.json()['run_id']}").json()
        dumped = json.dumps(run)
        assert "e2e-shared-secret" not in dumped and "x-event" in dumped, dumped[:2000]
    finally:
        alice.post(f"/api/automations/{hid}/enabled", json={"enabled": False})


# ---------------------------------------------------------------------------- external AI, evals, webhooks


def test_acknowledgement_double_click(env):
    _, dave = signup_and_activate(env["db"], env["admin"], "dave")
    with cf.ThreadPoolExecutor(3) as ex:
        codes = list(ex.map(lambda _: dave.post("/api/external-ai/acknowledge").status_code, range(3)))
    assert codes == [200, 200, 200], codes


def test_eval_edges(env):
    alice, ws = env["alice"], env["ws"]
    ds = alice.post(f"/api/workspaces/{ws}/evals/datasets", json={"name": "Тест 数据"}).json()
    assert alice.post(f"/api/evals/datasets/{ds['id']}/cases", json={"input": "2+2?"}).status_code == 201
    r = alice.get(f"/api/evals/datasets/{ds['id']}/export")
    assert r.status_code == 200 and "2+2?" in r.text, r.text
    r = alice.post(f"/api/evals/datasets/{ds['id']}/cases", json={"input": "a\u0000"})
    assert r.status_code == 422, r.text
    r = alice.post(f"/api/evals/datasets/{ds['id']}/import", json={"jsonl": "[" * 100_000})
    assert r.status_code in (200, 422), r.text
    empty = alice.post(f"/api/workspaces/{ws}/evals/datasets", json={"name": "Empty"}).json()
    r = alice.post(
        f"/api/workspaces/{ws}/evals/runs", json={"dataset_id": empty["id"], "target": {"type": "chat"}}
    )
    assert r.status_code in (409, 422), r.text


def test_webhook_and_event_input(env):
    alice, ws = env["alice"], env["ws"]
    r = alice.post(
        f"/api/workspaces/{ws}/webhooks",
        json={"name": "a\u0000", "url": "https://example.com/x", "events": ["*"]},
    )
    assert r.status_code == 422, r.text
    for url in (
        "http://127.0.0.1/x",
        "https://[::1]/x",
        "https://user:pw@example.com/",
        "ftp://example.com/",
    ):
        r = alice.post(f"/api/workspaces/{ws}/webhooks", json={"name": "x", "url": url, "events": ["*"]})
        assert r.status_code in (400, 422), (url, r.text)
    types = alice.get("/api/webhooks/event-types").json()
    assert "social.post.published" in json.dumps(types)
