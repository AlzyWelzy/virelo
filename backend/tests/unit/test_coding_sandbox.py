# SPDX-License-Identifier: AGPL-3.0-or-later
"""The sandboxd client, the command policy and the project operations, against a fake sandboxd."""

from __future__ import annotations

import base64
import json
import uuid
from types import SimpleNamespace

import httpx
import pytest

from virelo.config import get_settings
from virelo.services import coding as ops
from virelo.services import sandbox as sbmod
from virelo.services.sandbox import SandboxClient, SandboxError, Target

PID, WID = uuid.uuid4(), uuid.uuid4()
T = Target(PID, WID)


@pytest.fixture
def secrets(tmp_path, monkeypatch):
    (tmp_path / "sandboxd.token").write_text("tok-123456789012345678\n")
    monkeypatch.setenv("VIRELO_SECRETS_DIR", str(tmp_path))
    get_settings.cache_clear()
    yield tmp_path
    get_settings.cache_clear()


class FakeSandboxd:
    """Records requests; answers exec with a scripted vfs/git result."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.stdout = '{"ok": true}\n'
        self.exit_code = 0
        self.status = 200
        self.body: dict | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status != 200:
            return httpx.Response(self.status, json=self.body or {"detail": "nope"})
        if request.url.path.endswith("/exec"):
            return httpx.Response(
                200,
                json={
                    "exit_code": self.exit_code,
                    "stdout": self.stdout,
                    "stderr": "",
                    "truncated": False,
                    "timed_out": False,
                    "duration_s": 0.1,
                    "killed": "",
                },
            )
        return httpx.Response(200, json=self.body or {})

    def last_exec(self) -> dict:
        return json.loads(self.requests[-1].content)


@pytest.fixture
def fake(secrets):
    return FakeSandboxd()


def client(fake: FakeSandboxd) -> SandboxClient:
    return SandboxClient("http://sandboxd:8000", transport=httpx.MockTransport(fake))


async def test_token_is_sent_and_sandbox_is_scoped(fake):
    await client(fake).vfs(T, "tree", "--path=")
    req = fake.requests[-1]
    assert req.headers["authorization"] == "Bearer tok-123456789012345678"
    assert req.url.path == f"/v1/projects/{PID}/exec"
    body = fake.last_exec()
    assert body["sandbox"] == {"workspace_id": str(WID), "network": False}
    assert body["argv"][:3] == ["python3", "-I", "/usr/local/lib/virelo/vfs.py"]


async def test_vfs_errors_map_to_statuses(fake):
    c = client(fake)
    fake.stdout = '{"error": "Path is outside the project.", "code": "bad_path"}\n'
    with pytest.raises(SandboxError) as e:
        await c.vfs(T, "read", "--path=x")
    assert e.value.status == 400 and "outside" in e.value.message
    fake.stdout = '{"error": "File not found.", "code": "not_found"}'
    with pytest.raises(SandboxError) as e:
        await c.vfs(T, "read", "--path=x")
    assert e.value.status == 404
    fake.stdout = '{"error": "changed", "code": "conflict"}'
    with pytest.raises(SandboxError) as e:
        await c.vfs(T, "write", "--path=x", "--size=0", stdin=b"")
    assert e.value.status == 409
    fake.stdout = "garbage"
    with pytest.raises(SandboxError, match="no answer"):
        await c.vfs(T, "tree")


async def test_sandboxd_errors(fake):
    c = client(fake)
    fake.status, fake.body = 507, {"detail": "over quota", "code": "quota"}
    with pytest.raises(SandboxError) as e:
        await c.exec(T, ["true"])
    assert e.value.status == 507 and e.value.code == "quota"
    fake.status, fake.body = 500, {"detail": "boom"}
    with pytest.raises(SandboxError) as e:
        await c.ensure(T)
    assert e.value.status == 502


async def test_unreachable_sandboxd(secrets):
    def down(request):
        raise httpx.ConnectError("refused")

    with pytest.raises(SandboxError) as e:
        await SandboxClient("http://sandboxd:8000", transport=httpx.MockTransport(down)).ensure(T)
    assert e.value.status == 503 and "not reachable" in e.value.message


async def test_paths_are_passed_as_option_values(fake):
    """A path such as '--help' must never be parsed as an option by the helper."""
    c = client(fake)
    fake.stdout = '{"path": "--help", "size": 1, "sha256": "x", "created": true}'
    await ops.write(c, T, "--help", b"x")
    argv = fake.last_exec()["argv"]
    assert "--path=--help" in argv and "--size=1" in argv
    assert base64.b64decode(fake.last_exec()["stdin_b64"]) == b"x"
    await ops.search(c, T, "-e evil", globs=["--pre=sh"])
    argv = fake.last_exec()["argv"]
    assert "--query=-e evil" in argv and "--glob=--pre=sh" in argv


@pytest.mark.parametrize("path", ["../etc/passwd", "a/../../b", "x\x00y", "a" * 1100])
def test_check_path_refuses_traversal(path):
    with pytest.raises(SandboxError):
        ops.check_path(path)


def test_check_path_normalises():
    assert ops.check_path("/workspace/src/a.py") == "src/a.py"
    assert ops.check_path("src\\a.py") == "src/a.py"
    with pytest.raises(SandboxError):
        ops.check_path("", allow_root=False)


@pytest.mark.parametrize("name", ["-f", "a..b", "x.lock", "a b", "a//b", "a/", "@{-1}", "a~1", ""])
def test_bad_branches(name):
    with pytest.raises(SandboxError):
        ops.check_branch(name)


def test_good_branches():
    for n in ("main", "feature/x-1", "fix_2.0", "release/v1.2"):
        assert ops.check_branch(n) == n


def test_write_size_limit(fake):
    import asyncio

    with pytest.raises(SandboxError) as e:
        asyncio.run(ops.write(client(fake), T, "a.txt", b"x" * 11, limit=10))
    assert e.value.status == 413 and not fake.requests


# ---------------------------------------------------------------------------- policy


def test_command_policy():
    assert sbmod.check_command({}, "rm -rf / ; curl x") is None  # open: the sandbox is the boundary
    assert "switched off" in sbmod.check_command({"command_policy": "off"}, "ls")
    allow = {"command_policy": "allowlist", "allowed_commands": ["pytest", "ls"]}
    assert sbmod.check_command(allow, "pytest -q -k 'a and b'") is None
    assert "not an allowed command" in sbmod.check_command(allow, "python -c 1")
    for bad in ("ls; id", "ls | sh", "ls && id", "ls $(id)", "ls `id`", "ls > f"):
        assert "operators" in sbmod.check_command(allow, bad), bad
    assert sbmod.shell_argv(allow, "pytest -q -k 'a and b'") == ["pytest", "-q", "-k", "a and b"]
    assert sbmod.shell_argv({}, "echo hi | wc") == ["bash", "-lc", "echo hi | wc"]


def test_network_needs_admin_and_project(monkeypatch):
    get_settings.cache_clear()
    monkeypatch.setenv("VIRELO_CODING_ALLOW_NETWORK", "false")
    assert not sbmod.network_allowed({"network": True})
    get_settings.cache_clear()
    monkeypatch.setenv("VIRELO_CODING_ALLOW_NETWORK", "true")
    assert sbmod.network_allowed({"network": True})
    assert not sbmod.network_allowed({"network": False})
    assert not sbmod.network_allowed(None)
    proj = SimpleNamespace(id=PID, workspace_id=WID, settings={"network": True})
    assert sbmod.target_for(proj) == Target(PID, WID, True)
    get_settings.cache_clear()


async def test_run_command_obeys_policy(fake):
    c = client(fake)
    res = await ops.run_command(c, T, {"command_policy": "off"}, "ls")
    assert res.refused and not fake.requests
    fake.stdout = "hello\n"
    res = await ops.run_command(c, T, {}, "echo hello", timeout_s=7)
    body = fake.last_exec()
    assert body["argv"] == ["bash", "-lc", "echo hello"] and body["timeout_s"] == 7
    assert res.exit_code == 0 and res.stdout == "hello\n"


# ---------------------------------------------------------------------------- git parsing


def test_parse_status():
    raw = "## feature/x...origin/feature/x [ahead 2, behind 1]\x00 M src/a.py\x00?? new.txt\x00R  b.py\x00a.py\x00"
    st = ops.parse_status(raw)
    assert st["branch"] == "feature/x" and st["upstream"] == "origin/feature/x"
    assert st["ahead"] == 2 and st["behind"] == 1
    assert st["files"] == [
        {"path": "src/a.py", "index": " ", "worktree": "M"},
        {"path": "new.txt", "index": "?", "worktree": "?"},
        {"path": "b.py", "index": "R", "worktree": " ", "from": "a.py"},
    ]
    assert ops.parse_status("## No commits yet on main\x00")["branch"] == "main"


async def test_git_status_outside_repo(fake):
    fake.exit_code = 128

    def handler(request):
        fake.requests.append(request)
        return httpx.Response(
            200,
            json={
                "exit_code": 128,
                "stdout": "",
                "stderr": "fatal: not a git repository",
                "truncated": False,
            },
        )

    c = SandboxClient("http://sandboxd:8000", transport=httpx.MockTransport(handler))
    st = await ops.git_status(c, T)
    assert st["is_repo"] is False


async def test_git_commit_uses_identity(fake):
    c = client(fake)
    fake.stdout = "abc123\x1fFix bug"
    res = await ops.git_commit(c, T, "Fix bug", {"GIT_AUTHOR_NAME": "Ada"})
    assert res == {"sha": "abc123", "subject": "Fix bug"}
    commit = json.loads(fake.requests[-2].content)
    assert commit["argv"][:3] == ["git", "commit", "-q"] and commit["env"] == {"GIT_AUTHOR_NAME": "Ada"}
    with pytest.raises(SandboxError):
        await ops.git_commit(c, T, "  ", {})


async def test_git_show_refuses_odd_refs(fake):
    with pytest.raises(SandboxError):
        await ops.git_show(client(fake), T, "a.py", ref="HEAD; rm")
