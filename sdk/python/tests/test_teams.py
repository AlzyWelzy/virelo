# SPDX-License-Identifier: AGPL-3.0-or-later
"""Coding teams: the client methods and `virelo team`."""

from __future__ import annotations

import json

import httpx
from test_cli import invoke, wired  # noqa: F401  (fixture)

PID = "22222222-2222-2222-2222-222222222222"
TID = "44444444-4444-4444-4444-444444444444"
TASK = {
    "id": "t1", "key": "api", "position": 0, "role": "backend", "title": "The API", "instructions": "Build it.",
    "acceptance": "", "owns": ["app/"], "depends_on": [], "status": "running", "session_id": "s1",
    "branch": "virelo/team-x-api-ab12", "run_id": "r1", "rounds": 0, "retries": 0, "changed": [], "violations": [],
    "review": {}, "result": "", "merged_commit": "", "error": "", "latest_run": {"id": "r1", "status": "running"},
}  # fmt: skip
TEAM = {
    "id": TID, "workspace_id": "w", "project_id": PID, "title": "Items", "goal": "Add items", "base_branch": "main",
    "branch": "virelo/team-items-444444", "base_commit": "abc", "status": "running", "max_parallel": 2,
    "review": True, "qa_command": "", "integration_session_id": "s0", "job_id": "j", "warnings": ["a and b both own x"],
    "qa": {}, "note": "", "error": "", "task_counts": {"running": 1, "pending": 1},
    "tasks": [TASK, {**TASK, "id": "t2", "key": "ui", "role": "frontend", "status": "pending", "depends_on": ["api"],
                     "session_id": None, "latest_run": None}],
}  # fmt: skip


def _routes(api, states=("running", "done")):
    seq = iter(states)
    last = {"status": "running"}

    def get(req, m):
        last["status"] = next(seq, last["status"])
        tasks = TEAM["tasks"] if last["status"] == "running" else [{**t, "status": "merged"} for t in TEAM["tasks"]]
        return httpx.Response(200, json={**TEAM, "status": last["status"], "tasks": tasks})

    api.on("GET", f"/api/code/projects/{PID}/teams", [{k: v for k, v in TEAM.items() if k != "tasks"}])
    api.on("POST", f"/api/code/projects/{PID}/teams", lambda req, m: httpx.Response(201, json=TEAM))
    api.on("GET", f"/api/code/teams/{TID}", get)
    api.on("PUT", f"/api/code/teams/{TID}/tasks", {**TEAM, "status": "planned"})
    for action in ("start", "cancel", "qa", "tasks/api/retry", "tasks/api/approve"):
        api.on("POST", f"/api/code/teams/{TID}/{action}", TEAM)
    api.on("DELETE", f"/api/code/teams/{TID}", lambda req, m: httpx.Response(204))


def test_client_teams(api, client):
    _routes(api)
    tasks = [{"key": "api", "role": "backend", "title": "t", "instructions": "i", "owns": ["app/"]}]
    t = client.coding.create_team(PID, "Items", "Add items", tasks=tasks, max_parallel=3, qa_command="pytest")
    body = api.json_of(api.last("POST", "/teams$"))
    assert body == {"title": "Items", "goal": "Add items", "max_parallel": 3, "review": True, "qa_command": "pytest",
                    "start": True, "tasks": tasks}  # fmt: skip
    assert t.id == TID and [x.key for x in t.tasks] == ["api", "ui"] and t.tasks[0].latest_run.status == "running"
    assert t.tasks[1].depends_on == ["api"] and t.warnings == ["a and b both own x"] and not t.stopped
    planned = client.coding.create_team(PID, "Items", "Add items", start=False)
    assert "tasks" not in api.json_of(api.last("POST", "/teams$")) and planned.id == TID
    listed = client.coding.teams(PID)
    assert listed[0].task_counts == {"running": 1, "pending": 1} and listed[0].tasks == []
    assert client.coding.set_team_tasks(TID, tasks).status == "planned"
    assert api.json_of(api.last("PUT", "/tasks$")) == {"tasks": tasks}
    client.coding.retry_task(TID, "api", instructions="Use SQLite.", start=False)
    assert api.json_of(api.last("POST", "/retry$")) == {"start": False, "instructions": "Use SQLite."}
    client.coding.approve_task(TID, "api")
    assert api.json_of(api.last("POST", "/approve$")) == {"start": True}
    for fn in (client.coding.start_team, client.coding.cancel_team, client.coding.rerun_team_qa):
        assert fn(TID).id == TID
    client.coding.delete_team(TID)
    seen = []
    done = client.coding.wait_team(TID, on_update=lambda t: seen.append(t.status))
    assert done.status == "done" and done.stopped and seen == ["running", "done"]


async def test_async_teams(api, aclient):
    _routes(api)
    t = await aclient.coding.create_team(PID, "Items", "Add items")
    assert t.branch == TEAM["branch"]
    assert (await aclient.coding.teams(PID))[0].status == "running"
    assert (await aclient.coding.wait_team(TID)).status == "done"


def test_cli_team_commands(wired, tmp_path):  # noqa: F811
    _routes(wired, states=("running", "running", "done", "done"))
    r = invoke("team", "list", PID)
    assert r.exit_code == 0 and "1 pending, 1 running" in r.output
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"tasks": [{"key": "api", "role": "backend", "title": "t", "instructions": "i",
                                           "owns": ["app/"]}]}))  # fmt: skip
    r = invoke("team", "new", PID, "Items", "--goal", "Add items", "--tasks", str(plan), "--parallel", "3")
    assert r.exit_code == 0, r.output
    assert wired.json_of(wired.last("POST", "/teams$"))["tasks"][0]["owns"] == ["app/"]
    r = invoke("team", "show", TID)
    assert r.exit_code == 0 and "api" in r.output and "frontend" in r.output and "a and b both own x" in r.output
    r = invoke("team", "watch", TID)
    assert r.exit_code == 0, r.output
    assert "ui: merged" in r.output
    for args in (("retry", TID, "api", "-i", "Use SQLite."), ("approve", TID, "api"), ("cancel", TID),
                 ("qa", TID), ("start", TID), ("delete", TID), ("plan", TID, str(plan))):  # fmt: skip
        r = invoke("team", *args)
        assert r.exit_code == 0, (args, r.output)
    r = invoke("team", "new", PID, "Items", "--goal", "")
    assert r.exit_code != 0 and "goal" in r.output.lower()


MERGED = {**TEAM, "status": "done", "models": {"reviewer": "local"},
          "merge": {"into": "main", "strategy": "squash", "commit": "f" * 40}}  # fmt: skip


def test_client_team_models_merge_and_attempts(api, client):
    _routes(api)
    api.on("PUT", f"/api/code/teams/{TID}/models", MERGED)
    api.on("POST", f"/api/code/teams/{TID}/merge", MERGED)
    client.coding.create_team(PID, "Items", "Add items", models={"reviewer": "local"})
    assert api.json_of(api.last("POST", "/teams$"))["models"] == {"reviewer": "local"}
    assert client.coding.set_team_models(TID, {"backend": "local"}).models == {"reviewer": "local"}
    assert api.json_of(api.last("PUT", "/models$")) == {"models": {"backend": "local"}}
    t = client.coding.merge_team(TID, into="main", strategy="squash", force=True)
    assert api.json_of(api.last("POST", "/merge$")) == {"strategy": "squash", "force": True, "into": "main"}
    assert t.merge["commit"] == "f" * 40
    task = {**TASK, "attempts": 2, "candidates": [{"n": 1, "status": "chosen", "reason": "Better."}]}
    api.on("GET", f"/api/code/teams/{TID}", {**MERGED, "tasks": [task]})
    shown = client.coding.team(TID).tasks[0]
    assert shown.attempts == 2 and shown.candidates[0]["status"] == "chosen"


def test_cli_team_merge_and_models(wired):  # noqa: F811
    _routes(wired)
    wired.on("PUT", f"/api/code/teams/{TID}/models", MERGED)
    wired.on("POST", f"/api/code/teams/{TID}/merge", MERGED)
    r = invoke("team", "new", PID, "Items", "--goal", "Add items", "--model", "reviewer=local", "--model", "backend=x")
    assert r.exit_code == 0, r.output
    assert wired.json_of(wired.last("POST", "/teams$"))["models"] == {"reviewer": "local", "backend": "x"}
    assert invoke("team", "new", PID, "Items", "--goal", "g", "--model", "nope").exit_code != 0
    r = invoke("team", "models", TID, "reviewer=local")
    assert r.exit_code == 0 and "reviewer=local" in r.output
    r = invoke("team", "merge", TID, "--squash", "--into", "main")
    assert r.exit_code == 0 and "Merged into main: ffffffffffff" in r.output
    assert wired.json_of(wired.last("POST", "/merge$")) == {"strategy": "squash", "force": False, "into": "main"}
