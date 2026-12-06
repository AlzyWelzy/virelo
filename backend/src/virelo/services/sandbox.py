# SPDX-License-Identifier: AGPL-3.0-or-later
"""Client for sandboxd, the only service that creates code sandboxes (services/sandboxd).

Everything that touches a project's files or runs its code goes through here: the IDE endpoints, the coding
agent's tools and the project jobs. File operations run the read-only helper baked into the sandbox image
(vfs.py) *inside* the project's sandbox, so path handling is enforced next to the files and the API never
mounts or reads project directories itself.

Callers must have checked that the user may access the project (row-level security does that when the
project row is loaded); sandboxd itself only knows project and workspace ids.
"""

from __future__ import annotations

import base64
import json
import shlex
import uuid
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx

from virelo.config import get_settings

VFS = ["python3", "-I", "/usr/local/lib/virelo/vfs.py"]
REPOINDEX = ["python3", "-I", "/usr/local/lib/virelo/repoindex.py"]
PROCS = ["python3", "-I", "/usr/local/lib/virelo/procs.py"]
# Projects keep their trust settings in code_projects.settings; these keys are understood.
COMMAND_POLICIES = ("open", "allowlist", "off")
# Shell operators that an allowlisted command may not contain (it runs without a shell anyway).
SHELL_META = set(";&|<>`$(){}\\\n\r")


class SandboxError(Exception):
    """sandboxd or the in-sandbox helper refused or failed. `message` is safe to show to the user."""

    def __init__(self, message: str, *, code: str = "error", status: int = 502) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status


@dataclass(frozen=True)
class Target:
    """The sandbox a call is for: a project, its workspace, and whether it may use the internet."""

    project_id: uuid.UUID
    workspace_id: uuid.UUID
    network: bool = False
    # The directory the call works in: the project's checkout, or a coding session's worktree
    # (services/coding_sessions.py). Helpers, commands and git all run there.
    root: str = "/workspace"

    def sandbox(self) -> dict[str, Any]:
        return {"workspace_id": str(self.workspace_id), "network": self.network}


def network_allowed(settings: dict[str, Any] | None) -> bool:
    """A sandbox gets internet access only if the administrator allows it and the project asks for it."""
    return bool(get_settings().coding_allow_network and (settings or {}).get("network"))


def target_for(project: Any, root: str = "/workspace") -> Target:
    return Target(project.id, project.workspace_id, network_allowed(project.settings), root)


def check_command(settings: dict[str, Any] | None, command: str) -> str | None:
    """Apply a project's command policy. Returns a refusal message, or None when the command may run."""
    s = settings or {}
    policy = s.get("command_policy", "open")
    if policy == "off":
        return "Running commands is switched off for this project (Project settings → Commands)."
    if policy == "allowlist":
        if any(c in SHELL_META for c in command):
            return (
                "This project only allows listed commands, without shell operators such as ; | & > $( ). "
                "Run a single command such as `pytest -q`."
            )
        try:
            words = shlex.split(command)
        except ValueError:
            return "The command could not be parsed."
        allowed = {str(a) for a in s.get("allowed_commands") or []}
        if not words or words[0] not in allowed:
            listed = ", ".join(sorted(allowed)) or "none"
            return (
                f"`{words[0] if words else ''}` is not an allowed command in this project. Allowed: {listed}."
            )
    return None


def shell_argv(settings: dict[str, Any] | None, command: str) -> list[str]:
    """The argv for a user command: a login shell when the policy is open, the words themselves otherwise."""
    if (settings or {}).get("command_policy", "open") == "allowlist":
        return shlex.split(command)
    return ["bash", "-lc", command]


class SandboxClient:
    def __init__(self, base_url: str | None = None, transport: httpx.AsyncBaseTransport | None = None):
        s = get_settings()
        self.base_url = (base_url or s.sandboxd_url).rstrip("/")
        self.token = s.secret("sandboxd.token") or ""
        self._transport = transport

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"} if self.token else {}

    async def _call(
        self, method: str, path: str, *, json_body: Any = None, timeout: float = 60.0
    ) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(
                base_url=self.base_url,
                timeout=httpx.Timeout(timeout, connect=10.0),
                transport=self._transport,
                trust_env=False,
                headers=self._headers(),
            ) as c:
                r = await c.request(method, path, json=json_body)
        except httpx.HTTPError as e:
            raise SandboxError(
                "The code sandbox service is not reachable. Ask your administrator to check sandboxd.",
                code="unavailable",
                status=503,
            ) from e
        try:
            data = r.json()
        except ValueError:
            data = {}
        if r.status_code >= 400:
            detail = str(data.get("detail") or "The sandbox service refused the request.")
            code = str(data.get("code") or "error")
            status = {400: 400, 404: 404, 503: 503, 507: 507}.get(r.status_code, 502)
            raise SandboxError(detail[:500], code=code, status=status)
        return data

    # ------------------------------------------------------------------ lifecycle

    async def ensure(self, t: Target) -> dict[str, Any]:
        return await self._call(
            "POST", f"/v1/projects/{t.project_id}/sandbox", json_body=t.sandbox(), timeout=120
        )

    async def status(self, project_id: uuid.UUID) -> dict[str, Any] | None:
        try:
            return await self._call("GET", f"/v1/projects/{project_id}/sandbox")
        except SandboxError as e:
            if e.status == 404:
                return None
            raise

    async def stop(self, project_id: uuid.UUID) -> bool:
        return bool((await self._call("DELETE", f"/v1/projects/{project_id}/sandbox")).get("stopped"))

    async def delete_project(self, project_id: uuid.UUID) -> None:
        await self._call("DELETE", f"/v1/projects/{project_id}", timeout=180)

    async def usage(self, project_id: uuid.UUID) -> dict[str, Any]:
        return await self._call("GET", f"/v1/projects/{project_id}/usage", timeout=120)

    # ------------------------------------------------------------------ commands

    async def exec(
        self,
        t: Target,
        argv: list[str],
        *,
        stdin: bytes | None = None,
        timeout_s: int = 60,
        max_output: int | None = None,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        allow_over_quota: bool = False,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "sandbox": t.sandbox(),
            "argv": argv,
            "timeout_s": timeout_s,
            "cwd": cwd or t.root,
            "env": env or {},
            "allow_over_quota": allow_over_quota,
        }
        if stdin is not None:
            body["stdin_b64"] = base64.b64encode(stdin).decode()
        if max_output:
            body["max_output"] = max_output
        # sandboxd adds its own grace period after the command's timeout before it gives up.
        return await self._call(
            "POST", f"/v1/projects/{t.project_id}/exec", json_body=body, timeout=timeout_s + 90
        )

    async def vfs(
        self, t: Target, *args: str, stdin: bytes | None = None, timeout_s: int = 60
    ) -> dict[str, Any]:
        """Run the in-sandbox file helper and return its JSON result, raising SandboxError on refusal."""
        argv = [*VFS, *args]
        # Deleting files must work even when the project is over its disk quota.
        res = await self.exec(
            t,
            argv,
            stdin=stdin,
            timeout_s=timeout_s,
            env={"VFS_ROOT": t.root},
            allow_over_quota=args[:1] in (("rm",), ("tree",), ("read",)),
        )
        return _helper_result(res, "file operation", "file helper")

    async def repoindex(self, t: Target, *args: str, timeout_s: int = 120) -> dict[str, Any]:
        """Run the in-sandbox code index helper (services/sandbox-image/repoindex.py); return its result.

        The helper stops updating the index a little before the time limit and answers from what it has, so
        a large project is indexed over several calls instead of failing."""
        argv = [*REPOINDEX, *args, f"--budget-s={max(5, timeout_s - 20)}"]
        res = await self.exec(t, argv, timeout_s=timeout_s, env={"VFS_ROOT": t.root})
        err = res.get("stderr") or ""
        if "repoindex.py" in err and ("can't open file" in err or "No such file" in err):
            raise SandboxError(
                "The code index needs a newer sandbox image (update Virelo).", code="unavailable", status=503
            )
        return _helper_result(res, "code index", "code index helper")

    async def procs(
        self, t: Target, *args: str, env: dict[str, str] | None = None, timeout_s: int = 30
    ) -> dict[str, Any]:
        """Run the in-sandbox process helper (services/sandbox-image/procs.py): background processes and the
        ports something listens on. `env` reaches a started process."""
        res = await self.exec(t, [*PROCS, *args], env=env, timeout_s=timeout_s, cwd="/workspace")
        err = res.get("stderr") or ""
        if "procs.py" in err and ("can't open file" in err or "No such file" in err):
            raise SandboxError(
                "Background processes need a newer sandbox image (update Virelo).",
                code="unavailable",
                status=503,
            )
        return _helper_result(res, "process operation", "process helper")

    async def git(
        self, t: Target, *args: str, env: dict[str, str] | None = None, timeout_s: int = 60
    ) -> dict[str, Any]:
        """Run git inside the project sandbox (no network, no credentials)."""
        return await self.exec(t, ["git", *args], env=env, timeout_s=timeout_s)

    # ------------------------------------------------------------------ remote git (internet, short-lived)

    async def clone(
        self,
        t: Target,
        url: str,
        *,
        branch: str | None = None,
        depth: int | None = None,
        token: str | None = None,
        username: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"workspace_id": str(t.workspace_id), "url": url}
        for k, v in (("branch", branch), ("depth", depth), ("token", token), ("username", username)):
            if v:
                body[k] = v
        return await self._call("POST", f"/v1/projects/{t.project_id}/git/clone", json_body=body, timeout=900)

    async def push(
        self, t: Target, url: str, branch: str, *, token: str | None = None, username: str | None = None
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"workspace_id": str(t.workspace_id), "url": url, "branch": branch}
        if token:
            body["token"] = token
        if username:
            body["username"] = username
        return await self._call("POST", f"/v1/projects/{t.project_id}/git/push", json_body=body, timeout=900)

    # ------------------------------------------------------------------ terminal

    def tty_url(self, t: Target, cols: int, rows: int) -> str:
        base = self.base_url.replace("http://", "ws://", 1).replace("https://", "wss://", 1)
        q = urlencode(
            {
                "workspace_id": str(t.workspace_id),
                "network": "true" if t.network else "false",
                "cols": cols,
                "rows": rows,
                "cwd": t.root,
            }
        )
        return f"{base}/v1/projects/{t.project_id}/tty?{q}"

    def tty_headers(self) -> dict[str, str]:
        return self._headers()

    def relay_url(self, t: Target, port: int) -> str:
        """sandboxd's byte pipe to 127.0.0.1:port inside the project's sandbox (previews)."""
        base = self.base_url.replace("http://", "ws://", 1).replace("https://", "wss://", 1)
        q = urlencode(
            {
                "workspace_id": str(t.workspace_id),
                "network": "true" if t.network else "false",
                "port": int(port),
            }
        )
        return f"{base}/v1/projects/{t.project_id}/relay?{q}"


def _helper_result(res: dict[str, Any], what: str, helper: str) -> dict[str, Any]:
    """The JSON object an in-sandbox helper printed last, or SandboxError for its refusal or silence."""
    # Split on "\n" alone: str.splitlines() also breaks at U+2028 and U+0085, which may sit inside the JSON.
    out = [line for line in (res.get("stdout") or "").split("\n") if line.strip()]
    try:
        data = json.loads(out[-1]) if out else None
    except ValueError:
        data = None
    if not isinstance(data, dict):
        if res.get("killed") or res.get("timed_out"):
            raise SandboxError(f"The sandbox stopped before the {what} finished.", code="killed")
        raise SandboxError(f"The {helper} in the sandbox gave no answer.", code="helper")
    if "error" in data:
        code = str(data.get("code") or "error")
        status = {
            "not_found": 404,
            "conflict": 409,
            "exists": 409,
            "too_many": 409,
            "too_large": 413,
            "unavailable": 503,
        }.get(code, 400)
        raise SandboxError(str(data["error"])[:500], code=code, status=status)
    return data


def sandbox() -> SandboxClient:
    return SandboxClient()
