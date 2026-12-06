# SPDX-License-Identifier: AGPL-3.0-or-later
"""Project operations shared by the IDE endpoints and the coding agent's tools.

Access control happens before these are called: the caller loads the project row inside `db_session(user)`
(row-level security hides other workspaces' projects) and checks the user's role. Everything here runs in the
project's sandbox through sandboxd.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from virelo.services.sandbox import SandboxClient, SandboxError, Target, check_command, shell_argv

MAX_EDITOR_WRITE = 4 * 1024 * 1024
TEMPLATES: list[dict[str, str]] = [
    {"name": "python", "title": "Python", "about": "A small Python package with pytest."},
    {"name": "node", "title": "Node.js", "about": "A Node.js module with the built-in test runner."},
    {"name": "static-web", "title": "Static website", "about": "HTML, CSS and JavaScript."},
]
TEMPLATE_NAMES = {t["name"] for t in TEMPLATES}
BRANCH_RE = re.compile(r"^(?!-)(?!.*\.\.)(?!.*//)(?!.*@\{)[A-Za-z0-9._/-]{1,200}(?<!\.lock)(?<![/.])$")
# Never starting with "-": a start point like "--discard-changes" would be read by git as an option.
REF_RE = re.compile(r"^(?!-)(HEAD|[A-Za-z0-9._/-]{1,200}|[0-9a-f]{7,40})$")


def check_path(path: str, *, allow_root: bool = True) -> str:
    """Light validation before a path is handed to the in-sandbox helper (which does the real checks)."""
    p = (path or "").replace("\\", "/").strip()
    if "\x00" in p or len(p) > 1024:
        raise SandboxError("Invalid path.", code="bad_path", status=400)
    p = p.lstrip("/")
    p = p.removeprefix("workspace/")
    if not p and not allow_root:
        raise SandboxError("A file path is required.", code="bad_path", status=400)
    if any(seg == ".." for seg in p.split("/")):
        raise SandboxError("Path is outside the project.", code="bad_path", status=400)
    return p


def check_branch(name: str) -> str:
    if not BRANCH_RE.fullmatch(name or ""):
        raise SandboxError("Invalid branch name.", code="bad_branch", status=400)
    return name


# ---------------------------------------------------------------------------- files


async def tree(
    sb: SandboxClient, t: Target, path: str = "", depth: int = 3, limit: int = 5000
) -> dict[str, Any]:
    path = check_path(path)
    return await sb.vfs(t, "tree", f"--path={path}", f"--depth={max(1, min(depth, 12))}", f"--max={limit}")


async def read(sb: SandboxClient, t: Target, path: str, max_bytes: int = 2 * 1024 * 1024) -> dict[str, Any]:
    path = check_path(path, allow_root=False)
    return await sb.vfs(t, "read", f"--path={path}", f"--max-bytes={max_bytes}")


async def write(
    sb: SandboxClient,
    t: Target,
    path: str,
    content: bytes,
    *,
    expect_sha256: str = "",
    create_only: bool = False,
    limit: int = MAX_EDITOR_WRITE,
) -> dict[str, Any]:
    path = check_path(path, allow_root=False)
    if len(content) > limit:
        raise SandboxError(f"The file is larger than {limit // 1024} KB.", code="too_large", status=413)
    args = ["write", f"--path={path}", f"--size={len(content)}"]
    if expect_sha256:
        if not re.fullmatch(r"[0-9a-f]{64}", expect_sha256):
            raise SandboxError("Invalid checksum.", code="bad_request", status=400)
        args.append(f"--expect-sha256={expect_sha256}")
    if create_only:
        args.append("--create-only")
    return await sb.vfs(t, *args, stdin=content)


async def delete(sb: SandboxClient, t: Target, path: str, recursive: bool = False) -> dict[str, Any]:
    path = check_path(path, allow_root=False)
    return await sb.vfs(t, "rm", f"--path={path}", *(["--recursive"] if recursive else []))


async def mkdir(sb: SandboxClient, t: Target, path: str) -> dict[str, Any]:
    return await sb.vfs(t, "mkdir", f"--path={check_path(path, allow_root=False)}")


async def move(sb: SandboxClient, t: Target, src: str, dst: str) -> dict[str, Any]:
    return await sb.vfs(
        t, "mv", f"--src={check_path(src, allow_root=False)}", f"--dst={check_path(dst, allow_root=False)}"
    )


async def search(
    sb: SandboxClient,
    t: Target,
    query: str,
    *,
    path: str = "",
    regex: bool = False,
    ignore_case: bool = False,
    globs: list[str] | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    if not query or len(query) > 1000 or "\x00" in query:
        raise SandboxError("Invalid search.", code="bad_query", status=400)
    args = ["search", f"--query={query}", f"--path={check_path(path)}", f"--max={max(1, min(limit, 500))}"]
    if regex:
        args.append("--regex")
    if ignore_case:
        args.append("--ignore-case")
    for g in (globs or [])[:10]:
        if g and len(g) <= 200 and "\x00" not in g:
            args.append(f"--glob={g}")
    return await sb.vfs(t, *args, timeout_s=60)


# ---------------------------------------------------------------------------- code index

INDEX_TIMEOUT = 120  # the index answers from what it has when a large project needs longer to index


def _name(value: str, what: str = "name") -> str:
    v = (value or "").strip()
    if not v or len(v) > 200 or any(ord(c) < 32 for c in v):
        raise SandboxError(f"Invalid {what}.", code="bad_request", status=400)
    return v


async def index_update(sb: SandboxClient, t: Target, timeout_s: int = INDEX_TIMEOUT) -> dict[str, Any]:
    return await sb.repoindex(t, "update", timeout_s=timeout_s)


async def index_map(
    sb: SandboxClient,
    t: Target,
    *,
    path: str = "",
    focus: list[str] | None = None,
    max_chars: int = 8000,
    timeout_s: int = INDEX_TIMEOUT,
) -> dict[str, Any]:
    args = ["map", f"--max-chars={max(500, min(max_chars, 60_000))}"]
    if path:
        args.append(f"--path={check_path(path)}")
    for f in (focus or [])[:20]:
        args.append(f"--focus={check_path(f, allow_root=False)}")
    return await sb.repoindex(t, *args, timeout_s=timeout_s)


async def index_symbol(
    sb: SandboxClient,
    t: Target,
    name: str,
    *,
    kind: str = "",
    limit: int = 50,
    timeout_s: int = INDEX_TIMEOUT,
) -> dict[str, Any]:
    args = ["symbol", f"--name={_name(name)}", f"--max={max(1, min(limit, 500))}"]
    if kind:
        args.append(f"--kind={_name(kind, 'kind')}")
    return await sb.repoindex(t, *args, timeout_s=timeout_s)


async def index_refs(
    sb: SandboxClient, t: Target, name: str, *, limit: int = 200, timeout_s: int = INDEX_TIMEOUT
) -> dict[str, Any]:
    args = ["refs", f"--name={_name(name)}", f"--max={max(1, min(limit, 2000))}"]
    return await sb.repoindex(t, *args, timeout_s=timeout_s)


async def index_deps(
    sb: SandboxClient, t: Target, path: str, timeout_s: int = INDEX_TIMEOUT
) -> dict[str, Any]:
    return await sb.repoindex(t, "deps", f"--path={check_path(path, allow_root=False)}", timeout_s=timeout_s)


async def index_affected(
    sb: SandboxClient,
    t: Target,
    *,
    paths: list[str] | None = None,
    base: str = "HEAD",
    depth: int = 3,
    timeout_s: int = INDEX_TIMEOUT,
) -> dict[str, Any]:
    if not REF_RE.fullmatch(base or ""):
        raise SandboxError("Invalid base revision.", code="bad_ref", status=400)
    args = ["affected", f"--base={base}", f"--depth={max(1, min(depth, 10))}"]
    for p in (paths or [])[:200]:
        args.append(f"--path={check_path(p, allow_root=False)}")
    return await sb.repoindex(t, *args, timeout_s=timeout_s)


async def index_tests(
    sb: SandboxClient, t: Target, path: str, timeout_s: int = INDEX_TIMEOUT
) -> dict[str, Any]:
    return await sb.repoindex(t, "tests", f"--path={check_path(path, allow_root=False)}", timeout_s=timeout_s)


async def index_dupes(
    sb: SandboxClient, t: Target, *, min_lines: int = 6, limit: int = 50, timeout_s: int = INDEX_TIMEOUT
) -> dict[str, Any]:
    args = ["dupes", f"--min-lines={max(3, min(min_lines, 500))}", f"--max={max(1, min(limit, 500))}"]
    return await sb.repoindex(t, *args, timeout_s=timeout_s)


async def index_architecture(
    sb: SandboxClient, t: Target, *, depth: int = 2, timeout_s: int = INDEX_TIMEOUT
) -> dict[str, Any]:
    return await sb.repoindex(t, "architecture", f"--depth={max(1, min(depth, 4))}", timeout_s=timeout_s)


async def index_search(
    sb: SandboxClient, t: Target, query: str, *, limit: int = 30, timeout_s: int = INDEX_TIMEOUT
) -> dict[str, Any]:
    args = ["search", f"--query={_name(query, 'search')}", f"--max={max(1, min(limit, 200))}"]
    return await sb.repoindex(t, *args, timeout_s=timeout_s)


async def apply_patch(sb: SandboxClient, t: Target, patch: str, check: bool = False) -> dict[str, Any]:
    data = patch.encode()
    if not data.strip():
        raise SandboxError("The patch is empty.", code="bad_patch", status=400)
    if len(data) > 1024 * 1024:
        raise SandboxError("The patch is larger than 1 MB.", code="too_large", status=413)
    return await sb.vfs(t, "apply-patch", f"--size={len(data)}", *(["--check"] if check else []), stdin=data)


# ---------------------------------------------------------------------------- commands


@dataclass
class CommandResult:
    exit_code: int
    stdout: str
    stderr: str
    truncated: bool = False
    timed_out: bool = False
    duration_s: float = 0.0
    killed: str = ""
    refused: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def public(self) -> dict[str, Any]:
        return {
            "exit_code": self.exit_code,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "truncated": self.truncated,
            "timed_out": self.timed_out,
            "duration_s": self.duration_s,
            "killed": self.killed,
        }


async def run_command(
    sb: SandboxClient,
    t: Target,
    settings: dict[str, Any] | None,
    command: str,
    *,
    timeout_s: int = 120,
    max_output: int = 256 * 1024,
    env: dict[str, str] | None = None,
    mask: Callable[[str], str] | None = None,
) -> CommandResult:
    """Run a command in the project sandbox, after the project's command policy allows it. `env` adds the
    project's variables; `mask` hides secret values in the output."""
    command = command.strip()
    if not command or len(command) > 10_000 or "\x00" in command:
        return CommandResult(-1, "", "", refused="Invalid command.")
    refusal = check_command(settings, command)
    if refusal:
        return CommandResult(-1, "", "", refused=refusal)
    res = await sb.exec(t, shell_argv(settings, command), timeout_s=timeout_s, max_output=max_output, env=env)
    hide = mask or (lambda x: x)
    return CommandResult(
        exit_code=int(res.get("exit_code", -1)),
        stdout=hide(res.get("stdout", "")),
        stderr=hide(res.get("stderr", "")),
        truncated=bool(res.get("truncated")),
        timed_out=bool(res.get("timed_out")),
        duration_s=float(res.get("duration_s") or 0),
        killed=str(res.get("killed") or ""),
    )


# ---------------------------------------------------------------------------- git (inside the sandbox)


def _git_err(res: dict[str, Any], what: str) -> SandboxError:
    msg = (res.get("stderr") or res.get("stdout") or "").strip()
    if "not a git repository" in msg:
        return SandboxError("This project is not a git repository.", code="not_git", status=409)
    return SandboxError(
        f"{what} failed: {msg[-800:] or 'exit code ' + str(res.get('exit_code'))}", status=400
    )


def parse_status(raw: str) -> dict[str, Any]:
    """Parse `git status --porcelain=v1 --branch -z`."""
    branch, upstream, ahead, behind = "", "", 0, 0
    files: list[dict[str, str]] = []
    entries = raw.split("\x00")
    i = 0
    while i < len(entries):
        e = entries[i]
        i += 1
        if not e:
            continue
        if e.startswith("## "):
            head = e[3:]
            m = re.match(
                r"^(?:No commits yet on |Initial commit on )?(.+?)(?:\.\.\.(\S+))?(?: \[(.+)\])?$", head
            )
            if m:
                branch, upstream = m.group(1), m.group(2) or ""
                for part in (m.group(3) or "").split(", "):
                    if part.startswith("ahead "):
                        ahead = int(part[6:] or 0)
                    elif part.startswith("behind "):
                        behind = int(part[7:] or 0)
            continue
        if len(e) < 4:
            continue
        x, y, path = e[0], e[1], e[3:]
        item = {"path": path, "index": x, "worktree": y}
        if x in "RC" and i < len(entries):
            item["from"] = entries[i]
            i += 1
        files.append(item)
    return {"branch": branch, "upstream": upstream, "ahead": ahead, "behind": behind, "files": files}


async def git_status(sb: SandboxClient, t: Target) -> dict[str, Any]:
    res = await sb.git(t, "status", "--porcelain=v1", "--branch", "-z", "--untracked-files=all")
    if res.get("exit_code") != 0:
        err = _git_err(res, "git status")
        if err.code == "not_git":
            return {"is_repo": False, "branch": "", "upstream": "", "ahead": 0, "behind": 0, "files": []}
        raise err
    return {"is_repo": True, **parse_status(res.get("stdout", ""))}


async def git_diff(
    sb: SandboxClient, t: Target, path: str = "", staged: bool = False, max_output: int = 512 * 1024
) -> dict[str, Any]:
    args = ["diff", "--no-color", "--no-ext-diff", "--no-textconv"]
    if staged:
        args.append("--cached")
    if path:
        args += ["--", check_path(path, allow_root=False)]
    res = await sb.exec(t, ["git", *args], max_output=max_output)
    if res.get("exit_code") != 0:
        raise _git_err(res, "git diff")
    return {"diff": res.get("stdout", ""), "truncated": bool(res.get("truncated"))}


async def git_show(sb: SandboxClient, t: Target, path: str, ref: str = "HEAD") -> dict[str, Any]:
    """A file's content at a commit (the left side of the IDE's diff view). Missing files give exists=False."""
    path = check_path(path, allow_root=False)
    if not REF_RE.fullmatch(ref):
        raise SandboxError("Invalid revision.", code="bad_ref", status=400)
    res = await sb.exec(t, ["git", "cat-file", "blob", f"{ref}:{path}"], max_output=2 * 1024 * 1024)
    if res.get("exit_code") != 0:
        return {"path": path, "ref": ref, "exists": False, "content": ""}
    return {
        "path": path,
        "ref": ref,
        "exists": True,
        "content": res.get("stdout", ""),
        "truncated": res.get("truncated"),
    }


async def git_log(sb: SandboxClient, t: Target, limit: int = 30) -> list[dict[str, Any]]:
    fmt = "%H%x1f%an%x1f%ae%x1f%aI%x1f%s%x1e"
    res = await sb.git(t, "log", f"--format={fmt}", f"-n{max(1, min(limit, 200))}")
    if res.get("exit_code") != 0:
        msg = (res.get("stderr") or "").lower()
        if "does not have any commits" in msg or "bad default revision" in msg:
            return []
        raise _git_err(res, "git log")
    out = []
    for rec in (res.get("stdout") or "").split("\x1e"):
        parts = rec.strip("\n").split("\x1f")
        if len(parts) == 5:
            out.append(
                {
                    "sha": parts[0],
                    "author": parts[1],
                    "email": parts[2],
                    "date": parts[3],
                    "subject": parts[4],
                }
            )
    return out


async def git_branches(sb: SandboxClient, t: Target) -> dict[str, Any]:
    res = await sb.git(t, "branch", "--format=%(HEAD)%(refname:short)")
    if res.get("exit_code") != 0:
        raise _git_err(res, "git branch")
    current, names = "", []
    for line in (res.get("stdout") or "").split("\n"):
        if not line:
            continue
        name = line[1:]
        names.append(name)
        if line[0] == "*":
            current = name
    if not current:
        head = await sb.git(t, "symbolic-ref", "--short", "-q", "HEAD")
        current = (head.get("stdout") or "").strip()
    return {"current": current, "branches": names}


async def git_commit(
    sb: SandboxClient, t: Target, message: str, identity: dict[str, str], paths: list[str] | None = None
) -> dict[str, Any]:
    message = message.strip()
    if not message or len(message) > 5000 or "\x00" in message:
        raise SandboxError("A commit message is required.", code="bad_message", status=400)
    add = ["add", "-A", "--", *[check_path(p, allow_root=False) for p in paths]] if paths else ["add", "-A"]
    res = await sb.git(t, *add)
    if res.get("exit_code") != 0:
        raise _git_err(res, "git add")
    res = await sb.git(t, "commit", "-q", "-m", message, env=identity)
    if res.get("exit_code") != 0:
        text = (res.get("stdout") or "") + (res.get("stderr") or "")
        if "nothing to commit" in text or "no changes added" in text:
            raise SandboxError("There is nothing to commit.", code="nothing_to_commit", status=409)
        raise _git_err(res, "git commit")
    head = await sb.git(t, "log", "-1", "--format=%H%x1f%s")
    sha, _, subject = (head.get("stdout") or "").strip().partition("\x1f")
    return {"sha": sha, "subject": subject}


async def git_branch(
    sb: SandboxClient, t: Target, name: str, *, checkout: bool = True, start: str | None = None
) -> dict[str, Any]:
    check_branch(name)
    if start and not REF_RE.fullmatch(start):
        raise SandboxError("Invalid start point.", code="bad_ref", status=400)
    args = ["switch", "-c", name] if checkout else ["branch", name]
    if start:
        args.append(start)
    res = await sb.git(t, *args)
    if res.get("exit_code") != 0:
        raise _git_err(res, "Creating the branch")
    return {"branch": name, "checked_out": checkout}


async def git_checkout(sb: SandboxClient, t: Target, name: str) -> dict[str, Any]:
    check_branch(name)
    res = await sb.git(t, "switch", name)
    if res.get("exit_code") != 0:
        raise _git_err(res, "Switching branch")
    return {"branch": name}
