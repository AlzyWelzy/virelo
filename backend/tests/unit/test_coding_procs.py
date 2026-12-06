# SPDX-License-Identifier: AGPL-3.0-or-later
"""Background processes and ports (services/coding_procs.py) against a fake process helper."""

from __future__ import annotations

import asyncio
import uuid

import pytest

from virelo.services import coding_env
from virelo.services import coding_procs as cp
from virelo.services.coding_sessions import session_target
from virelo.services.sandbox import SandboxError, Target

MAIN = Target(uuid.uuid4(), uuid.uuid4())
SID = uuid.uuid4()
SESSION = session_target(MAIN, SID)
OTHER = session_target(MAIN, uuid.uuid4())


def proc(pid: str, cwd: str, running: bool = True, **kw) -> dict:
    return {
        "id": pid,
        "name": kw.get("name", "dev"),
        "command": kw.get("command", "npm run dev"),
        "cwd": cwd,
        "running": running,
        "exit_code": None if running else 0,
        "stopped": False,
        "started_at": "2026-12-06T10:00:00Z",
        "ended_at": None,
        "log_bytes": 10,
    }


class FakeProcs:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.items = [
            proc("aaaaaaaaaaaa", "/workspace"),
            proc("bbbbbbbbbbbb", "/workspace/web"),
            proc("cccccccccccc", SESSION.root),
            proc("dddddddddddd", OTHER.root),
            proc("eeeeeeeeeeee", SESSION.root, running=False),
        ]

    async def procs(self, t, *args, env=None, timeout_s=30):
        self.calls.append((t.root, args, env))
        cmd = args[0]
        if cmd == "list":
            return {"processes": self.items}
        if cmd == "start":
            return {"process": proc("ffffffffffff", t.root, command=args[-1])}
        if cmd == "log":
            return {"log": "token=s3cr3t-value ok\n", "truncated": False, "process": proc(args[1], t.root)}
        if cmd == "stop":
            return {"stopped": True, "process": proc(args[1], t.root, running=False)}
        if cmd == "ports":
            return {
                "ports": [
                    {"port": 3000, "addresses": ["0.0.0.0"], "process": {"id": "cccccccccccc", "name": "web",
                                                                         "cwd": SESSION.root}},
                    {"port": 5432, "addresses": ["172.17.0.2"], "process": None},
                ]
            }  # fmt: skip
        raise AssertionError(cmd)


def run(coro):
    return asyncio.run(coro)


def test_each_checkout_sees_its_own_processes():
    sb = FakeProcs()
    assert [p["id"] for p in run(cp.list_processes(sb, MAIN))] == ["aaaaaaaaaaaa", "bbbbbbbbbbbb"]
    assert [p["id"] for p in run(cp.list_processes(sb, SESSION))] == ["cccccccccccc", "eeeeeeeeeeee"]
    # Another session's process cannot be read or stopped from here.
    for coro in (cp.log(sb, SESSION, "dddddddddddd"), cp.stop(sb, SESSION, "dddddddddddd"),
                 cp.log(sb, MAIN, "cccccccccccc")):  # fmt: skip
        with pytest.raises(SandboxError) as e:
            run(coro)
        assert e.value.status == 404
    with pytest.raises(SandboxError) as e:
        run(cp.log(sb, MAIN, "../../etc"))
    assert e.value.status == 404
    assert not any(c[1][0] in ("log", "stop") for c in sb.calls)


def test_start_applies_the_command_policy():
    sb = FakeProcs()
    out = run(cp.start(sb, SESSION, {"command_policy": "open"}, "npm run dev -- --port 3000", name="web",
                       env={"A": "1"}))  # fmt: skip
    assert out["id"] == "ffffffffffff"
    root, args, env = sb.calls[-1]
    assert root == SESSION.root
    assert args == ("start", "--cwd", SESSION.root, "--name", "web", "--", "npm run dev -- --port 3000")
    assert env == {"A": "1"}

    with pytest.raises(SandboxError) as e:
        run(cp.start(sb, MAIN, {"command_policy": "off"}, "npm run dev"))
    assert e.value.status == 403
    allow = {"command_policy": "allowlist", "allowed_commands": ["npm"]}
    with pytest.raises(SandboxError) as e:
        run(cp.start(sb, MAIN, allow, "python -m http.server"))
    assert e.value.status == 403
    with pytest.raises(SandboxError):
        run(cp.start(sb, MAIN, allow, "npm run dev; rm -rf /"))
    run(cp.start(sb, MAIN, allow, "npm run 'dev server'"))
    assert sb.calls[-1][1][-1] == "npm run 'dev server'"
    with pytest.raises(SandboxError) as e:
        run(cp.start(sb, MAIN, None, "   "))
    assert e.value.status == 422


def test_log_hides_secret_values():
    env = coding_env.ProjectEnv()
    env.values["TOKEN"] = "s3cr3t-value"
    env.secrets.append("s3cr3t-value")
    out = run(cp.log(FakeProcs(), SESSION, "cccccccccccc", tail=100, mask=env.mask))
    assert "s3cr3t" not in out["log"] and "****" in out["log"]


def test_ports_and_stop_all():
    sb = FakeProcs()
    ports = run(cp.ports(sb, SESSION))
    assert ports[0] == {"port": 3000, "addresses": ["0.0.0.0"], "reachable": True,
                        "process": {"id": "cccccccccccc", "name": "web"}, "mine": True}  # fmt: skip
    assert ports[1]["reachable"] is False and ports[1]["process"] is None
    assert run(cp.ports(sb, MAIN))[0]["mine"] is False
    assert run(cp.port_info(sb, MAIN, 3000))["listening"] is True
    assert run(cp.port_info(sb, MAIN, 8080))["listening"] is False

    sb.calls.clear()
    assert run(cp.stop_all(sb, SESSION)) == 1  # the running one only
    assert [c[1] for c in sb.calls if c[1][0] == "stop"] == [("stop", "cccccccccccc")]


def test_helper_names_are_reserved():
    for name in ("PROCS_DIR", "PROCS_ROOT", "PROCS_LOG_MAX"):
        with pytest.raises(ValueError):
            coding_env.check_name(name)
