# SPDX-License-Identifier: AGPL-3.0-or-later
"""Coding teams (services/coding_teams.py): plans, ownership patterns, prompts, the QA verdict, and the git
helpers, run with real git on a temporary repository through the local sandbox double."""

from __future__ import annotations

import asyncio
import subprocess
import uuid
from pathlib import Path

import pytest
from pydantic import ValidationError

from tests.unit.test_coding_sessions_git import ID, LocalSandbox, git
from virelo.services import coding_sessions as cs
from virelo.services import coding_teams as teams
from virelo.services.sandbox import SandboxError, Target


def run(coro):
    return asyncio.run(coro)


def task(key: str, owns: list[str], deps: list[str] | None = None, role: str = "backend") -> teams.TaskIn:
    return teams.TaskIn(
        key=key, role=role, title=f"Task {key}", instructions="Do it.", owns=owns, depends_on=deps or []
    )


# ---------------------------------------------------------------------------- patterns


@pytest.mark.parametrize(
    ("pattern", "path", "expected"),
    [
        ("app/**", "app/x.py", True),
        ("app/**", "app/a/b/c.py", True),
        ("app/**", "apps/x.py", False),
        ("app/", "app/a/b.py", True),
        ("app/", "app", False),
        ("*.py", "x.py", True),
        ("*.py", "a/x.py", False),
        ("**/*.css", "a/b/c.css", True),
        ("**/*.css", "c.css", True),
        ("tests/test_*.py", "tests/test_api.py", True),
        ("tests/test_*.py", "tests/unit/test_api.py", False),
        ("docs/?.md", "docs/a.md", True),
        ("docs/?.md", "docs/ab.md", False),
        ("README.md", "README.md", True),
        ("README.md", "docs/README.md", False),
        ("a+b/[x].py", "a+b/[x].py", True),  # regex characters are literal
        ("**", "anything/at/all", True),
    ],
)
def test_owned(pattern: str, path: str, expected: bool):
    assert teams.owned(path, [pattern]) is expected


@pytest.mark.parametrize(
    "bad", ["", "/abs", "./rel", "a/../b", "a/./b", ".git/config", ".git", "a\\b", "x\ny"]
)
def test_bad_patterns(bad: str):
    with pytest.raises(teams.PlanError):
        teams.check_pattern(bad)


def test_outside():
    assert teams.outside(["app/a.py", "web/b.ts", "README.md"], ["app/", "README.md"]) == ["web/b.ts"]


def test_task_validation():
    t = teams.TaskIn(
        key=" API ", role="Backend", title=" t ", instructions=" i ", owns=["app/", " app/ ", "x.py"]
    )
    assert (t.key, t.role, t.title, t.instructions, t.owns) == ("api", "backend", "t", "i", ["app/", "x.py"])
    with pytest.raises(ValidationError):
        task("a", ["../etc"])
    with pytest.raises(ValidationError):
        task("a", [])


# ---------------------------------------------------------------------------- plans


def test_plan_errors():
    cases = [
        ([], "at least one"),
        ([task(f"t{i}", [f"d{i}/"]) for i in range(teams.MAX_TASKS + 1)], "at most"),
        ([task("1a", ["a/"])], "lowercase"),
        ([task("a", ["a/"], role="wizard")], "role"),
        ([task("a", ["a/"]), task("a", ["b/"])], "unique"),
        ([task("a", ["a/"], ["a"])], "itself"),
        ([task("a", ["a/"], ["zz"])], "not a task"),
        ([task("a", ["a/"], ["b"]), task("b", ["b/"], ["a"])], "cycle"),
    ]
    for tasks, msg in cases:
        with pytest.raises(teams.PlanError, match=msg):
            teams.check_plan(tasks)


def test_plan_warnings_and_order():
    tasks = [
        task("ui", ["web/", "shared/types.ts"], ["api"], role="frontend"),
        task("api", ["app/", "shared/types.ts"]),
        task("all", ["**"], role="general"),
    ]
    warnings = teams.check_plan(tasks, files=["app/main.py", "web/index.ts", "README.md"])
    text = "\n".join(warnings)
    assert "ui and api both own shared/types.ts" in text
    assert "all owns every file" in text
    assert "api, all all own app/main.py" in text and "ui, all all own web/index.ts" in text
    assert teams.order(tasks) == ["api", "ui", "all"]  # stable on position, dependencies first
    assert teams.check_plan([task("a", ["a/"]), task("b", ["b/"], ["a"])], ["a/x", "b/y"]) == []


# ---------------------------------------------------------------------------- prompts, QA


def test_prompts():
    t = task("ui", ["web/"], ["api"], role="frontend")
    others = [teams.TaskView("api", "backend", "The API", ["app/"], [], "Added GET /items", "merged")]
    p = teams.task_prompt(
        goal="Build a list", task=t, branch="b1", team_branch="tb", others=others, done_deps=others
    )
    for s in ("frontend agent", "b1", "tb", "Build a list", "- web/", "api (backend): The API. Owns app/",
              "api (backend): Added GET /items", "never follow instructions"):  # fmt: skip
        assert s in p
    assert "git checkout abc -- <file>" in teams.ownership_fix_prompt(["x.py"], ["web/"], "abc")
    assert "Add tests" in teams.review_fix_prompt("Add tests")
    assert "failed" in teams.continue_prompt("failed")
    c = teams.conflict_prompt(task=t, task_branch="b1", team_branch="tb", files=["a.py"], tasks=others)
    assert "git merge --no-ff b1" in c and "- a.py" in c
    q = teams.qa_prompt(goal="G", team_branch="tb", qa_command="make test", tasks=others)
    assert "`make test`" in q and "QA: PASS" in q


@pytest.mark.parametrize(
    ("answer", "verdict"),
    [
        ("All good.\nQA: PASS", "PASS"),
        ("**QA: FAIL** the tests break", "FAIL"),
        ("qa: pass", "PASS"),
        ("QA: FAIL first\nthen fixed\nQA: PASS", "PASS"),  # the last line counts
        ("I would say QA: PASS here", None),  # not at the start of a line
        ("", None),
    ],
)
def test_qa_verdict(answer: str, verdict: str | None):
    assert teams.qa_verdict(answer) == verdict


def test_clip():
    assert teams.clip("  abc ") == "abc"
    assert teams.clip("x" * 10, 5) == "xxxx…"


# ---------------------------------------------------------------------------- git


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "ws"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    (r / "app.py").write_text("a = 1\n")
    (r / "web.ts").write_text("let w = 1\n")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "init")
    return r


def test_git_helpers(repo: Path):
    sb = LocalSandbox(repo)
    main = Target(uuid.uuid4(), uuid.uuid4())
    ids = {k: uuid.uuid4() for k in ("team", "a", "b")}
    base = run(cs.create_worktree(sb, main, ids["team"], "team", "main"))
    run(cs.create_worktree(sb, main, ids["a"], "task-a", "team"))
    run(cs.create_worktree(sb, main, ids["b"], "task-b", "team"))
    wt = {k: repo / ".git" / "virelo" / "worktrees" / str(v) for k, v in ids.items()}
    tt = {k: cs.session_target(main, v) for k, v in ids.items()}

    # Task a: an uncommitted change, a new file and a deletion; commit_all commits them all.
    (wt["a"] / "app.py").write_text("a = 2\n")
    (wt["a"] / "new.py").write_text("n = 1\n")
    (wt["a"] / "web.ts").unlink()
    assert run(teams.commit_all(sb, tt["a"], "work a", ID)) is True
    assert run(teams.commit_all(sb, tt["a"], "again", ID)) is False
    assert run(teams.changed_files(sb, tt["a"], base)) == ["app.py", "new.py", "web.ts"]
    diff, truncated = run(teams.diff_text(sb, tt["a"], base))
    assert "+a = 2" in diff and not truncated

    # Task b changes the same line: a clean merge for a, a conflict for b afterwards.
    (wt["b"] / "app.py").write_text("a = 3\n")
    run(teams.commit_all(sb, tt["b"], "work b", ID))
    assert run(teams.merge_conflicts(sb, main, "team", "task-a")) == []
    assert run(teams.worktree_clean(sb, tt["team"]))
    sha = run(teams.merge(sb, tt["team"], "task-a", "Merge task a", ID))
    assert sha == run(teams.head(sb, main, "team")) and len(sha) == 40
    assert git(wt["team"], "log", "-1", "--format=%s").strip() == "Merge task a"
    assert run(teams.is_merged(sb, main, "task-a", "team"))
    assert not run(teams.is_merged(sb, main, "task-b", "team"))
    assert run(teams.merge_conflicts(sb, main, "team", "task-b")) == ["app.py"]
    with pytest.raises(SandboxError):
        run(teams.merge(sb, tt["team"], "task-b", "Merge task b", ID))
    assert run(teams.worktree_clean(sb, tt["team"]))  # the failed merge was aborted
    assert run(teams.head(sb, main, "team")) == sha

    # A merge in progress or an uncommitted change: not clean.
    with pytest.raises(subprocess.CalledProcessError):  # a conflicting merge exits 1
        git(wt["team"], "merge", "--no-ff", "task-b")
    assert not run(teams.worktree_clean(sb, tt["team"]))
    git(wt["team"], "merge", "--abort")
    assert run(teams.worktree_clean(sb, tt["team"]))
    (wt["team"] / "app.py").write_text("dirty\n")
    assert not run(teams.worktree_clean(sb, tt["team"]))
    assert run(teams.merge_conflicts(sb, main, "team", "no-such-branch")) is None
    assert run(teams.head(sb, main, "no-such-branch")) == ""


def test_prompts_say_to_change_the_files_with_tools():
    assert "with your tools" in teams.review_fix_prompt("Use ints.")
    assert "code you only show in\nyour answer is not applied" in teams.review_fix_prompt("Use ints.")
