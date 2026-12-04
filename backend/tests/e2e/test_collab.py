# SPDX-License-Identifier: AGPL-3.0-or-later
"""End-to-end test of collaboration and data management against a running stack, through Traefik.

Comments, mentions and notifications; personal and workspace export; workspace import into another
workspace; retention; asset lineage; account deletion (grace period, cancel by signing in, admin purge);
and cross-workspace isolation for every new endpoint.

Run with:  infrastructure/tests/e2e.sh tests/e2e/test_collab.py
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import time
import uuid
import zipfile
from datetime import timedelta

import pyotp
from sqlalchemy import text

from tests.e2e.test_m1_flow import (  # noqa: F401  (fixtures)
    PW,
    client,
    make_admin,
    owner_db,
    reset_rate_limits,
    signup_and_activate,
)
from virelo.config import get_settings
from virelo.services import storage

NOTES = b"# Launch notes\n\nThe Quillfeather launches on Tuesday.\n"


def admin_client(db):
    email, secret = make_admin(db)
    admin = client()
    admin.post("/api/auth/login", json={"email": email, "password": PW})
    assert admin.post("/api/auth/login/mfa", json={"code": pyotp.TOTP(secret).now()}).status_code == 200
    return admin


def wait_for(fn, timeout: float = 300, every: float = 2.0):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = fn()
        if last:
            return last
        time.sleep(every)
    raise AssertionError(f"timed out; last value: {last!r}")


def wait_job(c, job_id: str, timeout: float = 600) -> dict:
    return wait_for(
        lambda: (
            (j := c.get(f"/api/jobs/{job_id}").json())["status"] in ("succeeded", "failed", "cancelled") and j
        ),
        timeout,
    )


def user_id(c) -> str:
    return c.get("/api/auth/me").json()["user"]["id"]


def run_workflow(name: str) -> None:
    """Run a scheduled maintenance workflow now instead of waiting for its schedule."""
    from temporalio.client import Client

    s = get_settings()

    async def go():
        tc = await Client.connect(s.temporal_address, namespace=s.temporal_namespace)
        await tc.execute_workflow(
            name, id=f"e2e-{name}-{uuid.uuid4().hex[:8]}", task_queue=s.temporal_task_queue,
            execution_timeout=timedelta(minutes=10),
        )  # fmt: skip

    asyncio.run(go())


def download(c, export_id: str) -> bytes:
    """Ask for a short-lived link, then download with it (signed in as the owner)."""
    r = c.post(f"/api/exports/{export_id}/link")
    assert r.status_code == 200, r.text
    got = c.get(r.json()["url"])
    assert got.status_code == 200, got.text
    return got.content


def hostile_archives(good: zipfile.ZipFile) -> list[tuple[str, bytes]]:
    """A path-traversal entry, a zip bomb and an index pointing at a file outside the archive layout."""
    manifest = good.read("manifest.json")

    def build(extra) -> bytes:
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("manifest.json", manifest)
            extra(z)
        return out.getvalue()

    def slip(z):
        z.writestr("../../etc/cron.d/evil", b"* * * * * root id\n")

    def bomb(z):
        zi = zipfile.ZipInfo("assets/files/x/zeros.bin")
        zi.compress_type = zipfile.ZIP_DEFLATED
        with z.open(zi, "w", force_zip64=True) as f:
            for _ in range(300):
                f.write(bytes(1024**2))

    def lying_index(z):
        z.writestr(
            "assets/index.json", json.dumps([{"id": "x", "name": "a", "size_bytes": 1, "path": "nope"}])
        )

    return [("slip", build(slip)), ("bomb", build(bomb)), ("index", build(lying_index))]


def notifications(c, **params) -> dict:
    r = c.get("/api/notifications", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def test_collab_flow(owner_db):  # noqa: F811  (fixture imported above)
    admin = admin_client(owner_db)
    alice_email, alice = signup_and_activate(owner_db, admin, "alice")
    bob_email, bob = signup_and_activate(owner_db, admin, "bob")
    carol_email, carol = signup_and_activate(owner_db, admin, "carol")
    _, mallory = signup_and_activate(owner_db, admin, "mallory")  # in no shared workspace
    alice_id, bob_id, mallory_id = (user_id(c) for c in (alice, bob, mallory))
    ws = alice.get("/api/auth/me").json()["workspaces"][0]["id"]
    bob_ws = bob.get("/api/auth/me").json()["workspaces"][0]["id"]

    # --- approval and invitations notify
    assert any(n["type"] == "account_approved" for n in notifications(alice)["items"])
    assert (
        alice.post(f"/api/workspaces/{ws}/members", json={"email": bob_email, "role": "member"}).status_code
        == 201
    )
    assert (
        alice.post(f"/api/workspaces/{ws}/members", json={"email": carol_email, "role": "viewer"}).status_code
        == 201
    )
    invite = next(n for n in notifications(bob)["items"] if n["type"] == "workspace_invite")
    assert invite["workspace_id"] == ws and invite["actor"]["id"] == alice_id and not invite["read"]

    # --- mention autocomplete lists members only
    found = alice.get(f"/api/workspaces/{ws}/mentionable", params={"q": "bob"}).json()
    assert [u["id"] for u in found] == [bob_id]
    assert alice.get(f"/api/workspaces/{ws}/mentionable", params={"q": "mallory"}).json() == []

    # --- a conversation with one message (inserted directly: no model needed for comments)
    conv = alice.post(f"/api/workspaces/{ws}/conversations", json={"title": "Launch plan"}).json()["id"]
    msg_id = str(uuid.uuid4())
    with owner_db.begin() as c:
        c.execute(
            text("""insert into messages (id, workspace_id, conversation_id, role, content, parts, created_by)
                    values (:id, :ws, :conv, 'user', 'When do we launch?', '[]', :u)"""),
            {"id": msg_id, "ws": ws, "conv": conv, "u": alice_id},
        )

    # --- comment on the message, mentioning Bob (member) and Mallory (not a member)
    body = f"@[Bob]({bob_id}) can you confirm? cc @[Mallory]({mallory_id})"
    r = alice.post(
        "/api/comments",
        json={"target_type": "conversation", "target_id": conv, "message_id": msg_id, "body": body},
    )
    assert r.status_code == 201, r.text
    root = r.json()
    assert root["mentions"] == [bob_id] and "@Mallory" in root["body"] and str(mallory_id) not in root["body"]
    mention = wait_for(
        lambda: next((n for n in notifications(bob)["items"] if n["type"] == "mention"), None), 30
    )
    assert mention["link"].startswith(f"/c/{conv}") and "can you confirm" in mention["body"]
    assert not any(n["type"] == "mention" for n in notifications(mallory)["items"])

    # --- Bob replies; Alice is notified of the reply; viewers read but can't write
    r = bob.post(
        "/api/comments",
        json={"target_type": "conversation", "target_id": conv, "parent_id": root["id"], "body": "Tuesday."},
    )
    assert r.status_code == 201, r.text
    reply = r.json()
    assert reply["parent_id"] == root["id"] and reply["message_id"] == msg_id
    assert any(n["type"] == "comment_reply" for n in notifications(alice)["items"])
    threads = carol.get("/api/comments", params={"target_type": "conversation", "target_id": conv}).json()
    assert threads["can_comment"] is False and len(threads["threads"]) == 1
    assert threads["threads"][0]["replies"][0]["body"] == "Tuesday."
    r = carol.post("/api/comments", json={"target_type": "conversation", "target_id": conv, "body": "hi"})
    assert r.status_code == 403
    counts = alice.get(
        "/api/comments/counts", params={"target_type": "conversation", "target_id": conv}
    ).json()
    assert counts == {"total": 2, "messages": {msg_id: 2}}

    # --- edit own only; delete own; owners can moderate (audited)
    assert bob.patch(f"/api/comments/{root['id']}", json={"body": "hijack"}).status_code == 403
    r = alice.patch(f"/api/comments/{root['id']}", json={"body": "Can someone confirm the date?"})
    assert r.status_code == 200 and r.json()["edited_at"]
    assert alice.delete(f"/api/comments/{reply['id']}").status_code == 204  # moderation by the owner
    with owner_db.begin() as c:
        assert (
            c.execute(
                text("select count(*) from audit_log where action = 'comment.moderated' and target_id = :t"),
                {"t": reply["id"]},
            ).scalar_one()
            == 1
        )

    # --- notification list, read state, preferences, live count
    first = notifications(bob, unread=True)
    assert first["unread"] >= 2
    nid = first["items"][0]["id"]
    assert bob.post(f"/api/notifications/{nid}/read").json()["unread"] == first["unread"] - 1
    with bob.stream("GET", "/api/notifications/stream", timeout=30) as s:
        assert s.status_code == 200 and s.headers["content-type"].startswith("text/event-stream")
        line = next(ln for ln in s.iter_lines() if ln.startswith("data:"))
        assert json.loads(line[5:])["unread"] == first["unread"] - 1
    assert bob.post("/api/notifications/read-all").json()["unread"] == 0
    assert bob.get("/api/notifications/unread-count").json() == {"unread": 0}
    prefs = alice.put(
        "/api/notifications/preferences", json={"prefs": {"job_finished": {"in_app": True, "email": False}}}
    ).json()
    jf = next(t for t in prefs["types"] if t["type"] == "job_finished")
    assert jf["in_app"] is True and jf["email"] is False
    assert (
        alice.put(
            "/api/notifications/preferences", json={"prefs": {"nope": {"in_app": 1, "email": 1}}}
        ).status_code
        == 422
    )

    # --- email digest: Bob's mention and reply emails are batched into the outbox
    run_workflow("NotificationDigest")
    with owner_db.begin() as c:
        subjects = [
            r[0]
            for r in c.execute(
                text("select subject from email_outbox where to_address = :e order by created_at"),
                {"e": bob_email},
            )
        ]
    assert any("mentioned you" in s or "new notifications" in s for s in subjects), subjects

    # --- files: lineage and comments on assets
    up = alice.post(f"/api/workspaces/{ws}/assets", files={"file": ("notes.md", NOTES, "text/plain")})
    assert up.status_code == 201, up.text
    parent = up.json()
    child_id = str(uuid.uuid4())
    summary = b"Launch: Tuesday.\n"
    child_key = f"ws/{ws}/{child_id}/notes-summary.md"
    asyncio.run(storage.put_bytes(child_key, summary, "text/markdown"))
    with owner_db.begin() as c:  # a derived file, recorded the way a generation job records one
        c.execute(
            text("""insert into assets (id, workspace_id, created_by, kind, name, mime, size_bytes, sha256,
                         storage_key, source, provenance, meta, parent_id)
                    values (:id, :ws, :u, 'document', 'notes-summary.md', 'text/markdown', :n, :sha, :key,
                            'generated', '{"model": "e2e"}', '{}', :p)"""),
            {
                "id": child_id,
                "ws": ws,
                "u": alice_id,
                "n": len(summary),
                "sha": hashlib.sha256(summary).hexdigest(),
                "key": child_key,
                "p": parent["id"],
            },
        )
    lin = alice.get(f"/api/assets/{child_id}/lineage").json()
    assert [a["id"] for a in lin["ancestors"]] == [parent["id"]]
    lin = alice.get(f"/api/assets/{parent['id']}/lineage").json()
    assert [d["id"] for d in lin["descendants"]] == [child_id] and lin["ancestors"] == []
    r = alice.post(
        "/api/comments", json={"target_type": "asset", "target_id": parent["id"], "body": "Source notes"}
    )
    assert r.status_code == 201
    asset_comment = r.json()

    # --- knowledge document comments
    col = alice.post(f"/api/workspaces/{ws}/knowledge", json={"name": "Launch"}).json()
    doc = alice.post(f"/api/knowledge/{col['id']}/documents", json={"asset_id": parent["id"]}).json()
    r = bob.post(
        "/api/comments", json={"target_type": "knowledge_document", "target_id": doc["id"], "body": "ok"}
    )
    assert r.status_code == 201, r.text

    # --- retention: owners and admins only; old conversations are deleted by the daily workflow
    assert bob.put(f"/api/workspaces/{ws}/retention", json={"conversation_days": 30}).status_code == 403
    r = alice.put(f"/api/workspaces/{ws}/retention", json={"conversation_days": 30})
    assert r.status_code == 200 and r.json()["conversation_days"] == 30
    assert carol.get(f"/api/workspaces/{ws}/retention").json() == {"conversation_days": 30, "can_edit": False}
    old = alice.post(f"/api/workspaces/{ws}/conversations", json={"title": "Ancient"}).json()["id"]
    with owner_db.begin() as c:
        c.execute(
            text("update conversations set updated_at = now() - interval '40 days' where id = :i"), {"i": old}
        )
    run_workflow("CollabDaily")
    assert alice.get(f"/api/conversations/{old}").status_code == 404
    assert alice.get(f"/api/conversations/{conv}").status_code == 200
    assert (
        alice.put(f"/api/workspaces/{ws}/retention", json={"conversation_days": None}).json()[
            "conversation_days"
        ]
        is None
    )

    # --- cross-workspace isolation: Mallory gets 404 for everything of Alice's
    for method, path, payload in [
        ("GET", f"/api/comments?target_type=conversation&target_id={conv}", None),
        ("GET", f"/api/comments/counts?target_type=asset&target_id={parent['id']}", None),
        ("POST", "/api/comments", {"target_type": "conversation", "target_id": conv, "body": "x"}),
        ("POST", "/api/comments", {"target_type": "asset", "target_id": parent["id"], "body": "x"}),
        ("PATCH", f"/api/comments/{root['id']}", {"body": "x"}),
        ("DELETE", f"/api/comments/{asset_comment['id']}", None),
        ("GET", f"/api/workspaces/{ws}/mentionable", None),
        ("GET", f"/api/assets/{parent['id']}/lineage", None),
        ("GET", f"/api/workspaces/{ws}/retention", None),
        ("PUT", f"/api/workspaces/{ws}/retention", {"conversation_days": 1}),
        ("POST", f"/api/workspaces/{ws}/export", None),
        ("GET", f"/api/workspaces/{ws}/exports", None),
        ("POST", f"/api/workspaces/{ws}/import", {"asset_id": parent["id"]}),
        ("POST", f"/api/notifications/{invite['id']}/read", None),
        ("DELETE", f"/api/notifications/{invite['id']}", None),
    ]:
        r = mallory.request(method, path, json=payload)
        assert r.status_code == 404, (method, path, r.status_code, r.text)
    # a comment in Mallory's own workspace cannot point at Alice's conversation either
    mallory_ws = mallory.get("/api/auth/me").json()["workspaces"][0]["id"]
    assert mallory_ws != ws
    assert carol.post(f"/api/workspaces/{ws}/export").status_code == 403  # viewers can't export

    # --- personal export
    r = alice.post("/api/account/export")
    assert r.status_code == 202, r.text
    exp = r.json()
    assert alice.post("/api/account/export").status_code == 409  # one at a time
    exp = wait_for(
        lambda: (e := alice.get(f"/api/exports/{exp['id']}").json())["status"] in ("ready", "failed") and e
    )
    assert exp["status"] == "ready", exp
    assert exp["downloadable"] is True
    assert bob.get(f"/api/exports/{exp['id']}").status_code == 404
    assert bob.post(f"/api/exports/{exp['id']}/link").status_code == 404
    content = download(alice, exp["id"])
    assert hashlib.sha256(content).hexdigest() == exp["sha256"]
    zf = zipfile.ZipFile(io.BytesIO(content))
    names = zf.namelist()
    assert json.loads(zf.read("profile.json"))["email"] == alice_email
    assert f"conversations/{conv}.json" in names and f"conversations/{conv}.md" in names
    assert zf.read(f"assets/files/{parent['id']}/notes.md") == NOTES
    assert any(c["id"] == root["id"] for c in json.loads(zf.read("comments.json")))
    # download links are short-lived and owner-only: useless without the owner's session, or without a token
    link = alice.post(f"/api/exports/{exp['id']}/link").json()
    assert client().get(link["url"]).status_code == 401
    assert bob.get(link["url"]).status_code == 404
    assert alice.get(f"/api/exports/{exp['id']}/download").status_code == 403
    assert alice.get(f"/api/exports/{exp['id']}/download?token=wrong").status_code == 403
    with owner_db.begin() as c:
        c.execute(
            text("update data_exports set link_expires_at = now() - interval '1 second' where id = :i"),
            {"i": exp["id"]},
        )
    assert alice.get(link["url"]).status_code == 403
    assert any(n["type"] == "export_ready" for n in notifications(alice)["items"])

    # --- workspace export, then import into Bob's own workspace (as another installation would)
    r = alice.post(f"/api/workspaces/{ws}/export")
    assert r.status_code == 202, r.text
    wexp = r.json()
    assert wait_job(alice, wexp["job_id"])["status"] == "succeeded"
    archive = download(alice, wexp["id"])
    wz = zipfile.ZipFile(io.BytesIO(archive))
    manifest = json.loads(wz.read("manifest.json"))
    assert manifest["format"] == "virelo-workspace-export" and manifest["counts"]["conversations"] >= 1
    up = bob.post(
        f"/api/workspaces/{bob_ws}/assets", files={"file": ("alice.zip", archive, "application/zip")}
    )
    assert up.status_code == 201, up.text
    r = bob.post(f"/api/workspaces/{bob_ws}/import", json={"asset_id": up.json()["id"]})
    assert r.status_code == 202, r.text
    job = wait_job(bob, r.json()["id"])
    assert job["status"] == "succeeded", job
    stats = job["output"]["imported"]
    assert stats["assets"] == 2 and stats["collections"] == 1
    convs = bob.get(f"/api/workspaces/{bob_ws}/conversations").json()
    imported = next(c for c in convs if c["title"] == "Launch plan")
    detail = bob.get(f"/api/conversations/{imported['id']}").json()
    assert [m["content"] for m in detail["messages"]] == ["When do we launch?"]
    files = bob.get(f"/api/workspaces/{bob_ws}/assets").json()
    assert all(f["name"] != "alice.zip" for f in files)  # the archive is removed after import
    copied = next(f for f in files if f["name"] == "notes.md")
    assert (
        bob.get(copied["url"]).content == NOTES
        and copied["provenance"]["imported"]["original_id"] == parent["id"]
    )
    derived = next(f for f in files if f["name"] == "notes-summary.md")
    assert derived["parent_id"] == copied["id"]  # lineage survives the move
    cols = bob.get(f"/api/workspaces/{bob_ws}/knowledge").json()
    assert [c["name"] for c in cols] == ["Launch"] and cols[0]["documents"] == 1
    # hostile archives are refused cleanly, and nothing is imported from them
    before = len(bob.get(f"/api/workspaces/{bob_ws}/assets").json())
    for label, blob in hostile_archives(wz):
        up = bob.post(
            f"/api/workspaces/{bob_ws}/assets", files={"file": (f"{label}.zip", blob, "application/zip")}
        )
        assert up.status_code == 201, up.text
        r = bob.post(f"/api/workspaces/{bob_ws}/import", json={"asset_id": up.json()["id"]})
        assert r.status_code == 202, r.text
        job = wait_job(bob, r.json()["id"])
        assert job["status"] == "failed" and job["error"], (label, job)
    after = bob.get(f"/api/workspaces/{bob_ws}/assets").json()
    assert len(after) == before + 3  # only the three uploaded archives (kept because the imports failed)

    # the imported data is isolated from Alice and Mallory
    assert alice.get(f"/api/conversations/{imported['id']}").status_code == 404
    assert mallory.get(f"/api/assets/{copied['id']}/lineage").status_code == 404

    # --- account deletion: re-auth, grace period, cancel by signing in, then an immediate admin purge
    dave_email, dave = signup_and_activate(owner_db, admin, "dave")
    dave_id = user_id(dave)
    dave_ws = dave.get("/api/auth/me").json()["workspaces"][0]["id"]
    r = dave.post("/api/account/deletion", json={"password": "wrong-password-1", "confirm": dave_email})
    assert r.status_code == 400
    r = dave.post("/api/account/deletion", json={"password": PW, "confirm": dave_email})
    assert r.status_code == 202 and r.json()["status"] == "pending", r.text
    assert dave.get("/api/auth/me").status_code == 401  # signed out everywhere
    r = dave.post("/api/auth/login", json={"email": dave_email, "password": PW})
    assert r.status_code == 200 and r.json().get("deletion_cancelled") is True, r.text
    assert dave.get("/api/account/deletion").json()["status"] == "cancelled"
    assert (
        dave.post(
            "/api/admin/account-deletions/" + dave_id + "/purge", json={"confirm_email": dave_email}
        ).status_code
        == 403
    )
    r = admin.post(
        f"/api/admin/account-deletions/{dave_id}/purge", json={"confirm_email": "nope@example.com"}
    )
    assert r.status_code == 400
    r = admin.post(f"/api/admin/account-deletions/{dave_id}/purge", json={"confirm_email": dave_email})
    assert r.status_code == 202, r.text

    def purged():
        with owner_db.begin() as c:
            return (
                c.execute(text("select count(*) from users where id = :u"), {"u": dave_id}).scalar_one() == 0
            )

    wait_for(purged, 120)
    with owner_db.begin() as c:
        assert (
            c.execute(text("select count(*) from workspaces where id = :w"), {"w": dave_ws}).scalar_one() == 0
        )
        assert (
            c.execute(text("select count(*) from sessions where user_id = :u"), {"u": dave_id}).scalar_one()
            == 0
        )
        row = c.execute(
            text("select status from account_deletions where user_id = :u"), {"u": dave_id}
        ).scalar_one()
        assert row == "purged"
        assert (
            c.execute(
                text("select count(*) from audit_log where action = 'account.purged' and target_id = :u"),
                {"u": dave_id},
            ).scalar_one()
            == 1
        )
    assert any(d["user_id"] == dave_id for d in admin.get("/api/admin/account-deletions").json())
    assert alice.get("/api/admin/account-deletions").status_code == 403
