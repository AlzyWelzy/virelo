# SPDX-License-Identifier: AGPL-3.0-or-later
"""Coding sessions and project variables: the client methods and `virelo session` / `virelo env`."""

from __future__ import annotations

import json

import httpx
from conftest import RUN, WS
from test_cli import invoke, wired  # noqa: F401  (fixture)
from test_client import _chat_routes

PID = "22222222-2222-2222-2222-222222222222"
SID = "33333333-3333-3333-3333-333333333333"
SESSION = {
    "id": SID,
    "workspace_id": WS,
    "project_id": PID,
    "conversation_id": "conv-1",
    "title": "Fix the parser",
    "branch": "virelo/fix-the-parser-333333",
    "base_branch": "main",
    "base_commit": "a" * 40,
    "status": "active",
    "forked_from": None,
    "created_at": "2026-12-01T10:00:00+00:00",
    "updated_at": "2026-12-01T11:00:00+00:00",
    "archived_at": None,
    "latest_run": {**RUN, "status": "succeeded"},
}
CKPT = {"id": "1764583200000000000", "sha": "b" * 40, "at": "2026-12-01T11:00:00+00:00", "message": "Paused"}


def _session_routes(api):
    def create(req, m):
        body = json.loads(req.content)
        out = {"session": {**SESSION, "title": body["title"], "latest_run": None}}
        if body.get("prompt"):
            out["run"] = RUN
        return httpx.Response(201, json=out)

    api.on("POST", f"/api/code/projects/{PID}/sessions", create)
    api.on("GET", f"/api/code/projects/{PID}/sessions", [SESSION])
    api.on(
        "GET",
        f"/api/code/sessions/{SID}",
        {**SESSION, "worktree": {"present": True, "head": "c" * 40, "dirty": True}, "project": {"id": PID}},
    )
    api.on(
        "POST",
        f"/api/code/sessions/{SID}/messages",
        lambda req, m: httpx.Response(
            201,
            json={
                "message": {
                    "id": "m1",
                    "role": "user",
                    "content": json.loads(req.content)["content"],
                    "run_id": "run-1",
                },
                "run": RUN,
            },
        ),
    )
    api.on(
        "POST",
        f"/api/code/sessions/{SID}/resume",
        lambda req, m: httpx.Response(
            201, json={"message": {"id": "m1", "role": "user", "content": "go", "run_id": "run-1"}, "run": RUN}
        ),
    )
    api.on("POST", f"/api/code/sessions/{SID}/cancel", {"stopped": True})
    api.on("POST", f"/api/code/sessions/{SID}/pause", {"stopped": False, "checkpoint": {**CKPT, "unchanged": False}})
    api.on("GET", f"/api/code/sessions/{SID}/checkpoints", [CKPT])
    api.on(
        "POST",
        f"/api/code/sessions/{SID}/checkpoints",
        lambda req, m: httpx.Response(
            201, json={**CKPT, "message": json.loads(req.content)["message"], "unchanged": True}
        ),
    )
    api.on(
        "POST",
        f"/api/code/sessions/{SID}/checkpoints/{CKPT['id']}/restore",
        {"restored": CKPT["id"], "saved_before": "1764583300000000000"},
    )
    api.on(
        "GET",
        f"/api/code/sessions/{SID}/changes",
        lambda req, m: httpx.Response(
            200,
            json={
                "branch": SESSION["branch"],
                "base_branch": "main",
                "base_commit": "a" * 40,
                "files": [{"status": "M", "path": "parser.py"}, {"status": "R", "path": "b.py", "from": "a.py"}],
                "summary": "2 files changed, 3 insertions(+)",
                "commits": 1,
                "conflicts": ["parser.py"],
                **(
                    {"patch": "diff --git a/parser.py b/parser.py\n+fixed\n", "patch_truncated": False}
                    if req.url.params.get("patch") == "true"
                    else {}
                ),
            },
        ),
    )
    api.on(
        "POST",
        f"/api/code/sessions/{SID}/fork",
        lambda req, m: httpx.Response(
            201, json={**SESSION, "id": "s2", "title": json.loads(req.content).get("title", "x"), "forked_from": SID}
        ),
    )
    api.on("POST", f"/api/code/sessions/{SID}/archive", {**SESSION, "status": "archived"})
    api.on("POST", f"/api/code/sessions/{SID}/unarchive", SESSION)
    api.on(
        "PATCH",
        f"/api/code/sessions/{SID}",
        lambda req, m: httpx.Response(200, json={**SESSION, **json.loads(req.content)}),
    )
    api.on("DELETE", f"/api/code/sessions/{SID}", 204)


def test_client_sessions(api, client):
    _session_routes(api)
    s, started = client.coding.create_session(PID, "Fix it", base_branch="main")
    assert s.title == "Fix it" and started is None
    assert api.json_of(api.last("POST", "/sessions$")) == {"title": "Fix it", "base_branch": "main"}
    _, started = client.coding.create_session(PID, "Fix it", prompt="Make the tests pass")
    assert started is not None and started.id == "run-1"

    [listed] = client.coding.sessions(PID, status="all", query="parser")
    assert listed.latest_run is not None and listed.latest_run.status == "succeeded"
    assert dict(api.last("GET", "/sessions$").url.params) == {"status": "all", "q": "parser", "limit": "50"}

    got = client.coding.session(SID)
    assert got.worktree == {"present": True, "head": "c" * 40, "dirty": True} and got.raw["project"]["id"] == PID

    msg, run = client.coding.send(SID, "Add a test")
    assert msg.content == "Add a test" and run.id == "run-1"
    assert client.coding.resume(SID)[1].id == "run-1"
    assert api.json_of(api.last("POST", "/resume$")) == {}
    client.coding.resume(SID, "Also update the docs")
    assert api.json_of(api.last("POST", "/resume$")) == {"content": "Also update the docs"}

    assert client.coding.cancel(SID) is True
    assert client.coding.pause(SID).id == CKPT["id"]
    assert [c.id for c in client.coding.checkpoints(SID)] == [CKPT["id"]]
    assert client.coding.checkpoint(SID, "Before refactor").unchanged is True
    assert client.coding.restore(SID, CKPT["id"])["saved_before"] == "1764583300000000000"

    ch = client.coding.changes(SID)
    assert ch["commits"] == 1 and "patch" not in ch
    assert client.coding.changes(SID, patch=True)["patch"].startswith("diff --git")

    assert client.coding.fork(SID, "Try another way").forked_from == SID
    assert client.coding.archive(SID).status == "archived"
    assert client.coding.unarchive(SID).status == "active"
    assert client.coding.rename_session(SID, "Parser fix").title == "Parser fix"
    client.coding.delete_session(SID, keep_branch=True)
    assert api.last("DELETE", SID).url.params["keep_branch"] == "true"


def test_client_projects_and_env(api, client):
    api.on("GET", f"/api/workspaces/{WS}/code/projects", [{"id": PID, "name": "app", "status": "ready"}])
    api.on("GET", f"/api/code/projects/{PID}/env", [{"name": "API_TOKEN", "secret": True}])
    api.on(
        "PUT",
        f"/api/code/projects/{PID}/env/(?P<name>.+)",
        lambda req, m: httpx.Response(200, json={"name": m["name"], "secret": json.loads(req.content)["secret"]}),
    )
    api.on("DELETE", f"/api/code/projects/{PID}/env/API_TOKEN", 204)
    assert client.coding.projects()[0].name == "app"
    assert client.coding.env(PID)[0].name == "API_TOKEN"
    assert client.coding.set_env(PID, "DEBUG", "1", secret=False).secret is False
    assert api.json_of(api.last("PUT", "/env/")) == {"value": "1", "secret": False}
    client.coding.delete_env(PID, "API_TOKEN")
    # user-supplied path segments cannot reach another route
    client.coding.set_env(PID, "../x", "v")
    assert api.last("PUT", "/env/").url.raw_path.endswith(b"/env/..%2Fx")


async def test_async_sessions(api, aclient):
    _session_routes(api)
    s, started = await aclient.coding.create_session(PID, "Fix it", prompt="go")
    assert s.id == SID and started is not None
    assert (await aclient.coding.cancel(SID)) is True
    assert (await aclient.coding.changes(SID, patch=True))["patch"].startswith("diff")
    assert (await aclient.coding.restore(SID, CKPT["id"]))["restored"] == CKPT["id"]


def test_cli_session_new_streams_the_turn(wired):  # noqa: F811
    _session_routes(wired)
    _chat_routes(wired)
    r = invoke("session", "new", PID, "Fix the parser", "--prompt", "Make the tests pass")
    assert r.exit_code == 0, r.output
    assert "Hello" in r.stdout and f"session {SID}" in r.stderr and "[tool] calculate" in r.stderr
    assert wired.json_of(wired.last("POST", "/sessions$"))["prompt"] == "Make the tests pass"


def test_cli_session_list_show_send(wired):  # noqa: F811
    _session_routes(wired)
    _chat_routes(wired)
    r = invoke("session", "list", PID)
    assert r.exit_code == 0 and "virelo/fix-the-parser-333333" in r.stdout and "active, succeeded" in r.stdout
    r = invoke("session", "show", SID)
    assert r.exit_code == 0 and "uncommitted changes" in r.stdout and "from main at aaaaaaaaaaaa" in r.stdout
    r = invoke("session", "send", SID, "Add", "a", "test")
    assert r.exit_code == 0 and "Hello" in r.stdout
    assert wired.json_of(wired.last("POST", "/messages$")) == {"content": "Add a test"}
    r = invoke("session", "send", SID, "--no-watch", input="from stdin\n")
    assert r.exit_code == 0 and "turn run-1" in r.stderr
    assert wired.json_of(wired.last("POST", "/messages$")) == {"content": "from stdin"}


def test_cli_session_watch_finished_turn_prints_saved_answer(wired):  # noqa: F811
    _session_routes(wired)
    _chat_routes(wired)
    done = {**RUN, "status": "succeeded"}
    wired.on(
        "GET",
        "/api/runs/run-1/events",
        lambda req, m: httpx.Response(200, content=f"data: {json.dumps({'type': 'done', 'run': done})}\n\n".encode()),
    )
    r = invoke("session", "watch", SID)
    assert r.exit_code == 0, r.output
    assert r.stdout.strip() == "Hello"


def test_cli_session_failed_turn_exits_1(wired):  # noqa: F811
    _session_routes(wired)
    _chat_routes(wired)
    failed = {**RUN, "status": "failed", "error": "model unavailable"}
    wired.on(
        "GET",
        "/api/runs/run-1/events",
        lambda req, m: httpx.Response(200, content=f"data: {json.dumps({'type': 'done', 'run': failed})}\n\n".encode()),
    )
    r = invoke("session", "resume", SID)
    assert r.exit_code == 1 and "failed: model unavailable" in r.stderr


def test_cli_session_diff_checkpoints_and_lifecycle(wired):  # noqa: F811
    _session_routes(wired)
    r = invoke("session", "diff", SID)
    assert r.exit_code == 0 and "+fixed" in r.stdout and "Would conflict with main: parser.py" in r.stderr
    r = invoke("session", "diff", SID, "--stat")
    assert r.exit_code == 0 and "M  parser.py" in r.stdout and "R  a.py -> b.py" in r.stdout
    r = invoke("session", "checkpoints", SID)
    assert r.exit_code == 0 and CKPT["id"] in r.stdout and "Paused" in r.stdout
    r = invoke("session", "checkpoint", SID, "-m", "Before refactor")
    assert r.exit_code == 0 and "nothing changed" in r.stdout
    r = invoke("session", "restore", SID, CKPT["id"])
    assert r.exit_code == 0 and f"virelo session restore {SID} 1764583300000000000" in r.stdout
    assert invoke("session", "pause", SID).stdout.startswith(f"Paused. Checkpoint {CKPT['id']}")
    assert invoke("session", "stop", SID).stdout.strip() == "Stopped."
    assert invoke("session", "fork", SID, "--title", "Other").stdout.startswith("s2")
    assert invoke("session", "archive", SID).stdout.strip() == "Archived."
    assert invoke("session", "unarchive", SID).stdout.strip() == "Active again."
    r = invoke("session", "delete", SID, input="n\n")
    assert r.exit_code == 1 and "branch virelo/fix-the-parser-333333" in r.stdout
    assert not [q for q in wired.requests if q.method == "DELETE"]
    r = invoke("session", "delete", SID, "--yes", "--keep-branch")
    assert r.exit_code == 0 and wired.last("DELETE", SID).url.params["keep_branch"] == "true"


def test_cli_env(wired):  # noqa: F811
    wired.on("GET", f"/api/code/projects/{PID}/env", [{"name": "API_TOKEN", "secret": True, "updated_at": None}])
    wired.on(
        "PUT",
        f"/api/code/projects/{PID}/env/(?P<name>.+)",
        lambda req, m: httpx.Response(200, json={"name": m["name"], **json.loads(req.content)}),
    )
    wired.on("DELETE", f"/api/code/projects/{PID}/env/API_TOKEN", 204)
    r = invoke("env", "list", PID)
    assert r.exit_code == 0 and "API_TOKEN" in r.stdout and "secret" in r.stdout
    r = invoke("env", "set", PID, "API_TOKEN", input="s3cret\n")  # piped: the value never appears in argv
    assert r.exit_code == 0 and "s3cret" not in r.output
    assert wired.json_of(wired.last("PUT", "/env/")) == {"value": "s3cret", "secret": True}
    r = invoke("env", "set", PID, "DEBUG", "1", "--plain")
    assert wired.json_of(wired.last("PUT", "/env/")) == {"value": "1", "secret": False}
    r = invoke("env", "unset", PID, "API_TOKEN")
    assert r.exit_code == 0 and "Removed API_TOKEN" in r.stdout
