# SPDX-License-Identifier: AGPL-3.0-or-later
"""The coding-team engine (services/coding_team_engine.py) driven step by step, with real git on a temporary
repository and scripted agents in place of chat runs. The database helpers are replaced by an in-memory store, so
these tests check the engine's decisions: start order, ownership, review rounds, merges, conflicts, QA."""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace as NS
from typing import Any

import pytest

from tests.unit.test_coding_sessions_git import LocalSandbox, git
from virelo.db.models import RunStatus
from virelo.services import coding_sessions as cs
from virelo.services import coding_team_engine as engine
from virelo.services.sandbox import Target

Agent = Callable[[Path, str], tuple[str, RunStatus]]


def run(coro):
    return asyncio.run(coro)


def write(wt: Path, path: str, text: str) -> None:
    (wt / path).parent.mkdir(parents=True, exist_ok=True)
    (wt / path).write_text(text)


class World:
    """The team, its tasks, sessions and runs in memory; agents are functions (worktree, prompt) -> answer."""

    def __init__(self, repo: Path, monkeypatch: pytest.MonkeyPatch, tasks: list[dict], **team: Any) -> None:
        self.repo, self.sb = repo, LocalSandbox(repo)
        self.main = Target(uuid.uuid4(), uuid.uuid4())
        self.team = NS(
            id=uuid.uuid4(), workspace_id=self.main.workspace_id, project_id=self.main.project_id,
            title="T", goal="Build it", base_branch="main", branch="virelo/team", base_commit="",
            status="running", max_parallel=2, review=True, qa_command="", integration_session_id=None,
            qa={}, note="", error="", finished_at=None, models={}, merge={},
        )  # fmt: skip
        for k, v in team.items():
            setattr(self.team, k, v)
        self.tasks = [
            NS(
                id=uuid.uuid4(),
                position=i,
                key=t["key"],
                role=t.get("role", "backend"),
                title=t["key"],
                instructions="Do it.",
                acceptance="",
                owns=t["owns"],
                depends_on=t.get("deps", []),
                attempts=t.get("attempts", 1),
                candidates=[],
                status="pending",
                session_id=None,
                run_id=None,
                rounds=0,
                retries=0,
                changed=[],
                violations=[],
                review={},
                result="",
                merged_commit="",
                error="",
                started_at=None,
                finished_at=None,
            )
            for i, t in enumerate(tasks)
        ]
        self.sessions: dict[uuid.UUID, NS] = {}
        self.keys: dict[uuid.UUID, str] = {}  # session -> task key ("integration")
        self.runs: dict[uuid.UUID, list[tuple[NS, str]]] = {}
        self.agents: dict[str, Agent] = {}
        self.prompts: dict[str, list[str]] = {}
        self.audits: list[tuple[str, dict]] = []
        self.reviews: list[str] = []
        self.review_tasks: list[str] = []
        self.reviewer: Callable[[str, str], tuple[bool, str]] = lambda key, diff: (True, "")
        self.busy: set[str] = set()  # agents whose turn is still running
        user = NS(id=uuid.uuid4(), name="T", email="t@example.org")
        p = NS(user=user)

        async def _load(uid, tid):
            return self.team, self.tasks, NS(id=self.main.project_id, settings={})

        async def _actor(uid):
            return p

        async def _update_task(uid, task_id, **values):
            t = next(x for x in self.tasks if x.id == task_id)
            for k, v in values.items():
                setattr(t, k, v)

        async def _update_team(uid, team_id, **values):
            for k, v in values.items():
                setattr(self.team, k, v)

        async def _session(uid, sid):
            return self.sessions.get(sid) if sid else None

        async def _latest(uid, conv):
            runs = self.runs.get(conv) or []
            if not runs:
                return None, ""
            r, answer = runs[-1]
            key = self.keys[next(s.id for s in self.sessions.values() if s.conversation_id == conv)]
            if key in self.busy:
                return NS(id=r.id, status=RunStatus.running, error=""), ""
            return r, answer

        async def _audit(uid, team, action, **details):
            self.audits.append((action, details))

        async def _send(p_, session, text):
            key = self.keys[session.id]
            self.prompts.setdefault(key, []).append(text)
            answer, status = self.agents[key](self.worktree(session.id), text)
            r = NS(id=uuid.uuid4(), status=status, error="" if status == RunStatus.succeeded else "boom")
            self.runs.setdefault(session.conversation_id, []).append((r, answer))
            return r.id

        async def _open_session(p_, proj, team, title, base, branch):
            sid = uuid.uuid4()
            base_commit = await cs.create_worktree(self.sb, self.main, sid, branch, base)
            s = NS(
                id=sid, branch=branch, base_commit=base_commit, conversation_id=uuid.uuid4(), status="active"
            )
            self.sessions[sid] = s
            self.keys[sid] = title.split(" · ", 1)[1]
            return s

        self.models_used: list[tuple[str, str]] = []  # (session title key, model key)
        self.choices: list[int] = []  # attempts the chooser was shown
        self.chooser: Callable[[list[dict]], int] = lambda attempts: 1

        async def _use_model(uid, team, session, key):
            if (team.models or {}).get(key):
                self.models_used.append((self.keys[session.id], key))

        async def _agent_model(uid, team, key):
            return (team.models or {}).get(key)

        for name, fn in {
            "_load": _load, "_actor": _actor, "_update_task": _update_task, "_update_team": _update_team,
            "_session": _session, "_latest": _latest, "_audit": _audit, "_send": _send,
            "_open_session": _open_session, "_use_model": _use_model, "_agent_model": _agent_model,
        }.items():  # fmt: skip
            monkeypatch.setattr(engine, name, fn)
        monkeypatch.setattr(engine, "target_for", lambda proj: self.main)

    def worktree(self, sid: uuid.UUID) -> Path:
        return self.repo / ".git" / "virelo" / "worktrees" / str(sid)

    def task(self, key: str) -> NS:
        return next(t for t in self.tasks if t.key == key)

    async def _choose(self, *, task, attempts, model=None):
        self.choices.append(len(attempts))
        self.chooser_model = model
        return NS(best=self.chooser(attempts), reason="It is better.")

    async def _review(self, *, task, diff, truncated, summary, model=None):
        key = task.split(" ", 2)[1]
        self.reviewer_model = model
        self.reviews.append(key)
        self.review_tasks.append(task)
        ok, notes = self.reviewer(key, diff)
        return NS(approve=ok, notes=notes)

    def step(self) -> bool:
        return run(
            engine.step(self.team.id, uuid.uuid4(), sb=self.sb, reviewer=self._review, chooser=self._choose)
        )

    def until_done(self, limit: int = 30) -> int:
        for i in range(limit):
            if self.step():
                return i + 1
        raise AssertionError(f"not done after {limit} steps: {[(t.key, t.status) for t in self.tasks]}")

    def show(self, path: str, branch: str | None = None) -> str:
        return git(self.repo, "show", f"{branch or self.team.branch}:{path}")


def coder(files: dict[str, str], summary: str = "Done.") -> Agent:
    def act(wt: Path, prompt: str):
        for path, text in files.items():
            write(wt, path, text)
        return summary, RunStatus.succeeded

    return act


def qa(verdict: str = "PASS") -> Agent:
    return lambda wt, prompt: (f"Checked.\nQA: {verdict}", RunStatus.succeeded)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "ws"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    write(r, "app/main.py", "x = 1\n")
    write(r, "web/index.ts", "let x = 1\n")
    write(r, "shared.txt", "one\n")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "init")
    return r


def test_two_tasks_with_a_dependency_review_and_qa(repo: Path, monkeypatch):
    w = World(
        repo, monkeypatch,
        [{"key": "api", "owns": ["app/"]}, {"key": "ui", "owns": ["web/"], "deps": ["api"], "role": "frontend"}],
        qa_command="make test",
    )  # fmt: skip
    w.agents = {
        "api": coder({"app/items.py": "ITEMS = []\n"}, "Added app/items.py with ITEMS."),
        "ui": coder({"web/items.ts": "export const items = []\n"}),
        "integration": qa("PASS"),
    }
    rounds = {"ui": 0}

    def reviewer(key: str, diff: str):
        if key == "ui" and rounds["ui"] == 0:
            rounds["ui"] += 1
            return False, "Add a test."
        return True, ""

    w.reviewer = reviewer
    ran: list[str] = []

    async def run_command(sb, t, settings, command, **kw):
        ran.append(command)
        return NS(exit_code=0, stdout="ok", stderr="", refused="", timed_out=False)

    @contextlib.asynccontextmanager
    async def no_db(*a, **k):
        yield None

    async def load_env(s, pid):
        return NS(values={}, mask=lambda x: x)

    monkeypatch.setattr(engine.ops, "run_command", run_command)
    monkeypatch.setattr(engine, "db_session", no_db)
    monkeypatch.setattr(engine.coding_env, "load", load_env)

    # First step: the integration session, and only api starts (ui waits for it).
    assert w.step() is False
    assert w.team.integration_session_id is not None and w.team.base_commit
    assert [t.status for t in w.tasks] == ["running", "pending"]
    w.until_done()

    assert w.team.status == "done", (w.team.note, w.team.error)
    assert [t.status for t in w.tasks] == ["merged", "merged"]
    assert w.reviews == ["api", "ui", "ui"]  # ui was sent back once
    assert w.task("ui").rounds == 1 and "Add a test." in w.prompts["ui"][1]
    # ui started from the team branch with api merged, and was told api's summary.
    assert "Added app/items.py with ITEMS." in w.prompts["ui"][0]
    # Its reviewer, who sees only ui's diff, is told what api already merged.
    assert (
        "Already merged before it" in w.review_tasks[1]
        and "Added app/items.py with ITEMS." in w.review_tasks[1]
    )
    assert "Already merged" not in w.review_tasks[0]
    assert w.show("app/items.py") == "ITEMS = []\n" and w.show("web/items.ts") == "export const items = []\n"
    assert w.task("api").changed == ["app/items.py"] and w.task("api").merged_commit
    assert w.team.qa["passed"] is True and w.team.qa["verdict"] == "PASS" and ran == ["make test"]
    assert [a for a, _ in w.audits] == ["coding.team.merge", "coding.team.merge", "coding.team.qa"]
    assert git(repo, "show", "main:app/main.py") == "x = 1\n"  # the base branch is not touched


def test_ownership_is_enforced(repo: Path, monkeypatch):
    w = World(repo, monkeypatch, [{"key": "api", "owns": ["app/"]}], review=False)

    def api(wt: Path, prompt: str):
        if "do not own" in prompt:  # put the stray file back
            git(wt, "checkout", w.task("api").session_base, "--", "web/index.ts")
        else:
            write(wt, "app/a.py", "a = 1\n")
            write(wt, "web/index.ts", "hacked\n")
        return "Done.", RunStatus.succeeded

    w.agents = {"api": api, "integration": qa("PASS")}
    w.step()
    w.task("api").session_base = w.sessions[w.task("api").session_id].base_commit
    w.step()  # finished: the stray file is found, the agent is asked to fix it
    assert w.task("api").violations == ["web/index.ts"] and w.task("api").rounds == 1
    w.until_done()
    assert w.team.status == "done" and w.task("api").status == "merged"
    assert w.show("web/index.ts") == "let x = 1\n" and w.show("app/a.py") == "a = 1\n"


def test_files_it_keeps_changing_are_put_back(repo: Path, monkeypatch):
    w = World(
        repo, monkeypatch,
        [{"key": "api", "owns": ["app/"]}, {"key": "ui", "owns": ["web/"], "deps": ["api"]}],
    )  # fmt: skip
    write(repo, "stray1.txt", "base\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "stray1")

    def api(wt: Path, prompt: str):  # ignores every request to put the files back
        write(wt, "app/a.py", "a = 1\n")
        write(wt, "shared.txt", "mine\n")
        write(wt, "stray[1].txt", "new\n")  # a name git would read as a pattern matching stray1.txt
        (wt / "web" / "index.ts").unlink(missing_ok=True)
        return "Done.", RunStatus.succeeded

    diffs: list[str] = []

    def reviewer(key: str, diff: str):
        diffs.append(diff)
        return True, ""

    w.reviewer = reviewer
    w.agents = {"api": api, "ui": coder({"web/b.ts": "b\n"}), "integration": qa()}
    w.until_done()
    api_t = w.task("api")
    assert api_t.rounds == engine.teams.MAX_ROUNDS
    assert sum("do not own" in x for x in w.prompts["api"]) == engine.teams.MAX_ROUNDS
    # After the last request, Virelo put them back itself and the rest went on to review and merge.
    assert api_t.status == "merged" and api_t.changed == ["app/a.py"]
    assert api_t.violations == ["shared.txt", "stray[1].txt", "web/index.ts"]
    assert "shared.txt" not in diffs[0] and "app/a.py" in diffs[0]
    assert ("coding.team.restore", {"task": "api", "files": api_t.violations}) in w.audits
    assert w.show("app/a.py") == "a = 1\n" and w.show("shared.txt") == "one\n"
    assert w.show("web/index.ts") == "let x = 1\n" and w.show("stray1.txt") == "base\n"
    assert "stray[1].txt" not in git(repo, "ls-tree", "-r", "--name-only", w.team.branch)
    assert w.task("ui").status == "merged" and w.team.status == "done"


def test_failed_task_blocks_dependents(repo: Path, monkeypatch):
    w = World(
        repo, monkeypatch,
        [{"key": "api", "owns": ["app/"]}, {"key": "ui", "owns": ["web/"], "deps": ["api"]}],
        review=False,
    )  # fmt: skip
    w.agents = {"api": lambda wt, prompt: ("", RunStatus.failed), "ui": coder({}), "integration": qa()}
    w.until_done()
    assert w.task("api").status == "failed" and "turn failed" in w.task("api").error
    assert w.task("api").retries == 1
    assert w.task("ui").status == "blocked" and w.task("ui").session_id is None
    assert w.team.status == "needs_attention" and "api, ui" in w.team.note


def test_conflict_goes_to_the_integration_agent(repo: Path, monkeypatch):
    w = World(
        repo, monkeypatch,
        [{"key": "a", "owns": ["shared.txt", "app/"]}, {"key": "b", "owns": ["shared.txt", "web/"]}],
        review=False,
    )  # fmt: skip

    def integration(wt: Path, prompt: str):
        if "QA" in prompt.split("\n", 1)[0] or "QA agent" in prompt:
            return "QA: PASS", RunStatus.succeeded
        branch = prompt.split("Merge branch ", 1)[1].split(" ", 1)[0]
        with contextlib.suppress(Exception):
            git(wt, "merge", "--no-ff", branch)
        write(wt, "shared.txt", "one\nfrom a\nfrom b\n")
        git(wt, "add", "-A")
        git(wt, "commit", "-q", "--no-edit")
        return "Merged both.", RunStatus.succeeded

    w.agents = {
        "a": coder({"shared.txt": "one\nfrom a\n"}),
        "b": coder({"shared.txt": "one\nfrom b\n"}),
        "integration": integration,
    }
    w.until_done()
    assert w.team.status == "done", w.team.note
    assert [t.status for t in w.tasks] == ["merged", "merged"]
    assert w.show("shared.txt") == "one\nfrom a\nfrom b\n"
    conflict = [d for a, d in w.audits if a == "coding.team.conflict"]
    assert conflict == [{"task": "b", "files": ["shared.txt"]}]
    assert w.task("b").review["conflicts"] == ["shared.txt"]


def test_unresolved_conflict_fails_the_task(repo: Path, monkeypatch):
    w = World(
        repo, monkeypatch,
        [{"key": "a", "owns": ["shared.txt"]}, {"key": "b", "owns": ["shared.txt"]}],
        review=False,
    )  # fmt: skip

    def integration(wt: Path, prompt: str):
        branch = prompt.split("Merge branch ", 1)[1].split(" ", 1)[0]
        with contextlib.suppress(Exception):
            git(wt, "merge", "--no-ff", branch)  # ...and leaves the conflict there
        return "I could not combine them.", RunStatus.succeeded

    w.agents = {
        "a": coder({"shared.txt": "a\n"}),
        "b": coder({"shared.txt": "b\n"}),
        "integration": integration,
    }
    w.until_done()
    assert w.task("a").status == "merged" and w.task("b").status == "failed"
    assert "could not combine" in w.task("b").error
    assert run(engine.teams.worktree_clean(w.sb, cs.session_target(w.main, w.team.integration_session_id)))
    assert w.team.status == "needs_attention"


def test_failed_turn_is_continued_once(repo: Path, monkeypatch):
    w = World(repo, monkeypatch, [{"key": "api", "owns": ["app/"]}], review=False)
    calls = {"n": 0}

    def api(wt: Path, prompt: str):
        calls["n"] += 1
        if calls["n"] == 1:
            return "", RunStatus.failed
        write(wt, "app/x.py", "x\n")
        return "Done.", RunStatus.succeeded

    w.agents = {"api": api, "integration": qa("FAIL")}
    w.until_done()
    assert w.task("api").status == "merged" and w.task("api").retries == 1
    assert "before you finished" in w.prompts["api"][1]
    # QA said FAIL: the team needs attention, with the report kept.
    assert w.team.status == "needs_attention" and w.team.qa["passed"] is False
    assert w.team.qa["verdict"] == "FAIL" and "QA did not pass" in w.team.note
    # It was asked once to fix what it found; the first report is kept.
    assert w.team.qa["round"] == 1 and w.team.qa["earlier"]["verdict"] == "FAIL"
    assert len(w.prompts["integration"]) == 2 and "QA found problems" in w.prompts["integration"][1]


def test_qa_fix_round(repo: Path, monkeypatch):
    w = World(repo, monkeypatch, [{"key": "api", "owns": ["app/"]}], review=False, qa_command="make test")

    def integration(wt: Path, prompt: str):
        if "QA found problems" in prompt:
            write(wt, "app/fixed.py", "ok\n")  # left uncommitted: committed for it as QA fixes
            return "Fixed the import.\nQA: PASS", RunStatus.succeeded
        return "Looks fine.\nQA: PASS", RunStatus.succeeded

    async def run_command(sb, t, settings, command, **kw):  # passes once the fix is there
        ok = (w.worktree(w.team.integration_session_id) / "app" / "fixed.py").exists()
        return NS(exit_code=0 if ok else 2, stdout="ok" if ok else "ImportError: x", stderr="", refused="",
                  timed_out=False)  # fmt: skip

    @contextlib.asynccontextmanager
    async def no_db(*a, **k):
        yield None

    async def load_env(s, pid):
        return NS(values={}, mask=lambda x: x)

    monkeypatch.setattr(engine.ops, "run_command", run_command)
    monkeypatch.setattr(engine, "db_session", no_db)
    monkeypatch.setattr(engine.coding_env, "load", load_env)
    w.agents = {"api": coder({"app/a.py": "a\n"}), "integration": integration}
    w.until_done()
    assert w.team.status == "done" and w.team.qa["passed"] is True and w.team.qa["round"] == 1
    fix = w.prompts["integration"][1]
    assert "`make test` exited with code 2" in fix and "ImportError: x" in fix
    assert w.team.qa["earlier"]["command"]["exit_code"] == 2 and w.team.qa["earlier"]["verdict"] == "PASS"
    assert w.show("app/fixed.py") == "ok\n"
    qa_audits = [d for a, d in w.audits if a == "coding.team.qa"]
    assert [d["passed"] for d in qa_audits] == [False, True] and qa_audits[0]["fixing"] is True


def test_refused_qa_command_is_not_sent_back(repo: Path, monkeypatch):
    w = World(repo, monkeypatch, [{"key": "api", "owns": ["app/"]}], review=False, qa_command="curl x")

    async def run_command(sb, t, settings, command, **kw):
        return NS(exit_code=-1, stdout="", stderr="", refused="network is off", timed_out=False)

    @contextlib.asynccontextmanager
    async def no_db(*a, **k):
        yield None

    async def load_env(s, pid):
        return NS(values={}, mask=lambda x: x)

    monkeypatch.setattr(engine.ops, "run_command", run_command)
    monkeypatch.setattr(engine, "db_session", no_db)
    monkeypatch.setattr(engine.coding_env, "load", load_env)
    w.agents = {"api": coder({"app/a.py": "a\n"}), "integration": qa("PASS")}
    w.until_done()
    assert w.team.status == "needs_attention" and "round" not in w.team.qa
    assert len(w.prompts["integration"]) == 1


def test_waits_for_busy_agents_and_respects_parallel_limit(repo: Path, monkeypatch):
    w = World(
        repo, monkeypatch,
        [{"key": k, "owns": [f"{k}/"]} for k in ("a", "b", "c")],
        review=False, max_parallel=2,
    )  # fmt: skip
    w.agents = {k: coder({f"{k}/f.txt": k}) for k in ("a", "b", "c")} | {"integration": qa()}
    w.busy = {"a", "b"}
    w.step()
    w.step()
    assert [t.status for t in w.tasks] == ["running", "running", "pending"]
    w.busy = set()
    w.until_done()
    assert w.team.status == "done" and all(t.status == "merged" for t in w.tasks)


def test_no_changes_is_merged_without_review(repo: Path, monkeypatch):
    w = World(repo, monkeypatch, [{"key": "docs", "owns": ["docs/"]}])
    w.agents = {"docs": coder({}, "Nothing to change."), "integration": qa()}
    w.until_done()
    assert w.task("docs").status == "merged" and w.task("docs").review == {"skipped": "no changes"}
    assert w.reviews == []
    assert len(w.prompts["docs"]) == 2 and "Your branch has no changes" in w.prompts["docs"][1]  # asked once


def test_code_shown_instead_of_written_is_asked_for_again(repo: Path, monkeypatch):
    w = World(repo, monkeypatch, [{"key": "api", "owns": ["app/"]}], review=False)

    def api(wt: Path, prompt: str):
        if "Your branch has no changes" in prompt:
            write(wt, "app/add.py", "def add(a, b):\n    return a + b\n")
            return "Wrote app/add.py.", RunStatus.succeeded
        return "Here is the code:\n```python\ndef add(a, b): ...\n```", RunStatus.succeeded

    w.agents = {"api": api, "integration": qa()}
    w.until_done()
    assert w.task("api").status == "merged" and w.task("api").changed == ["app/add.py"]
    assert w.show("app/add.py").startswith("def add")


def test_dirty_integration_worktree_holds_merges(repo: Path, monkeypatch):
    w = World(repo, monkeypatch, [{"key": "api", "owns": ["app/"]}], review=False)
    w.agents = {"api": coder({"app/x.py": "x\n"}), "integration": qa()}
    w.step()
    write(w.worktree(w.team.integration_session_id), "app/main.py", "edited by hand\n")
    w.step()
    assert w.task("api").status == "approved" and w.team.note.startswith("Waiting: the integration session")
    git(w.worktree(w.team.integration_session_id), "checkout", "--", "app/main.py")
    w.until_done()
    assert w.team.status == "done" and w.team.note == ""


def test_halts_when_access_is_lost(repo: Path, monkeypatch):
    w = World(repo, monkeypatch, [{"key": "api", "owns": ["app/"]}])

    async def _load(uid, tid):
        raise engine.Halt("The person who started the team can no longer change the project.")

    monkeypatch.setattr(engine, "_load", _load)
    assert w.step() is True
    assert w.team.status == "failed" and "no longer change" in w.team.error


def _qa_world(repo: Path, monkeypatch, integration, ok):
    w = World(repo, monkeypatch, [{"key": "api", "owns": ["app/"]}], review=False, qa_command="make test")

    async def run_command(sb, t, settings, command, **kw):
        good = ok(w.worktree(w.team.integration_session_id))
        return NS(exit_code=0 if good else 2, stdout="ok" if good else "ImportError: x", stderr="", refused="",
                  timed_out=False)  # fmt: skip

    @contextlib.asynccontextmanager
    async def no_db(*a, **k):
        yield None

    async def load_env(s, pid):
        return NS(values={}, mask=lambda x: x)

    monkeypatch.setattr(engine.ops, "run_command", run_command)
    monkeypatch.setattr(engine, "db_session", no_db)
    monkeypatch.setattr(engine.coding_env, "load", load_env)
    w.agents = {"api": coder({"app/a.py": "a\n"}), "integration": integration}
    return w


def test_qa_run_that_stopped_is_checked_again_not_fixed(repo: Path, monkeypatch):
    def integration(wt: Path, prompt: str):
        if "stopped before it gave a verdict" in prompt:
            return "All good.\nQA: PASS", RunStatus.succeeded
        return "I ran out of", RunStatus.failed

    w = _qa_world(repo, monkeypatch, integration, lambda wt: True)
    w.until_done()
    assert w.team.status == "done" and w.team.qa["passed"] is True and w.team.qa["round"] == 1
    retry = w.prompts["integration"][1]
    assert "`make test` passed" in retry and "QA found problems" not in retry
    assert w.team.qa["earlier"]["run_status"] == "failed" and w.team.qa["earlier"]["verdict"] == "NONE"


def test_qa_fix_that_breaks_the_command_is_undone(repo: Path, monkeypatch):
    def integration(wt: Path, prompt: str):
        if "QA found problems" in prompt:
            write(wt, "app/broken.py", "x\n")  # "fixes" that break the tests
            return "Tidied up.\nQA: PASS", RunStatus.succeeded
        return "Missing docs.\nQA: FAIL", RunStatus.succeeded

    w = _qa_world(repo, monkeypatch, integration, lambda wt: not (wt / "app" / "broken.py").exists())
    w.until_done()
    assert "`make test` passed: keep it passing." in w.prompts["integration"][1]
    qa = w.team.qa
    assert qa["undone"]["exit_code"] == 2 and qa["command"]["exit_code"] == 0
    assert w.team.status == "done" and qa["passed"] is True  # the fix round's PASS, on the branch that passes
    assert "app/broken.py" not in git(w.repo, "ls-tree", "-r", "--name-only", w.team.branch)
    assert any(a == "coding.team.qa.undo" for a, _ in w.audits)


# ---------------------------------------------------------------------------- several attempts at one task


def test_attempts_run_at_once_and_the_chosen_one_is_merged(repo: Path, monkeypatch):
    w = World(repo, monkeypatch, [{"key": "api", "owns": ["app/"], "attempts": 2}], max_parallel=1)
    w.agents = {
        "api · 1": coder({"app/a.py": "first = 1\n"}, "Attempt one."),
        "api · 2": coder({"app/a.py": "second = 2\n"}, "Attempt two."),
        "integration": qa("PASS"),
    }
    w.chooser = lambda attempts: 2
    w.step()
    t = w.task("api")
    # Both attempts started at once, though the limit is 1: a task with more attempts runs when nothing else does.
    assert t.status == "running" and [c["status"] for c in t.candidates] == ["running", "running"]
    assert "2 agents try this task at once" in w.prompts["api · 1"][0]
    w.until_done()
    assert w.team.status == "done" and t.status == "merged"
    assert w.choices == [2]
    assert [c["status"] for c in t.candidates] == ["not_chosen", "chosen"]
    assert t.candidates[1]["reason"] == "It is better." and t.session_id == uuid.UUID(
        t.candidates[1]["session_id"]
    )
    assert w.show("app/a.py") == "second = 2\n"
    assert ("coding.team.attempt.chosen", {"task": "api", "attempt": 2, "of": 2}) in w.audits


def test_attempts_that_break_the_rules_are_dropped_without_asking(repo: Path, monkeypatch):
    w = World(repo, monkeypatch, [{"key": "api", "owns": ["app/"], "attempts": 3}], review=False)
    w.agents = {
        "api · 1": coder({"web/index.ts": "hacked\n"}),  # outside what the task owns
        "api · 2": lambda wt, p: ("Here is the code: ...", RunStatus.succeeded),  # changed nothing
        "api · 3": coder({"app/b.py": "b = 1\n"}),
        "integration": qa("PASS"),
    }
    w.until_done()
    t = w.task("api")
    assert w.choices == []  # one usable attempt: nothing to compare
    assert [c["status"] for c in t.candidates] == ["dropped", "dropped", "chosen"]
    assert "does not own: web/index.ts" in t.candidates[0]["reason"]
    assert t.candidates[1]["reason"] == "It changed nothing."
    assert w.show("app/b.py") == "b = 1\n" and w.show("web/index.ts") == "let x = 1\n"


def test_waits_for_every_attempt_and_retries_the_chooser(repo: Path, monkeypatch):
    w = World(repo, monkeypatch, [{"key": "api", "owns": ["app/"], "attempts": 2}], review=False)
    w.agents = {
        "api · 1": coder({"app/a.py": "a = 1\n"}),
        "api · 2": coder({"app/a.py": "a = 2\n"}),
        "integration": qa("PASS"),
    }
    w.busy.add("api · 2")
    w.step()
    w.step()
    assert w.choices == [] and [c["status"] for c in w.task("api").candidates] == ["running", "running"]
    w.busy.clear()
    calls = {"n": 0}

    def flaky(attempts):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("the model is down")
        return 1

    w.chooser = flaky
    w.step()  # the chooser failed: nothing chosen, the attempts' commits are kept
    assert [c["status"] for c in w.task("api").candidates] == ["done", "done"]
    w.until_done()
    assert w.show("app/a.py") == "a = 1\n" and calls["n"] == 2


def test_no_usable_attempt_carries_on_with_the_first(repo: Path, monkeypatch):
    w = World(repo, monkeypatch, [{"key": "api", "owns": ["app/"], "attempts": 2}], review=False)

    def first(wt: Path, prompt: str):
        if "do not own" in prompt:
            git(wt, "checkout", "HEAD~1", "--", "web/index.ts")
            write(wt, "app/a.py", "a = 1\n")
        else:
            write(wt, "web/index.ts", "hacked\n")
        return "Done.", RunStatus.succeeded

    w.agents = {
        "api · 1": first,
        "api · 2": lambda wt, p: ("boom", RunStatus.failed),
        "integration": qa("PASS"),
    }
    w.until_done()
    t = w.task("api")
    assert [c["status"] for c in t.candidates] == ["chosen", "dropped"]
    assert t.candidates[1]["reason"] == "Its turn failed."
    assert (
        t.status == "merged" and w.show("web/index.ts") == "let x = 1\n" and w.show("app/a.py") == "a = 1\n"
    )


# ---------------------------------------------------------------------------- models per role


def test_models_per_role(repo: Path, monkeypatch):
    w = World(
        repo, monkeypatch,
        [{"key": "api", "owns": ["app/"]}, {"key": "ui", "owns": ["web/"], "role": "frontend"}],
        models={"backend": "11111111-1111-1111-1111-111111111111", "reviewer": "local-or-id",
                "integration": "local"},
    )  # fmt: skip
    w.agents = {
        "api": coder({"app/a.py": "a = 1\n"}),
        "ui": coder({"web/b.ts": "b\n"}),
        "integration": qa("PASS"),
    }
    w.until_done()
    assert sorted(w.models_used) == [("api", "backend"), ("integration", "integration")]  # frontend: default
    assert w.reviewer_model == "local-or-id"


# ---------------------------------------------------------------------------- what the summary claims


def test_a_summary_that_claims_missing_work_is_sent_back_with_the_files(repo: Path, monkeypatch):
    w = World(repo, monkeypatch, [{"key": "api", "owns": ["app/"]}])

    def api(wt: Path, prompt: str):
        if "does not match your branch" in prompt:
            write(wt, "app/mathutil.py", "def add(a, b):\n    return a + b\n")
            return "Now `add` is really in app/mathutil.py.", RunStatus.succeeded
        write(wt, "app/mathutil.py", "def dummy():\n    return 0\n")
        return "Created app/mathutil.py with `add(a, b)`.", RunStatus.succeeded

    w.agents = {"api": api, "integration": qa("PASS")}
    w.until_done()
    t = w.task("api")
    assert t.status == "merged" and t.rounds == 1 and t.review["claims"] == {"paths": [], "names": ["add"]}
    sent = w.prompts["api"][1]
    assert "add" in sent and "def dummy()" in sent  # it saw what the file really holds
    assert w.reviews == ["api"]  # reviewed once, after the fix
    assert "def add" in w.show("app/mathutil.py")


def test_claims_are_checked_once(repo: Path, monkeypatch):
    w = World(repo, monkeypatch, [{"key": "api", "owns": ["app/"]}], review=False)
    w.agents = {
        "api": coder({"app/a.py": "x = 1\n"}, "Wrote `helper` in app/b.py."),
        "integration": qa("PASS"),
    }
    w.until_done()
    t = w.task("api")
    assert t.status == "merged" and t.rounds == 1 and len(w.prompts["api"]) == 2
    assert t.review["claims"] == {"paths": ["app/b.py"], "names": ["helper"]}


def test_review_fix_shows_the_files(repo: Path, monkeypatch):
    w = World(repo, monkeypatch, [{"key": "api", "owns": ["app/"]}])
    w.agents = {"api": coder({"app/a.py": "x = 1\n"}), "integration": qa("PASS")}
    calls = {"n": 0}

    def reviewer(key, diff):
        calls["n"] += 1
        return (calls["n"] > 1, "Use a constant.")

    w.reviewer = reviewer
    w.until_done()
    assert "app/a.py, as it is now on your branch" in w.prompts["api"][1] and "x = 1" in w.prompts["api"][1]
