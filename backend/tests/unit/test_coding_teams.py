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


def _team_branch(repo: Path, sb, main, files: dict[str, str]) -> None:
    sid = uuid.uuid4()
    run(cs.create_worktree(sb, main, sid, "team", "main"))
    wt = repo / ".git" / "virelo" / "worktrees" / str(sid)
    for k, v in files.items():
        (wt / k).write_text(v)
    run(teams.commit_all(sb, cs.session_target(main, sid), "team work", ID))


def test_merge_into_the_checked_out_branch(repo: Path):
    sb, main = LocalSandbox(repo), Target(uuid.uuid4(), uuid.uuid4())
    _team_branch(repo, sb, main, {"app.py": "a = 9\n"})
    (repo / "notes.txt").write_text("mine, untracked\n")  # untracked files are fine
    sha = run(
        teams.merge_into(
            sb, main, branch="team", into="main", strategy="merge", message="Merge team", identity=ID
        )
    )
    assert git(repo, "rev-parse", "HEAD").strip() == sha
    assert (repo / "app.py").read_text() == "a = 9\n" and (repo / "notes.txt").exists()
    assert (
        git(repo, "log", "-1", "--format=%s %P").split()[0] == "Merge"
        and len(git(repo, "log", "-1", "--format=%P").split()) == 2
    )
    with pytest.raises(SandboxError) as e:  # nothing left to merge
        run(
            teams.merge_into(sb, main, branch="team", into="main", strategy="merge", message="x", identity=ID)
        )
    assert e.value.code == "merged"


def test_merge_into_refuses_uncommitted_changes_and_conflicts(repo: Path):
    sb, main = LocalSandbox(repo), Target(uuid.uuid4(), uuid.uuid4())
    _team_branch(repo, sb, main, {"app.py": "a = 9\n"})
    before = git(repo, "rev-parse", "HEAD").strip()
    (repo / "web.ts").write_text("my edit\n")
    with pytest.raises(SandboxError) as e:
        run(
            teams.merge_into(
                sb, main, branch="team", into="main", strategy="squash", message="x", identity=ID
            )
        )
    assert e.value.code == "dirty" and (repo / "web.ts").read_text() == "my edit\n"
    git(repo, "checkout", "--", "web.ts")
    (repo / "app.py").write_text("a = 5\n")
    git(repo, "commit", "-qam", "mine")
    with pytest.raises(SandboxError) as e:
        run(
            teams.merge_into(sb, main, branch="team", into="main", strategy="merge", message="x", identity=ID)
        )
    assert e.value.code == "conflict" and "app.py" in e.value.message
    assert git(repo, "rev-parse", "HEAD~1").strip() == before and (repo / "app.py").read_text() == "a = 5\n"


def test_squash_into_a_branch_that_is_not_checked_out(repo: Path):
    sb, main = LocalSandbox(repo), Target(uuid.uuid4(), uuid.uuid4())
    git(repo, "branch", "release")
    _team_branch(repo, sb, main, {"app.py": "a = 9\n", "web.ts": "let w = 2\n"})
    (repo / "web.ts").write_text("uncommitted on main\n")  # the checkout is not touched
    head = git(repo, "rev-parse", "HEAD").strip()
    sha = run(
        teams.merge_into(
            sb, main, branch="team", into="release", strategy="squash", message="Team: done", identity=ID
        )
    )
    assert git(repo, "rev-parse", "release").strip() == sha and git(repo, "rev-parse", "HEAD").strip() == head
    assert git(repo, "log", "-1", "--format=%P", "release").split() == [head]  # one parent: squashed
    assert (
        git(repo, "show", "release:app.py") == "a = 9\n"
        and (repo / "web.ts").read_text() == "uncommitted on main\n"
    )
    with pytest.raises(SandboxError):
        run(
            teams.merge_into(sb, main, branch="team", into="nope", strategy="merge", message="x", identity=ID)
        )
    with pytest.raises(SandboxError):
        run(
            teams.merge_into(
                sb, main, branch="team", into="release", strategy="rebase", message="x", identity=ID
            )
        )


def test_attempts_field():
    t = task("api", ["app/"])
    assert t.attempts == 1
    with pytest.raises(ValidationError):
        teams.TaskIn(key="a", role="backend", title="t", instructions="i", owns=["a/"], attempts=4)
    assert "agents try this task at once" not in teams.task_prompt(
        goal="g", task=t, branch="b", team_branch="tb", others=[], done_deps=[]
    )


def test_claim_gaps():
    owns = ["app/", "tests/test_mathutil.py"]
    summary = (
        "Created `app/mathutil.py` with `add(a: int, b: int) -> int` and `def sub`, and tests/test_mathutil.py. "
        "Ran `python3 -m pytest -q`; uses `pytest`. See docs/README.md and https://example.org/x.html."
    )
    assert teams.claimed(summary, owns) == (["app/mathutil.py", "tests/test_mathutil.py"], ["add", "sub"])
    diff = "+++ b/app/mathutil.py\n+def dummy():\n+    return 0\n"
    gaps = teams.claim_gaps(summary, owns, ["app/mathutil.py"], diff)
    assert gaps == {"paths": ["tests/test_mathutil.py"], "names": ["add", "sub"]}
    good = "+def add(a, b):\n+    return a + b\n+def sub(a, b): ...\n"
    assert teams.claim_gaps(summary, owns, ["app/mathutil.py", "tests/test_mathutil.py"], good) == {
        "paths": [],
        "names": [],
    }
    # a diff cut short: names are not checked
    assert teams.claim_gaps(summary, owns, ["app/mathutil.py", "tests/test_mathutil.py"], None)["names"] == []
    prompt = teams.claims_prompt(
        gaps, {"app/mathutil.py": "def dummy():\n    return 0\n", "tests/test_mathutil.py": None}
    )
    assert "tests/test_mathutil.py" in prompt and "add, sub" in prompt and "def dummy()" in prompt
    assert "does not exist on your branch" in prompt and "with your tools" in prompt


def test_read_files(repo: Path):
    sb, main = LocalSandbox(repo), Target(uuid.uuid4(), uuid.uuid4())
    sid = uuid.uuid4()
    run(cs.create_worktree(sb, main, sid, "t", "main"))
    tt = cs.session_target(main, sid)
    (repo / ".git" / "virelo" / "worktrees" / str(sid) / "big.txt").write_text("x" * 5000)
    run(teams.commit_all(sb, tt, "big", ID))
    files = run(teams.read_files(sb, tt, ["app.py", "missing.py", "big.txt"]))
    assert files["app.py"] == "a = 1\n" and files["missing.py"] is None
    assert files["big.txt"].endswith("… (cut short)") and len(files["big.txt"]) < 3100
