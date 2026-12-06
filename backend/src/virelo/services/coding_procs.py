# SPDX-License-Identifier: AGPL-3.0-or-later
"""Background processes and ports of a project sandbox (docs/PREVIEWS.md).

A dev server, a watcher or a database started with `start` keeps running after the call returns, until it ends,
is stopped, or the sandbox stops. The work is done by the in-sandbox helper (services/sandbox-image/procs.py);
this module applies the project's command policy, keeps each caller to the processes of its own checkout (the
project's, or one coding session's worktree), and hides the project's secret values in what it returns.

Ports belong to the whole sandbox: every session of a project shares its network namespace, so a port opened
by one session is visible to all of them. Each port lists the process that listens on it, when Virelo started it.
"""

from __future__ import annotations

import shlex
from collections.abc import Callable
from typing import Any

from virelo.services.sandbox import SandboxClient, SandboxError, Target, check_command

MAX_NAME = 200
MAX_COMMAND = 8000
DEFAULT_TAIL = 64 * 1024


def _owned(t: Target, proc: dict[str, Any]) -> bool:
    cwd = str(proc.get("cwd") or "")
    root = t.root.rstrip("/") or "/"
    if cwd != root and not cwd.startswith(root + "/"):
        return False
    # The project's checkout holds the sessions' worktrees under .git: those are not its processes.
    return not (root == "/workspace" and cwd.startswith("/workspace/.git/"))


def public(proc: dict[str, Any], mask: Callable[[str], str] | None = None) -> dict[str, Any]:
    hide = mask or (lambda x: x)
    return {
        "id": proc.get("id"),
        "name": hide(str(proc.get("name") or "")),
        "command": hide(str(proc.get("command") or "")),
        "cwd": proc.get("cwd"),
        "running": bool(proc.get("running")),
        "exit_code": proc.get("exit_code"),
        "stopped": bool(proc.get("stopped")),
        "started_at": proc.get("started_at"),
        "ended_at": proc.get("ended_at"),
        "log_bytes": int(proc.get("log_bytes") or 0),
    }


def _check_id(proc_id: str) -> str:
    if len(proc_id) != 12 or any(c not in "0123456789abcdef" for c in proc_id):
        raise SandboxError("Unknown process.", code="not_found", status=404)
    return proc_id


async def list_processes(
    sb: SandboxClient, t: Target, mask: Callable[[str], str] | None = None
) -> list[dict[str, Any]]:
    res = await sb.procs(t, "list", "--root", t.root)
    return [public(p, mask) for p in res.get("processes") or [] if isinstance(p, dict) and _owned(t, p)]


async def _get(sb: SandboxClient, t: Target, proc_id: str) -> dict[str, Any]:
    _check_id(proc_id)
    res = await sb.procs(t, "list", "--root", t.root)
    for p in res.get("processes") or []:
        if isinstance(p, dict) and p.get("id") == proc_id and _owned(t, p):
            return p
    raise SandboxError("Unknown process.", code="not_found", status=404)


def start_command(settings: dict[str, Any] | None, command: str) -> str:
    """The command line the helper runs (with bash -lc), after the project's command policy allows it."""
    command = command.strip()
    if not command or len(command) > MAX_COMMAND or "\x00" in command:
        raise SandboxError("Invalid command.", code="bad_request", status=422)
    refusal = check_command(settings, command)
    if refusal:
        raise SandboxError(refusal, code="refused", status=403)
    if (settings or {}).get("command_policy", "open") == "allowlist":
        # The listed command and its arguments, each quoted: the shell only finds the program.
        return " ".join(shlex.quote(w) for w in shlex.split(command))
    return command


async def start(
    sb: SandboxClient,
    t: Target,
    settings: dict[str, Any] | None,
    command: str,
    *,
    name: str | None = None,
    env: dict[str, str] | None = None,
    mask: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    line = start_command(settings, command)
    args = ["start", "--cwd", t.root]
    if name and name.strip():
        args += ["--name", name.strip()[:MAX_NAME]]
    res = await sb.procs(t, *args, "--", line, env=env)
    return public(res.get("process") or {}, mask)


async def log(
    sb: SandboxClient,
    t: Target,
    proc_id: str,
    *,
    tail: int = DEFAULT_TAIL,
    mask: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    await _get(sb, t, proc_id)
    res = await sb.procs(t, "log", proc_id, "--tail", str(max(1, min(int(tail), 512 * 1024))))
    hide = mask or (lambda x: x)
    return {
        "log": hide(str(res.get("log") or "")),
        "truncated": bool(res.get("truncated")),
        "process": public(res.get("process") or {}, mask),
    }


async def stop(
    sb: SandboxClient, t: Target, proc_id: str, mask: Callable[[str], str] | None = None
) -> dict[str, Any]:
    await _get(sb, t, proc_id)
    res = await sb.procs(t, "stop", proc_id, timeout_s=30)
    return {"stopped": bool(res.get("stopped")), "process": public(res.get("process") or {}, mask)}


async def stop_all(sb: SandboxClient, t: Target) -> int:
    """Stop every running process of this checkout (a session being archived or deleted). Returns how many."""
    n = 0
    for p in await list_processes(sb, t):
        if p["running"]:
            try:
                await sb.procs(t, "stop", str(p["id"]), timeout_s=30)
                n += 1
            except SandboxError:
                continue
    return n


async def ports(
    sb: SandboxClient, t: Target, mask: Callable[[str], str] | None = None
) -> list[dict[str, Any]]:
    """The TCP ports something listens on in the sandbox, with the Virelo process behind each (if any) and
    whether that process belongs to this checkout."""
    hide = mask or (lambda x: x)
    res = await sb.procs(t, "ports")
    out = []
    for e in res.get("ports") or []:
        if not isinstance(e, dict) or not isinstance(e.get("port"), int):
            continue
        proc = e.get("process") if isinstance(e.get("process"), dict) else None
        out.append(
            {
                "port": e["port"],
                "addresses": [str(a) for a in e.get("addresses") or []][:8],
                # Only 127.0.0.1/::1 or all addresses are reachable by the relay.
                "reachable": any(
                    a in ("0.0.0.0", "127.0.0.1", "::", "::1") for a in e.get("addresses") or []
                ),
                "process": {"id": proc.get("id"), "name": hide(str(proc.get("name") or ""))}
                if proc
                else None,
                "mine": bool(proc and _owned(t, proc)),
            }
        )
    return out


async def port_info(sb: SandboxClient, t: Target, port: int) -> dict[str, Any]:
    for e in await ports(sb, t):
        if e["port"] == port:
            return {**e, "listening": True}
    return {
        "port": port,
        "listening": False,
        "addresses": [],
        "reachable": False,
        "process": None,
        "mine": False,
    }
