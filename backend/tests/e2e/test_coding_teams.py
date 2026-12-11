# SPDX-License-Identifier: AGPL-3.0-or-later
"""End-to-end test of coding teams (docs/CODING_TEAMS.md) against a running stack.

Run with:  infrastructure/tests/e2e.sh tests/e2e/test_coding_teams.py

Covers: plans (refused, warnings, replaced), viewers (read only) and other workspaces (404), cancelling and
deleting; with the language model: a two-task team with a dependency, each task in its own session, reviewed and
merged into the team's branch, QA'd by the agent and a QA command, the base branch untouched, QA run again; a
planned team (the planner's tasks), started and cancelled while its agents work.
"""

from __future__ import annotations

import json
import os
import time

import pytest

from tests.e2e.test_coding import run, setup  # noqa: F401  (fixture)
from tests.e2e.test_m1_flow import owner_db, reset_rate_limits  # noqa: F401  (fixtures)

LIVE = ("planning", "running")


def task(key, owns, deps=(), **kw):
    return {"key": key, "role": kw.pop("role", "backend"), "title": kw.pop("title", f"Task {key}"),
            "instructions": kw.pop("instructions", "Do it."), "owns": list(owns), "depends_on": list(deps), **kw}  # fmt: skip


def wait_team(c, tid: str, until=lambda t: t["status"] not in LIVE, timeout: float = 2400) -> dict:
    deadline = time.time() + timeout
    t: dict = {}
    while time.time() < deadline:
        t = c.get(f"/api/code/teams/{tid}").json()
        if until(t):
            return t
        time.sleep(5)
    raise AssertionError(
        f"team {tid}: {t.get('status')} {[(x['key'], x['status']) for x in t.get('tasks', [])]}"
    )


def test_team_plans_and_access(setup):  # noqa: F811
    alice, carol, bob, pid = setup["alice"], setup["carol"], setup["bob"], setup["pid"]
    base = f"/api/code/projects/{pid}/teams"

    # Plans that cannot run are refused before anything is made.
    for bad, why in [
        ([task("a", ["app/"], ["b"]), task("b", ["tests/"], ["a"])], "cycle"),
        ([task("a", ["../etc"])], "pattern"),
        ([task("a", ["app/"], role="wizard")], "role"),
        ([task("a", ["app/"], ["nope"])], "not a task"),
    ]:
        r = alice.post(base, json={"title": "Bad", "goal": "g", "tasks": bad})
        assert r.status_code == 422, (why, r.text)
    assert alice.get(base).json() == []
    # Models: a role that does not exist, or a model the workspace does not have.
    one = [task("a", ["app/"])]
    r = alice.post(base, json={"title": "M", "goal": "g", "tasks": one, "models": {"wizard": "local"}})
    assert r.status_code == 422, r.text
    r = alice.post(base, json={"title": "M", "goal": "g", "tasks": one,
                               "models": {"reviewer": "00000000-0000-0000-0000-000000000001"}})  # fmt: skip
    assert r.status_code == 409 and "not configured" in r.text, r.text
    assert (
        alice.post(
            base, json={"title": "M", "goal": "g", "tasks": [task("a", ["app/"], attempts=4)]}
        ).status_code
        == 422
    )
    assert alice.get(base).json() == []

    # A plan to read first: nothing runs, and shared files are warned about.
    plan = [task("api", ["app/", "README.md"]), task("docs", ["README.md"], ["api"], role="docs")]
    r = alice.post(base, json={"title": "Plan only", "goal": "Improve things", "tasks": plan, "start": False})
    assert r.status_code == 201, r.text
    t = r.json()
    tid = t["id"]
    assert t["status"] == "planned" and t["job_id"] is None and t["base_branch"] == "main"
    assert t["branch"].startswith("virelo/team-plan-only-") and t["integration_session_id"] is None
    assert [(x["key"], x["status"], x["depends_on"]) for x in t["tasks"]] == [
        ("api", "pending", []),
        ("docs", "pending", ["api"]),
    ]
    assert any("api and docs both own README.md" in w for w in t["warnings"]), t["warnings"]
    listed = alice.get(base).json()
    assert [x["id"] for x in listed] == [tid] and listed[0]["task_counts"] == {"pending": 2}

    # Viewers read; other workspaces see nothing.
    assert carol.get(f"/api/code/teams/{tid}").status_code == 200
    assert carol.get(base).status_code == 200
    for r in (
        carol.post(base, json={"title": "x", "goal": "g", "tasks": plan, "start": False}),
        carol.put(f"/api/code/teams/{tid}/tasks", json={"tasks": plan}),
        carol.post(f"/api/code/teams/{tid}/start"),
        carol.post(f"/api/code/teams/{tid}/cancel"),
        carol.delete(f"/api/code/teams/{tid}"),
    ):
        assert r.status_code == 403, r.text
    for r in (
        bob.get(f"/api/code/teams/{tid}"),
        bob.put(f"/api/code/teams/{tid}/tasks", json={"tasks": plan}),
        bob.post(f"/api/code/teams/{tid}/start"),
        bob.post(f"/api/code/teams/{tid}/tasks/api/retry"),
        bob.delete(f"/api/code/teams/{tid}"),
    ):
        assert r.status_code == 404, r.text
    assert bob.get(base).status_code == 404

    # The plan can be replaced before the team starts.
    r = alice.put(
        f"/api/code/teams/{tid}/models", json={"models": {"reviewer": "local", "backend": "default"}}
    )
    assert r.status_code == 200 and r.json()["models"] == {"reviewer": "local"}, r.text
    assert carol.put(f"/api/code/teams/{tid}/models", json={"models": {}}).status_code == 403
    r = alice.post(f"/api/code/teams/{tid}/merge", json={})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "not_done", r.text
    r = alice.put(f"/api/code/teams/{tid}/tasks", json={"tasks": [task("only", ["docs/"], role="docs")]})
    assert r.status_code == 200, r.text
    assert [x["key"] for x in r.json()["tasks"]] == ["only"] and r.json()["warnings"] == []
    assert alice.post(f"/api/code/teams/{tid}/qa").status_code == 409  # nothing merged
    assert alice.post(f"/api/code/teams/{tid}/tasks/only/approve").status_code == 409  # not failed
    assert alice.post(f"/api/code/teams/{tid}/tasks/nope/retry").status_code == 404

    # Cancelled before it started; then deleted.
    r = alice.post(f"/api/code/teams/{tid}/cancel")
    assert r.status_code == 200 and r.json()["status"] == "cancelled" and r.json()["stopped_turns"] == 0
    assert r.json()["tasks"][0]["status"] == "cancelled"
    assert alice.post(f"/api/code/teams/{tid}/tasks/only/retry").status_code == 409
    assert alice.post(f"/api/code/teams/{tid}/start").status_code == 409
    assert alice.put(f"/api/code/teams/{tid}/tasks", json={"tasks": plan}).status_code == 409
    assert alice.delete(f"/api/code/teams/{tid}").status_code == 204
    assert alice.get(f"/api/code/teams/{tid}").status_code == 404


def _show(c, pid, ref: str, path: str) -> tuple[int, str]:
    res = run(c, pid, f"git show {ref}:{path}")
    return res["exit_code"], res["stdout"]


@pytest.mark.skipif(os.environ.get("E2E_SKIP_LLM") == "1", reason="language model tests disabled")
def test_team_runs_reviews_merges_and_qa(setup):  # noqa: F811
    alice, carol, pid = setup["alice"], setup["carol"], setup["pid"]
    main_before = run(alice, pid, "git rev-parse main")["stdout"].strip()
    tasks = [
        task(
            "mathutil",
            ["app/mathutil.py", "tests/test_mathutil.py"],
            title="Add a math helper",
            instructions="Create app/mathutil.py with a function add(a: int, b: int) -> int that returns a + b, "
            "and tests/test_mathutil.py with a pytest test for it. Run `python3 -m pytest -q` and make it pass.",
            acceptance="python3 -m pytest -q passes",
        ),
        task(
            "cli",
            ["app/__main__.py"],
            ["mathutil"],
            title="Command line sum",
            instructions="Change app/__main__.py so that `python3 -m app 2 3` prints 5: it reads two integers "
            "from the command line and prints mathutil.add of them (import it with `from app.mathutil import "
            "add`). Check it by running `python3 -m app 2 3`.",
            acceptance="`python3 -m app 2 3` prints 5",
        ),
    ]
    r = alice.post(
        f"/api/code/projects/{pid}/teams",
        json={
            "title": "Sum tool",
            "goal": "A command line tool that adds two numbers, with tests.",
            "tasks": tasks,
            "qa_command": 'python3 -m pytest -q && test "$(python3 -m app 2 3)" = 5',
        },
    )
    assert r.status_code == 201, r.text
    tid = r.json()["id"]
    assert r.json()["status"] == "running" and r.json()["job_id"]

    # The dependent task waits for the first one to be merged.
    t = wait_team(alice, tid, lambda t: t["tasks"][0]["status"] != "pending" or t["status"] not in LIVE, 300)
    assert t["tasks"][1]["status"] == "pending" and t["integration_session_id"], t
    assert carol.get(f"/api/code/teams/{tid}").json()["status"] in LIVE + ("needs_attention", "done")

    t = wait_team(alice, tid)
    if t["status"] != "done":  # the whole story, untruncated
        files = {p: _show(alice, pid, t["branch"], p)[1] for p in ("app/__main__.py", "app/mathutil.py")}
        tasks_out = [
            {k: x[k] for k in ("key", "status", "error", "review", "result", "changed")} for x in t["tasks"]
        ]
        pytest.fail(json.dumps({"team": {k: t[k] for k in ("status", "note", "error", "qa")}, "tasks": tasks_out,
                                "files": files}, indent=1))  # fmt: skip
    assert [x["status"] for x in t["tasks"]] == ["merged", "merged"]
    m, c = t["tasks"]
    assert (
        set(m["changed"]) <= {"app/mathutil.py", "tests/test_mathutil.py"}
        and "app/mathutil.py" in m["changed"]
    )
    assert c["changed"] == ["app/__main__.py"] and m["merged_commit"] and c["merged_commit"]
    assert m["review"].get("approve") is True and m["result"], m
    assert m["branch"] != c["branch"] and m["session_id"] != c["session_id"]
    assert (
        t["qa"]["passed"] is True and t["qa"]["verdict"] == "PASS" and t["qa"]["command"]["exit_code"] == 0
    ), t["qa"]

    # The work is on the team's branch; the branch it started from is untouched.
    code, out = _show(alice, pid, t["branch"], "app/mathutil.py")
    assert code == 0 and "def add" in out
    assert _show(alice, pid, t["branch"], "app/__main__.py")[1].count("add") >= 1
    assert run(alice, pid, "git rev-parse main")["stdout"].strip() == main_before
    assert _show(alice, pid, "main", "app/mathutil.py")[0] != 0
    res = run(alice, pid, f"git log --merges --format=%s main..{t['branch']}")
    assert "Merge task mathutil" in res["stdout"] and "Merge task cli" in res["stdout"], res
    # Each task and the team itself is an ordinary session of the project.
    sessions = {s["id"]: s for s in alice.get(f"/api/code/projects/{pid}/sessions").json()}
    assert {m["session_id"], c["session_id"], t["integration_session_id"]} <= set(sessions)
    assert sessions[t["integration_session_id"]]["branch"] == t["branch"]

    # QA again, on request.
    r = alice.post(f"/api/code/teams/{tid}/qa")
    assert r.status_code == 200 and r.json()["status"] == "running" and r.json()["qa"] == {}
    t = wait_team(alice, tid, timeout=900)
    assert t["status"] == "done" and t["qa"]["passed"], t["qa"]
    assert alice.delete(f"/api/code/teams/{tid}").status_code == 204
    assert t["integration_session_id"] in {
        s["id"] for s in alice.get(f"/api/code/projects/{pid}/sessions").json()
    }


@pytest.mark.skipif(os.environ.get("E2E_SKIP_LLM") == "1", reason="language model tests disabled")
def test_planned_team_and_cancel(setup):  # noqa: F811
    alice, pid = setup["alice"], setup["pid"]
    r = alice.post(
        f"/api/code/projects/{pid}/teams",
        json={
            "title": "Shout",
            "goal": "Add a function shout(name) to app/__init__.py that returns greet(name) in upper case, and a "
            "test for it in tests/test_shout.py. Also describe it in README.md.",
            "start": False,
            "review": False,
        },
    )
    assert r.status_code == 201, r.text
    tid = r.json()["id"]
    assert r.json()["status"] == "planning" and r.json()["tasks"] == []
    t = wait_team(alice, tid, timeout=600)
    assert t["status"] == "planned", (t["status"], t["error"])
    assert 1 <= len(t["tasks"]) <= 8
    keys = {x["key"] for x in t["tasks"]}
    for x in t["tasks"]:
        assert x["owns"] and x["instructions"] and set(x["depends_on"]) <= keys - {x["key"]}, x
    owned = " ".join(p for x in t["tasks"] for p in x["owns"])
    assert "app" in owned and "test" in owned, owned

    # Started, then cancelled while its agents work: their turns stop and nothing is left running.
    r = alice.post(f"/api/code/teams/{tid}/start")
    assert r.status_code == 200 and r.json()["status"] == "running", r.text
    assert alice.post(f"/api/code/teams/{tid}/start").status_code == 409
    t = wait_team(alice, tid, lambda t: any(x["status"] == "running" for x in t["tasks"]) or t["status"] not in LIVE,
                  600)  # fmt: skip
    assert t["status"] == "running", (t["status"], t["note"], t["error"])
    r = alice.post(f"/api/code/teams/{tid}/cancel")
    assert r.status_code == 200 and r.json()["status"] == "cancelled", r.text
    assert all(x["status"] in ("cancelled", "merged") for x in r.json()["tasks"])
    deadline = time.time() + 120
    while time.time() < deadline:
        t = alice.get(f"/api/code/teams/{tid}").json()
        runs = [x["latest_run"] for x in t["tasks"] if x["latest_run"]]
        if all(r["status"] not in ("queued", "running") for r in runs):
            break
        time.sleep(3)
    assert all(r["status"] not in ("queued", "running") for r in runs), runs
    time.sleep(20)  # the job stops on its next step and changes nothing more
    assert alice.get(f"/api/code/teams/{tid}").json()["status"] == "cancelled"
    assert alice.delete(f"/api/code/teams/{tid}").status_code == 204


@pytest.mark.skipif(os.environ.get("E2E_SKIP_LLM") == "1", reason="language model tests disabled")
def test_team_attempts_and_merge_into_your_branch(setup):  # noqa: F811
    alice, pid = setup["alice"], setup["pid"]
    t = task(
        "double",
        ["app/double.py"],
        title="A double helper",
        instructions="Create app/double.py with a function double(x: int) -> int that returns x * 2. Check it with "
        "`python3 -c 'from app.double import double; assert double(4) == 8'`.",
        acceptance="double(4) == 8",
        attempts=2,
    )
    r = alice.post(
        f"/api/code/projects/{pid}/teams",
        json={"title": "Double", "goal": "A double(x) helper.", "tasks": [t], "models": {"reviewer": "local"},
              "qa_command": "python3 -c 'from app.double import double; assert double(4) == 8'"},
    )  # fmt: skip
    assert r.status_code == 201, r.text
    tid = r.json()["id"]
    t = wait_team(alice, tid, lambda t: len(t["tasks"][0]["candidates"]) == 2 or t["status"] not in LIVE, 300)
    assert [c["n"] for c in t["tasks"][0]["candidates"]] == [1, 2], t["tasks"][0]
    t = wait_team(alice, tid)
    task_out = t["tasks"][0]
    if t["status"] != "done":
        pytest.fail(json.dumps({"team": {k: t[k] for k in ("status", "note", "error", "qa")},
                                "task": {k: task_out[k] for k in ("status", "error", "candidates", "review")}},
                               indent=1))  # fmt: skip
    statuses = sorted(c["status"] for c in task_out["candidates"])
    assert statuses in (["chosen", "not_chosen"], ["chosen", "dropped"]), task_out["candidates"]
    chosen = next(c for c in task_out["candidates"] if c["status"] == "chosen")
    assert task_out["session_id"] == chosen["session_id"] and chosen["reason"]
    assert t["models"] == {"reviewer": "local"}

    # Merge into main, which the project's checkout is on: one squashed commit.
    main_before = run(alice, pid, "git rev-parse main")["stdout"].strip()
    r = alice.post(f"/api/code/teams/{tid}/merge", json={"strategy": "squash", "message": "Add double()"})
    assert r.status_code == 200, r.text
    merged = r.json()["merge"]
    assert merged["into"] == "main" and merged["strategy"] == "squash" and len(merged["commit"]) == 40
    assert run(alice, pid, "git rev-parse main")["stdout"].strip() == merged["commit"]
    assert run(alice, pid, "git log -1 --format=%P main")["stdout"].split() == [main_before]
    assert run(alice, pid, "git log -1 --format=%s main")["stdout"].strip() == "Add double()"
    assert (
        run(alice, pid, "python3 -c 'from app.double import double; print(double(21))'")["stdout"].strip()
        == "42"
    )
    r = alice.post(f"/api/code/teams/{tid}/merge", json={"strategy": "squash"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "merged", r.text
    assert alice.delete(f"/api/code/teams/{tid}").status_code == 204
