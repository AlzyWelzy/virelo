# SPDX-License-Identifier: AGPL-3.0-or-later
"""End-to-end test of the M2 foundation: assets, chunked uploads, jobs, knowledge base and grounded chat.

Run with:  infrastructure/tests/e2e.sh tests/e2e/test_m2_flow.py
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import time

import pyotp
from docx import Document

from tests.e2e.test_m1_flow import (  # noqa: F401  (fixtures)
    PW,
    client,
    make_admin,
    owner_db,
    reset_rate_limits,
    signup_and_activate,
)

FACT = "The Virelo test vessel Quillfeather was launched from Port Aramund in 1987."
MARKDOWN = f"""# Fleet notes

## Quillfeather

{FACT} Its hull is painted ochre and it carries a crew of eleven.

## Other ships

The Brightwater is a ferry that runs between two islands and carries bicycles.
"""


def wait_job(c, job_id: str, timeout: float = 600) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        j = c.get(f"/api/jobs/{job_id}").json()
        if j["status"] in ("succeeded", "failed", "cancelled"):
            return j
        time.sleep(2)
    raise AssertionError(f"job {job_id} did not finish: {j}")


def admin_client(db):
    email, secret = make_admin(db)
    admin = client()
    admin.post("/api/auth/login", json={"email": email, "password": PW})
    assert admin.post("/api/auth/login/mfa", json={"code": pyotp.TOTP(secret).now()}).status_code == 200
    return admin


def test_m2_flow(owner_db):  # noqa: F811  (fixture imported above)
    admin = admin_client(owner_db)
    _, alice = signup_and_activate(owner_db, admin, "alice")
    _, bob = signup_and_activate(owner_db, admin, "bob")
    ws = alice.get("/api/auth/me").json()["workspaces"][0]["id"]
    bob_ws = bob.get("/api/auth/me").json()["workspaces"][0]["id"]

    # --- direct upload, content served back byte-identical, inert content type for HTML
    r = alice.post(
        f"/api/workspaces/{ws}/assets", files={"file": ("fleet.md", MARKDOWN.encode(), "text/plain")}
    )
    assert r.status_code == 201, r.text
    md = r.json()
    assert md["kind"] == "document" and md["size_bytes"] == len(MARKDOWN.encode())
    assert md["sha256"] == hashlib.sha256(MARKDOWN.encode()).hexdigest()
    got = alice.get(md["url"])
    assert got.status_code == 200 and got.content == MARKDOWN.encode()
    html = alice.post(
        f"/api/workspaces/{ws}/assets",
        files={"file": ("x.html", b"<html><script>alert(1)</script>", "text/html")},
    ).json()
    h = alice.get(html["url"])
    assert h.headers["content-type"].startswith("application/octet-stream"), h.headers
    assert "attachment" in h.headers["content-disposition"]
    # range requests (video scrubbing)
    rr = alice.get(md["url"], headers={"Range": "bytes=2-11"})
    assert rr.status_code == 206 and rr.content == MARKDOWN.encode()[2:12]

    # --- chunked upload: two parts (one full part, one remainder)
    probe = alice.post(f"/api/workspaces/{ws}/uploads", json={"name": "probe.bin", "size_bytes": 1}).json()
    part = probe["part_size"]
    assert alice.delete(f"/api/uploads/{probe['id']}").status_code == 204  # abort releases the S3 upload
    size = part + 1024 * 1024
    blob = os.urandom(size)
    up = alice.post(f"/api/workspaces/{ws}/uploads", json={"name": "big.bin", "size_bytes": size}).json()
    assert up["part_count"] == 2
    assert alice.post(f"/api/uploads/{up['id']}/complete").status_code == 409  # parts missing
    assert bob.put(f"/api/uploads/{up['id']}/parts/1", content=blob[:part]).status_code == 404
    for n, (a, b) in enumerate([(0, part), (part, size)], 1):
        r = alice.put(f"/api/uploads/{up['id']}/parts/{n}", content=blob[a:b], timeout=300)
        assert r.status_code == 200, r.text
    r = alice.post(f"/api/uploads/{up['id']}/complete", timeout=300)
    assert r.status_code == 201, r.text
    big = r.json()
    assert big["size_bytes"] == size
    # The SHA-256 is filled in shortly after completion (each part was checked against its MD5 on arrival).
    deadline = time.time() + 120
    while not big["sha256"] and time.time() < deadline:
        time.sleep(2)
        big = alice.get(f"/api/assets/{big['id']}").json()
    assert big["sha256"] == hashlib.sha256(blob).hexdigest()
    tail = alice.get(big["url"], headers={"Range": f"bytes={size - 100}-{size - 1}"})
    assert tail.content == blob[-100:]
    assert alice.delete(f"/api/assets/{big['id']}").status_code == 204

    # --- workspace isolation for assets
    assert bob.get(f"/api/assets/{md['id']}").status_code == 404
    assert bob.get(md["url"]).status_code == 404
    assert bob.get(f"/api/workspaces/{ws}/assets").status_code == 404
    assert bob.post(f"/api/workspaces/{ws}/assets", files={"file": ("a.txt", b"x")}).status_code in (403, 404)

    # --- knowledge base: markdown asset + a .docx built in memory
    col = alice.post(f"/api/workspaces/{ws}/knowledge", json={"name": "Fleet"}).json()
    d1 = alice.post(f"/api/knowledge/{col['id']}/documents", json={"asset_id": md["id"]}).json()
    doc = Document()
    doc.add_heading("Lighthouse log", 1)
    doc.add_paragraph("The Kestrel Point lighthouse keeper records a fog signal code of seven long blasts.")
    buf = io.BytesIO()
    doc.save(buf)
    dx = alice.post(f"/api/workspaces/{ws}/assets", files={"file": ("log.docx", buf.getvalue())}).json()
    assert dx["mime"].endswith("wordprocessingml.document"), dx
    d2 = alice.post(f"/api/knowledge/{col['id']}/documents", json={"asset_id": dx["id"]}).json()
    for d in (d1, d2):
        j = wait_job(alice, d["job_id"])
        assert j["status"] == "succeeded", j
    docs = {d["id"]: d for d in alice.get(f"/api/knowledge/{col['id']}/documents").json()}
    assert docs[d1["id"]]["status"] == "ready" and docs[d1["id"]]["chunk_count"] >= 1
    chunks = alice.get(f"/api/knowledge/documents/{d1['id']}/chunks").json()
    assert any("Quillfeather" in c["text"] for c in chunks)

    res = alice.post(
        f"/api/workspaces/{ws}/knowledge/search", json={"query": "When was the Quillfeather launched?"}
    )
    assert res.status_code == 200, res.text
    top = res.json()["results"][0]
    assert "1987" in top["text"] and top["document_id"] == d1["id"], res.json()
    res = alice.post(
        f"/api/workspaces/{ws}/knowledge/search", json={"query": "fog signal code at the lighthouse"}
    )
    assert res.json()["results"][0]["document_id"] == d2["id"], res.json()

    # --- jobs list and job events
    jobs = alice.get(f"/api/workspaces/{ws}/jobs", params={"kind": "knowledge."}).json()
    assert len(jobs) >= 2 and all(j["status"] == "succeeded" for j in jobs)
    with alice.stream("GET", f"/api/jobs/{d1['job_id']}/events", timeout=30) as s:
        first = next(line for line in s.iter_lines() if line.startswith("data: "))
    assert json.loads(first[6:])["status"] == "succeeded"

    # --- knowledge isolation: bob sees nothing of alice's
    assert bob.get(f"/api/knowledge/{col['id']}/documents").status_code == 404
    assert bob.get(f"/api/knowledge/documents/{d1['id']}").status_code == 404
    assert bob.get(f"/api/knowledge/documents/{d1['id']}/chunks").status_code == 404
    assert (
        bob.post(f"/api/workspaces/{ws}/knowledge/search", json={"query": "Quillfeather"}).status_code == 404
    )
    r = bob.post(f"/api/workspaces/{bob_ws}/knowledge/search", json={"query": "Quillfeather launched 1987"})
    assert r.status_code == 200 and r.json()["results"] == []
    assert bob.get(f"/api/jobs/{d1['job_id']}").status_code == 404
    bob_col = bob.post(f"/api/workspaces/{bob_ws}/knowledge", json={"name": "Mine"}).json()
    r = bob.post(f"/api/knowledge/{bob_col['id']}/documents", json={"asset_id": md["id"]})
    assert r.status_code == 404, r.text  # cannot index someone else's file

    # --- grounded chat: the agent searches the knowledge base and cites it
    conv = alice.post(f"/api/workspaces/{ws}/conversations", json={}).json()
    r = alice.post(
        f"/api/conversations/{conv['id']}/messages",
        json={
            "content": "According to my documents, which port was the Quillfeather launched from, and when?"
        },
    )
    assert r.status_code == 201, r.text
    run_id = r.json()["run"]["id"]
    with alice.stream("GET", f"/api/runs/{run_id}/events", timeout=300) as s:
        for line in s.iter_lines():
            if line.startswith("data: ") and json.loads(line[6:])["type"] == "done":
                break
    full = alice.get(f"/api/conversations/{conv['id']}").json()
    answer = next(m for m in full["messages"] if m["role"] == "assistant")
    assert any(p["type"] == "tool_call" and p["name"] == "search_knowledge" for p in answer["parts"]), answer
    assert "Aramund" in answer["content"] and "1987" in answer["content"], answer["content"]

    # --- reindex bumps the version; deleting a document removes its chunks
    r = alice.post(f"/api/knowledge/documents/{d1['id']}/reindex")
    assert r.status_code == 200
    assert wait_job(alice, r.json()["job_id"])["status"] == "succeeded"
    assert alice.get(f"/api/knowledge/documents/{d1['id']}").json()["version"] == 2
    assert alice.delete(f"/api/knowledge/documents/{d2['id']}").status_code == 204
    res = alice.post(f"/api/workspaces/{ws}/knowledge/search", json={"query": "fog signal code", "k": 20})
    assert all(h["document_id"] != d2["id"] for h in res.json()["results"])

    # --- API keys: act as their user, shown once, revocable, cannot mint more keys
    r = alice.post("/api/auth/api-keys", json={"name": "e2e"})
    assert r.status_code == 201, r.text
    key = r.json()["key"]
    assert key.startswith("vk_") and "key" not in alice.get("/api/auth/api-keys").json()[0]
    import httpx

    from tests.e2e.test_m1_flow import BASE

    with httpx.Client(base_url=BASE, headers={"Authorization": f"Bearer {key}"}, timeout=30) as api:
        assert api.get(f"/api/workspaces/{ws}/assets").status_code == 200
        assert api.get(f"/api/workspaces/{bob_ws}/assets").status_code == 404
        assert api.post("/api/auth/api-keys", json={"name": "x"}).status_code == 403
        assert alice.delete(f"/api/auth/api-keys/{r.json()['id']}").status_code == 204
        assert api.get(f"/api/workspaces/{ws}/assets").status_code == 401

    # --- admin: model registry and capacity
    models = {m["id"]: m for m in admin.get("/api/admin/models").json()}
    assert models["bge-m3"]["status"] == "installed"
    # Whichever chat model this install serves (gpt-oss-20b on a GPU, a small one on the CPU profile).
    assert any(m["task"] == "chat" and m["status"] == "installed" for m in models.values()), models
    cap = admin.get("/api/admin/capacity").json()
    assert set(cap["queues"]) >= {"gpu1-media", "cpu-default", "downloads"}
    assert cap["disk"]["models_free_gb"] > 0
    assert alice.get("/api/admin/models").status_code == 403

    # --- usage events recorded (local quotas only)
    with owner_db.begin() as c:
        from sqlalchemy import text

        kinds = {
            r[0] for r in c.execute(text("select kind from usage_events where workspace_id = :w"), {"w": ws})
        }
    assert {"embedding_chars", "llm_tokens"} <= kinds, kinds
