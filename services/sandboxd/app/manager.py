# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sandbox lifecycle: one long-lived container per project, exec sessions, terminals, git transport and reaping.

Rules enforced here (and nowhere else can they be relaxed):
- containers are only ever created from `spec.sandbox_spec`/`spec.git_spec` and must pass `validate_spec`;
- every command runs under `timeout` inside the sandbox and under a wall-clock deadline in sandboxd; a
  command that overruns has its sandbox stopped;
- output is capped; the project directory has a disk quota (checked before commands, watched during them,
  and backed by a per-file size limit inside the sandbox);
- idle sandboxes are stopped and removed; there is a cap on running sandboxes and on a sandbox's lifetime.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
import logging
import os
import re
import secrets
import shutil
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from app.config import Config
from app.docker import Docker, DockerError, ExecStream
from app.spec import (
    LABEL,
    SPEC_VERSION,
    PolicyError,
    SandboxNet,
    check_uuid,
    git_spec,
    in_pool,
    net_name,
    sandbox_spec,
    validate_spec,
)

log = logging.getLogger("sandboxd")

ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
ENV_DENY = {"HOME", "PATH", "VIRELO_GIT_TOKEN"}


class Busy(Exception):
    """Too many sandboxes are running and none is idle."""


class QuotaExceeded(Exception):
    """The project directory is over its disk quota."""


class NotFound(Exception):
    pass


@dataclass
class ExecResult:
    exit_code: int
    stdout: str
    stderr: str
    truncated: bool
    timed_out: bool
    duration_s: float
    killed: str = ""

    def as_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


@dataclass
class _Capture:
    """Keeps the head and the tail of a stream within a byte budget."""

    limit: int
    head: bytearray = field(default_factory=bytearray)
    tail: bytearray = field(default_factory=bytearray)
    dropped: int = 0

    def add(self, data: bytes) -> None:
        head_cap = self.limit * 3 // 4
        if len(self.head) < head_cap:
            take = data[: head_cap - len(self.head)]
            self.head += take
            data = data[len(take) :]
        if not data:
            return
        self.tail += data
        tail_cap = self.limit - head_cap
        if len(self.tail) > tail_cap:
            over = len(self.tail) - tail_cap
            self.dropped += over
            del self.tail[:over]

    def text(self) -> str:
        if not self.dropped:
            return (self.head + self.tail).decode("utf-8", "replace")
        return (
            self.head.decode("utf-8", "replace")
            + f"\n… [{self.dropped} bytes of output omitted] …\n"
            + self.tail.decode("utf-8", "replace")
        )


def clean_env(env: dict[str, str] | None) -> list[str]:
    out = []
    for k, v in (env or {}).items():
        if not ENV_NAME.fullmatch(k) or k.upper() in ENV_DENY:
            raise PolicyError(f"environment variable {k!r} is not allowed")
        if "\x00" in v or len(v) > 8192:
            raise PolicyError(f"environment variable {k!r} has an invalid value")
        out.append(f"{k}={v}")
    if len(out) > 32:
        raise PolicyError("too many environment variables")
    return out


def clean_cwd(cwd: str) -> str:
    p = os.path.normpath("/" + cwd.lstrip("/")) if cwd else "/workspace"
    if p != "/workspace" and not p.startswith("/workspace/"):
        raise PolicyError("the working directory must be inside /workspace")
    return p


def scrub(text: str, secret: str | None) -> str:
    return text.replace(secret, "***") if secret else text


def _git_url_ok(url: str) -> tuple[str, str, int]:
    """Validate a remote URL; returns (url, host, port)."""
    if len(url) > 2000 or any(c.isspace() for c in url) or "\x00" in url:
        raise PolicyError("invalid repository URL")
    u = urlsplit(url)
    if u.scheme != "https" or not u.hostname or u.username or u.password:
        raise PolicyError("only https:// repository URLs without credentials are allowed")
    host = u.hostname.lower()
    if host == "localhost" or host.endswith((".local", ".internal", ".localhost", ".lan", ".home.arpa")):
        raise PolicyError("internal hosts are not allowed")
    try:
        port = u.port or 443
    except ValueError as e:
        raise PolicyError("invalid repository URL") from e
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None and not _public_ip(str(literal)):
        raise PolicyError("internal addresses are not allowed")
    if "." not in host and literal is None:
        raise PolicyError("internal hosts are not allowed")
    return url, host, port


def _public_ip(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped:
        a = a.ipv4_mapped
    return bool(a.is_global) and not (a.is_multicast or a.is_reserved or a.is_private or a.is_loopback)


# Runs inside the freshly started git container (no project code has run there): resolves the remote host
# through the sandbox's own DNS forwarder. sandboxd checks every address and pins git to them.
_RESOLVE = (
    "import json,socket,sys\n"
    "infos=socket.getaddrinfo(sys.argv[1],int(sys.argv[2]),type=socket.SOCK_STREAM)\n"
    "print(json.dumps(sorted({i[4][0] for i in infos})))"
)


# Waits (inside a freshly started networked container) until the DNS forwarder, the container's main
# process, is listening. Without it the first lookups race its start-up and fail.
_DNS_READY = (
    "import socket,sys,time\n"
    "end=time.monotonic()+float(sys.argv[1])\n"
    "while True:\n"
    "    try:\n"
    "        socket.create_connection(('127.0.0.11',53),timeout=1).close()\n"
    "        break\n"
    "    except OSError:\n"
    "        if time.monotonic()>end: sys.exit(1)\n"
    "        time.sleep(0.05)"
)


_BRANCH = re.compile(r"^(?!-)(?!.*\.\.)(?!.*//)[A-Za-z0-9._/-]{1,200}(?<!\.lock)(?<!/)$")


def check_branch(name: str) -> str:
    if not _BRANCH.fullmatch(name or ""):
        raise PolicyError("invalid branch name")
    return name


class Manager:
    def __init__(self, cfg: Config, docker: Docker) -> None:
        self.cfg = cfg
        self.docker = docker
        self._locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        # Per project: held from making sure the project's network exists until a container on it has started,
        # and by the sweep that removes unused networks, so the sweep never removes a network about to be used.
        self._net_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._create_lock = asyncio.Lock()  # one network creation at a time: picking a free subnet races
        self.last_used: dict[str, float] = {}
        self.active: dict[str, int] = defaultdict(int)
        self.ttys: dict[str, int] = defaultdict(int)  # the part of `active` that is open terminals
        self.relays: dict[str, int] = defaultdict(int)  # the part of `active` that is open port relays
        # Deleted projects (ids are never reused): a request still in flight when its project is deleted must
        # not recreate the sandbox or its directory, which nothing would ever clean up again.
        self._deleted: set[str] = set()
        self._usage: dict[str, tuple[float, int]] = {}
        # Extra wall-clock time after a command's own timeout before sandboxd stops the sandbox.
        self.grace_s = 15.0

    # ------------------------------------------------------------------ helpers

    def touch(self, name: str) -> None:
        self.last_used[name] = time.time()

    def _owned(self, info: dict[str, Any], project_id: str) -> bool:
        labels = (info.get("Config") or {}).get("Labels") or {}
        return labels.get(f"{LABEL}.owner") == self.cfg.owner and labels.get("virelo.project") == project_id

    def _status(self, info: dict[str, Any] | None) -> dict[str, Any] | None:
        if not info:
            return None
        labels = (info.get("Config") or {}).get("Labels") or {}
        name = info.get("Name", "").lstrip("/")
        return {
            "name": name,
            "running": bool((info.get("State") or {}).get("Running")),
            "started_at": (info.get("State") or {}).get("StartedAt"),
            "network": labels.get(f"{LABEL}.network", "none"),
            "image": labels.get(f"{LABEL}.image", ""),
            "workspace_id": labels.get("virelo.workspace", ""),
            "last_used": self.last_used.get(name),
            "active_sessions": self.active.get(name, 0),
            "terminals": self.ttys.get(name, 0),
            "relays": self.relays.get(name, 0),
        }

    async def disk_usage(self, project_id: str, max_age: float = 15.0) -> int:
        pid = check_uuid(project_id, "project id")
        cached = self._usage.get(pid)
        if cached and time.monotonic() - cached[0] < max_age:
            return cached[1]
        total = await asyncio.to_thread(_du, self.cfg.project_dir(pid))
        self._usage[pid] = (time.monotonic(), total)
        return total

    def quota_bytes(self) -> int:
        return self.cfg.disk_mb * 1024 * 1024

    # ------------------------------------------------------------------ networks

    def _net_owned(self, info: dict[str, Any], project_id: str) -> bool:
        labels = info.get("Labels") or {}
        return labels.get(f"{LABEL}.owner") == self.cfg.owner and labels.get("virelo.project") == project_id

    async def _ensure_net(self, pid: str) -> SandboxNet:
        """The project's own internal network, with the egress proxy on it. Call with `_net_locks[pid]` held."""
        name = net_name(self.cfg, pid)
        info = await self.docker.network_inspect(name)
        if info and not self._net_owned(info, pid):
            raise PolicyError("a network with this name is not managed by this sandboxd")
        if not info:
            info = await self._create_net(pid, name)
        try:
            subnet = ipaddress.ip_network(info["IPAM"]["Config"][0]["Subnet"])
        except (KeyError, IndexError, TypeError, ValueError) as e:
            raise PolicyError(f"network {name} has no subnet") from e
        first, last = str(subnet.network_address), str(subnet.broadcast_address)
        if not (in_pool(self.cfg, first) and in_pool(self.cfg, last)):
            raise PolicyError(f"network {name} is outside the sandbox network pool")
        proxy_ip = str(subnet.network_address + 2)
        attached = {str(c.get("Name") or "") for c in (info.get("Containers") or {}).values()}
        if self.cfg.egress_container not in attached:
            try:
                await self.docker.network_connect(name, self.cfg.egress_container, proxy_ip)
            except DockerError as e:
                if "already exists" not in e.message:
                    log.warning("could not connect the egress proxy to %s: %s", name, e)
                    raise
            log.info("egress proxy connected to %s at %s", name, proxy_ip)
        return SandboxNet(name, proxy_ip)

    async def _create_net(self, pid: str, name: str) -> dict[str, Any]:
        pool = ipaddress.ip_network(self.cfg.net_pool)
        candidates = list(pool.subnets(new_prefix=self.cfg.net_prefix))
        start = int(pid.replace("-", ""), 16) % len(candidates)
        order = candidates[start:] + candidates[:start]
        async with self._create_lock:
            for _attempt in range(3):
                used = []
                for n in await self.docker.network_list():
                    for c in (n.get("IPAM") or {}).get("Config") or []:
                        with contextlib.suppress(KeyError, ValueError, TypeError):
                            used.append(ipaddress.ip_network(c["Subnet"]))
                subnet = next((s for s in order if not any(s.overlaps(u) for u in used)), None)  # type: ignore
                if subnet is None:
                    raise Busy("no free sandbox network: SANDBOX_NET_POOL is exhausted")
                body = {
                    "Name": name,
                    "Driver": "bridge",
                    "Internal": True,
                    "CheckDuplicate": True,
                    "EnableIPv6": False,
                    "IPAM": {
                        "Driver": "default",
                        "Config": [{"Subnet": str(subnet), "Gateway": str(subnet.network_address + 1)}],
                    },
                    # No address on the host side of the bridge: the sandbox cannot reach the host at all.
                    "Options": {"com.docker.network.bridge.inhibit_ipv4": "true"},
                    "Labels": {LABEL: "1", f"{LABEL}.owner": self.cfg.owner, "virelo.project": pid},
                }
                try:
                    await self.docker.network_create(body)
                except DockerError as e:
                    # another installation on this host took the subnet (or the name) in the meantime
                    log.warning("creating %s on %s failed: %s", name, subnet, e)
                    if existing := await self.docker.network_inspect(name):
                        return existing
                    continue
                log.info("created network %s (%s) for project %s", name, subnet, pid)
                if info := await self.docker.network_inspect(name):
                    return info
        raise PolicyError(f"could not create the network for project {pid}")

    async def _drop_net(self, name: str) -> None:
        await self.docker.network_disconnect(name, self.cfg.egress_container)
        try:
            await self.docker.network_remove(name)
            log.info("removed network %s", name)
        except DockerError as e:
            log.warning("could not remove network %s: %s", name, e)

    async def sweep_networks(self) -> list[str]:
        """Remove project networks that no sandbox or git container uses any more."""
        removed = []
        for n in await self.docker.network_list():
            labels = n.get("Labels") or {}
            pid = labels.get("virelo.project") or ""
            if labels.get(LABEL) != "1" or labels.get(f"{LABEL}.owner") != self.cfg.owner or not pid:
                continue
            async with self._net_locks[pid]:
                info = await self.docker.network_inspect(n.get("Name") or "")
                if not info or not self._net_owned(info, pid):
                    continue
                containers = (info.get("Containers") or {}).values()
                if any(c.get("Name") != self.cfg.egress_container for c in containers):
                    continue
                await self._drop_net(info["Name"])
                removed.append(info["Name"])
        return removed

    # ------------------------------------------------------------------ lifecycle

    async def status(self, project_id: str) -> dict[str, Any] | None:
        pid = check_uuid(project_id, "project id")
        info = await self.docker.inspect(self.cfg.container_name(pid))
        if info and not self._owned(info, pid):
            raise PolicyError("a container with this name is not managed by this sandboxd")
        return self._status(info)

    async def ensure(
        self, project_id: str, workspace_id: str, *, network: bool = False, image: str | None = None
    ) -> dict[str, Any]:
        pid = check_uuid(project_id, "project id")
        wid = check_uuid(workspace_id, "workspace id")
        key = image or self.cfg.default_image
        if key not in self.cfg.images:
            raise PolicyError(f"image {key!r} is not allowed")
        name = self.cfg.container_name(pid)
        want_net = "egress" if network else "none"
        if pid in self._deleted:
            raise PolicyError("the project was deleted")
        async with self._locks[name]:
            info = await self.docker.inspect(name)
            if info:
                if not self._owned(info, pid):
                    raise PolicyError("a container with this name is not managed by this sandboxd")
                labels = info["Config"].get("Labels") or {}
                if labels.get("virelo.workspace") != wid:
                    raise PolicyError("the project belongs to another workspace")
                same = (
                    labels.get(f"{LABEL}.network") == want_net
                    and labels.get(f"{LABEL}.image") == key
                    and labels.get(f"{LABEL}.spec") == SPEC_VERSION
                )
                if info["State"].get("Running") and same:
                    if network:
                        # The proxy may have been recreated since (an update): put it back on the network.
                        async with self._net_locks[pid]:
                            await self._ensure_net(pid)
                    self.touch(name)
                    return self._status(info)  # type: ignore[return-value]
                await self._remove_and_wait(name)
            await self._make_room(exclude=name)
            await asyncio.to_thread(self._prepare_dir, pid)
            async with self._net_locks[pid]:
                net = await self._ensure_net(pid) if network else None
                spec = sandbox_spec(self.cfg, pid, wid, net=net, image_key=key)
                validate_spec(self.cfg, spec, pid)
                await self.docker.create(name, spec)
                try:
                    await self.docker.start(name)
                except DockerError:
                    await self.docker.remove(name)
                    raise
            self.touch(name)
            if network:
                await self._wait_dns(name)
            log.info("sandbox started project=%s network=%s", pid, want_net)
            return self._status(await self.docker.inspect(name))  # type: ignore[return-value]

    async def _remove_and_wait(self, name: str, wait_s: float = 15.0) -> None:
        """Remove a container and wait until it is gone (Docker may still be tearing down a stopped one)."""
        await self.docker.remove(name)
        deadline = time.monotonic() + wait_s
        while await self.docker.inspect(name) and time.monotonic() < deadline:
            await asyncio.sleep(0.25)
            await self.docker.remove(name)

    async def _exec_start(
        self, pid: str, workspace_id: str, network: bool, image: str | None, argv: list[str], **kw: Any
    ) -> tuple[str, ExecStream]:
        """Create and start an exec. A sandbox that stopped since ensure() (at its memory limit, say, while
        Docker still reported it running) answers 409: replace it with a fresh one and try once more."""
        name = self.cfg.container_name(pid)
        for attempt in (1, 2):
            try:
                exec_id = await self.docker.exec_create(name, argv, **kw)
                return exec_id, await self.docker.exec_stream(exec_id, tty=bool(kw.get("tty")))
            except DockerError as e:
                if e.status != 409 or attempt == 2:
                    raise
            log.warning("sandbox %s stopped before the command could start; restarting it", name)
            async with self._locks[name]:
                await self._remove_and_wait(name)
            await self.ensure(pid, workspace_id, network=network, image=image)
        raise AssertionError("unreachable")

    def _prepare_dir(self, pid: str) -> None:
        if pid in self._deleted:
            raise PolicyError("the project was deleted")
        d = self.cfg.project_dir(pid)
        d.mkdir(mode=0o750, exist_ok=True)

    async def _make_room(self, exclude: str) -> None:
        running = [
            c
            for c in await self.docker.list({f"{LABEL}.owner": self.cfg.owner, f"{LABEL}.kind": "project"})
            if c.get("State") == "running"
        ]
        names = [c["Names"][0].lstrip("/") for c in running if c.get("Names")]
        names = [n for n in names if n != exclude]
        if len(names) < self.cfg.max_running:
            return
        now = time.time()

        def evictable(n: str) -> bool:
            if not self.active.get(n):
                return True
            # Only terminals and previews, and nothing went through them for a while: forgotten tabs, not work.
            passive = self.ttys.get(n, 0) + self.relays.get(n, 0)
            return self.active[n] <= passive and now - self.last_used.get(n, now) > self.cfg.tty_idle_s

        idle = [n for n in names if evictable(n)]
        if not idle:
            raise Busy("All sandboxes are busy. Try again in a few minutes.")
        victim = min(idle, key=lambda n: self.last_used.get(n, 0.0))
        log.info("stopping least recently used sandbox %s to make room", victim)
        await self.docker.remove(victim)
        self.last_used.pop(victim, None)

    async def stop(self, project_id: str) -> bool:
        pid = check_uuid(project_id, "project id")
        name = self.cfg.container_name(pid)
        info = await self.docker.inspect(name)
        if not info:
            return False
        if not self._owned(info, pid):
            raise PolicyError("a container with this name is not managed by this sandboxd")
        await self.docker.remove(name)
        self.last_used.pop(name, None)
        return True

    async def delete_project(self, project_id: str) -> None:
        pid = check_uuid(project_id, "project id")
        self._deleted.add(pid)
        await self.stop(pid)
        for c in await self.docker.list({f"{LABEL}.owner": self.cfg.owner, "virelo.project": pid}):
            for n in c.get("Names") or []:
                await self.docker.remove(n.lstrip("/"))
        async with self._net_locks[pid]:
            info = await self.docker.network_inspect(net_name(self.cfg, pid))
            if info and self._net_owned(info, pid):
                await self._drop_net(info["Name"])
        d = self.cfg.project_dir(pid)
        if d.exists():
            await asyncio.to_thread(shutil.rmtree, d, True)
        self._usage.pop(pid, None)

    # ------------------------------------------------------------------ exec

    async def exec(
        self,
        project_id: str,
        workspace_id: str,
        argv: list[str],
        *,
        network: bool = False,
        image: str | None = None,
        stdin: bytes | None = None,
        timeout_s: int = 60,
        max_output: int | None = None,
        cwd: str = "/workspace",
        env: dict[str, str] | None = None,
        allow_over_quota: bool = False,
    ) -> ExecResult:
        pid = check_uuid(project_id, "project id")
        if not argv or any("\x00" in a for a in argv):
            raise PolicyError("invalid command")
        env_list = clean_env(env)
        workdir = clean_cwd(cwd)
        timeout_s = max(1, min(int(timeout_s), self.cfg.exec_timeout_max_s))
        limit = max(1024, min(int(max_output or self.cfg.max_output_bytes), self.cfg.max_output_bytes))
        if not allow_over_quota and await self.disk_usage(pid) > self.quota_bytes():
            raise QuotaExceeded(
                f"The project uses more than its {self.cfg.disk_mb} MB disk quota. Delete files to continue."
            )
        await self.ensure(pid, workspace_id, network=network, image=image)
        name = self.cfg.container_name(pid)
        full = ["timeout", "-k", "5", str(timeout_s), *argv]
        self.active[name] += 1
        started = time.monotonic()
        try:
            exec_id, stream = await self._exec_start(
                pid,
                workspace_id,
                network,
                image,
                full,
                env=env_list,
                workdir=workdir,
                tty=False,
                stdin=stdin is not None,
            )
            return await self._collect(pid, name, exec_id, stream, stdin, timeout_s, limit, started)
        finally:
            self.active[name] -= 1
            self.touch(name)

    async def _collect(
        self,
        pid: str,
        name: str,
        exec_id: str,
        stream: ExecStream,
        stdin: bytes | None,
        timeout_s: int,
        limit: int,
        started: float,
    ) -> ExecResult:
        out, err = _Capture(limit), _Capture(limit)
        killed = ""

        async def pump() -> None:
            if stdin:
                await stream.send(stdin)
            async for kind, data in stream.frames():
                (err if kind == 2 else out).add(data)

        async def watchdog() -> str:
            # The disk quota is checked while a command runs; a runaway writer gets its sandbox stopped.
            hard = int(self.quota_bytes() * 1.1)
            while True:
                await asyncio.sleep(10)
                if await self.disk_usage(pid, max_age=0) > hard:
                    return "disk quota exceeded"

        pump_task = asyncio.create_task(pump())
        dog = asyncio.create_task(watchdog())
        timed_out = False
        try:
            done, _ = await asyncio.wait(
                {pump_task, dog}, timeout=timeout_s + self.grace_s, return_when=asyncio.FIRST_COMPLETED
            )
            if dog in done:
                killed = dog.result()
            elif pump_task not in done:
                timed_out, killed = True, "wall-clock limit exceeded"
            else:
                pump_task.result()
        finally:
            for t in (pump_task, dog):
                t.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await t
            await stream.close()
        if killed:
            log.warning("stopping sandbox %s: %s", name, killed)
            await self.docker.remove(name)
            self.last_used.pop(name, None)
            code = 137
        else:
            try:
                code = (await self.docker.exec_inspect(exec_id)).get("ExitCode")
            except DockerError as e:
                if e.status != 404:  # the exec vanishes with a sandbox that was torn down under it
                    raise
                code = None
            code = -1 if code is None else int(code)
            if code < 0 or code >= 128:
                # A sandbox that hit its memory limit is stopped as a whole (gVisor runs in one cgroup).
                state: dict[str, Any] = {}
                for _ in range(6):  # the runtime may need a moment to report the sandbox as stopped
                    state = ((await self.docker.inspect(name)) or {}).get("State") or {}
                    if not state.get("Running"):
                        break
                    await asyncio.sleep(0.5)
                if not state.get("Running"):
                    killed = "out of memory" if state.get("OOMKilled") else "the sandbox stopped"
                    log.warning("sandbox %s ended during a command: %s", name, killed)
                    await self._remove_and_wait(name)
                    self.last_used.pop(name, None)
                    code = 137
        timed_out = timed_out or code == 124 or (code == 137 and time.monotonic() - started >= timeout_s)
        return ExecResult(
            exit_code=code,
            stdout=out.text(),
            stderr=err.text(),
            truncated=bool(out.dropped or err.dropped),
            timed_out=timed_out,
            duration_s=round(time.monotonic() - started, 3),
            killed=killed,
        )

    # ------------------------------------------------------------------ terminal

    async def open_tty(
        self,
        project_id: str,
        workspace_id: str,
        *,
        network: bool,
        cols: int,
        rows: int,
        cwd: str = "/workspace",
        env: dict[str, str] | None = None,
    ) -> tuple[str, str, ExecStream]:
        pid = check_uuid(project_id, "project id")
        workdir = clean_cwd(cwd)
        extra = clean_env(env)
        if await self.disk_usage(pid) > self.quota_bytes():
            raise QuotaExceeded(f"The project uses more than its {self.cfg.disk_mb} MB disk quota.")
        await self.ensure(pid, workspace_id, network=network)
        name = self.cfg.container_name(pid)
        exec_id, stream = await self._exec_start(
            pid,
            workspace_id,
            network,
            None,
            ["timeout", "-k", "5", str(self.cfg.tty_max_s), "bash", "-l"],
            env=[*extra, "TERM=xterm-256color", "COLORTERM=truecolor"],
            workdir=workdir,
            tty=True,
            stdin=True,
        )
        await self.docker.exec_resize(exec_id, max(5, min(rows, 500)), max(10, min(cols, 1000)))
        self.active[name] += 1
        self.ttys[name] += 1
        self.touch(name)
        return name, exec_id, stream

    async def close_tty(self, name: str, stream: ExecStream) -> None:
        with contextlib.suppress(Exception):
            await stream.send(b"\x03\x04")
        await stream.close()
        self.active[name] = max(0, self.active[name] - 1)
        self.ttys[name] = max(0, self.ttys[name] - 1)
        self.touch(name)

    # ------------------------------------------------------------------ port relay (previews)

    async def open_relay(
        self, project_id: str, workspace_id: str, *, network: bool, port: int
    ) -> tuple[str, ExecStream]:
        """A byte pipe to 127.0.0.1:port inside the sandbox (procs.py relay), for previews. It keeps the sandbox
        from being reaped while it is open, and ends with the sandbox's terminal time limit."""
        pid = check_uuid(project_id, "project id")
        if not 1 <= int(port) <= 65535:
            raise PolicyError("invalid port")
        name = self.cfg.container_name(pid)
        if self.relays[name] >= self.cfg.max_relays:
            raise Busy(f"This sandbox already has {self.cfg.max_relays} preview connections open.")
        await self.ensure(pid, workspace_id, network=network)
        argv = ["timeout", "-k", "5", str(self.cfg.tty_max_s), "python3", "-I", "/usr/local/lib/virelo/procs.py"]
        _, stream = await self._exec_start(
            pid, workspace_id, network, None, [*argv, "relay", str(int(port))], tty=False, stdin=True
        )
        self.active[name] += 1
        self.relays[name] += 1
        self.touch(name)
        return name, stream

    async def close_relay(self, name: str, stream: ExecStream) -> None:
        await stream.close()
        self.active[name] = max(0, self.active[name] - 1)
        self.relays[name] = max(0, self.relays[name] - 1)
        self.touch(name)

    # ------------------------------------------------------------------ git transport

    async def git(
        self,
        op: str,
        project_id: str,
        workspace_id: str,
        *,
        url: str,
        branch: str | None = None,
        depth: int | None = None,
        token: str | None = None,
        username: str | None = None,
    ) -> ExecResult:
        """Clone into, or push a branch from, the project using a short-lived container with internet access.

        No project code runs in that container. For a push, the project is mounted read-only and the branch
        is first fetched into a fresh bare repository, so nothing in the project's own git configuration
        (hooks, credential helpers, URL rewrites) is used while the token is present.
        """
        pid = check_uuid(project_id, "project id")
        wid = check_uuid(workspace_id, "workspace id")
        url, host, port = _git_url_ok(url)
        if branch is not None:
            check_branch(branch)
        if op not in ("clone", "push"):
            raise PolicyError("unknown git operation")
        if op == "push" and not branch:
            raise PolicyError("a branch is required")
        await asyncio.to_thread(self._prepare_dir, pid)
        if op == "clone" and any(self.cfg.project_dir(pid).iterdir()):
            raise PolicyError("the project directory is not empty")
        name = f"{self.cfg.name_prefix}git-{pid[:8]}-{secrets.token_hex(4)}"
        async with self._net_locks[pid]:
            net = await self._ensure_net(pid)
            spec = git_spec(self.cfg, pid, wid, net=net, read_only_project=(op == "push"))
            validate_spec(self.cfg, spec, pid)
            await self.docker.create(name, spec)
            try:
                await self.docker.start(name)
            except DockerError:
                await self.docker.remove(name)
                raise
        try:
            await self._wait_dns(name)
            pin = await self._resolve_pinned(name, host, port)
            base = ["git", "-c", "core.hooksPath=/dev/null", "-c", "credential.helper="]
            # Only https, no redirects (they could lead to another host), and every connection goes to the
            # addresses checked above, so a DNS answer that changes between the check and the transfer
            # cannot point git at an internal address.
            proto = [
                "-c",
                "protocol.allow=never",
                "-c",
                "protocol.https.allow=always",
                "-c",
                "http.followRedirects=false",
                "-c",
                f"http.curloptResolve={pin}",
            ]
            auth_env = ["GIT_TERMINAL_PROMPT=0", "GIT_ASKPASS=/bin/false"]
            if token:
                auth_env = [
                    "GIT_TERMINAL_PROMPT=0",
                    "GIT_ASKPASS=/usr/local/lib/virelo/askpass.sh",
                    f"VIRELO_GIT_TOKEN={token}",
                    f"VIRELO_GIT_USERNAME={username or 'x-access-token'}",
                ]
            if op == "clone":
                argv = [*base, *proto, "clone", "--no-recurse-submodules"]
                if branch:
                    argv += ["--branch", branch]
                if depth:
                    argv += ["--depth", str(max(1, min(int(depth), 100000)))]
                argv += ["--", url, "/workspace"]
                steps = [(argv, auth_env)]
            else:
                ref = f"refs/heads/{branch}"
                steps = [
                    (["git", "init", "-q", "--bare", "/tmp/push.git"], []),
                    (
                        [
                            "git",
                            "-C",
                            "/tmp/push.git",
                            "-c",
                            "protocol.file.allow=always",
                            "-c",
                            "transfer.fsckObjects=true",
                            "fetch",
                            "-q",
                            "--no-tags",
                            "file:///workspace",
                            f"+{ref}:{ref}",
                        ],
                        [],
                    ),
                    (
                        [*base, "-C", "/tmp/push.git", *proto, "push", "--porcelain", url, f"{ref}:{ref}"],
                        auth_env,
                    ),
                ]
            result: ExecResult | None = None
            outputs: list[str] = []
            for argv, env in steps:
                result = await self._git_step(name, argv, env)
                outputs.append(scrub(result.stdout + result.stderr, token))
                if result.exit_code != 0:
                    break
            assert result is not None
            text = "\n".join(o.strip() for o in outputs if o.strip())
            return ExecResult(
                exit_code=result.exit_code,
                stdout=text,
                stderr="",
                truncated=result.truncated,
                timed_out=result.timed_out,
                duration_s=result.duration_s,
            )
        finally:
            await self.docker.remove(name)

    async def _wait_dns(self, name: str) -> None:
        res = await self._git_step(name, ["python3", "-I", "-c", _DNS_READY, "10"], [], timeout=20)
        if res.exit_code != 0:
            log.warning("dns forwarder in %s did not come up", name)

    async def _resolve_pinned(self, name: str, host: str, port: int) -> str:
        """Resolve the remote inside the git container; refuse non-public answers; return a curl RESOLVE entry."""
        try:
            literal = ipaddress.ip_address(host)
        except ValueError:
            literal = None
        if literal is not None:
            ips = [str(literal)]
        else:
            res = await self._git_step(
                name, ["python3", "-I", "-c", _RESOLVE, host, str(port)], [], timeout=30
            )
            try:
                ips = json.loads(res.stdout.strip().splitlines()[-1]) if res.exit_code == 0 else []
            except (ValueError, IndexError):
                ips = []
            if not isinstance(ips, list) or not ips or not all(isinstance(i, str) for i in ips):
                raise PolicyError(f"could not resolve {host}")
        if not all(_public_ip(i) for i in ips):
            raise PolicyError("the repository host resolves to an internal address")
        addrs = ",".join(f"[{i}]" if ":" in i else i for i in ips[:8])
        return f"{host}:{port}:{addrs}"

    async def _git_step(
        self, name: str, argv: list[str], env: list[str], *, timeout: int | None = None
    ) -> ExecResult:
        t = timeout or self.cfg.git_timeout_s
        started = time.monotonic()
        exec_id = await self.docker.exec_create(
            name, ["timeout", "-k", "5", str(t), *argv], env=env, workdir="/tmp", tty=False
        )
        stream = await self.docker.exec_stream(exec_id, tty=False)
        out = _Capture(256 * 1024)

        async def pump() -> None:
            async for _, data in stream.frames():
                out.add(data)

        timed_out = False
        try:
            await asyncio.wait_for(pump(), t + 15)
        except TimeoutError:
            timed_out = True
        finally:
            await stream.close()
        code = -1 if timed_out else int((await self.docker.exec_inspect(exec_id)).get("ExitCode") or 0)
        return ExecResult(
            code, out.text(), "", bool(out.dropped), timed_out or code == 124, time.monotonic() - started
        )

    # ------------------------------------------------------------------ reaping

    async def reap_once(self) -> list[str]:
        removed: list[str] = []
        now = time.time()
        for c in await self.docker.list({f"{LABEL}.owner": self.cfg.owner}):
            names = c.get("Names") or []
            if not names:
                continue
            name = names[0].lstrip("/")
            labels = c.get("Labels") or {}
            created = int(labels.get(f"{LABEL}.created") or c.get("Created") or now)
            age = now - created
            kind = labels.get(f"{LABEL}.kind")
            reason = ""
            if kind == "git":
                if age > self.cfg.git_timeout_s * 2 + 120:
                    reason = "stale git container"
            elif c.get("State") != "running":
                reason = "not running"
            elif age > self.cfg.max_lifetime_s:
                reason = "maximum lifetime reached"
            elif not self.active.get(name):
                last = self.last_used.get(name) or _started(c) or created
                if now - last > self.cfg.idle_s:
                    reason = "idle"
            if reason:
                log.info("reaping %s (%s)", name, reason)
                try:
                    await self.docker.remove(name)
                    removed.append(name)
                    self.last_used.pop(name, None)
                except DockerError as e:
                    log.warning("could not remove %s: %s", name, e)
        return removed

    async def reaper(self) -> None:
        while True:
            try:
                await self.reap_once()
                await self.sweep_networks()
            except Exception:
                log.exception("reaper pass failed")
            await asyncio.sleep(self.cfg.reap_interval_s)


def _started(c: dict[str, Any]) -> float | None:
    # /containers/json has no StartedAt; Created (epoch seconds) is close enough for a freshly started sandbox.
    created = c.get("Created")
    return float(created) if isinstance(created, int | float) else None


def _du(path: Path, max_entries: int = 2_000_000) -> int:
    total = 0
    seen = 0
    stack = [str(path)]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for e in it:
                    seen += 1
                    if seen > max_entries:
                        return total
                    try:
                        st = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    total += getattr(st, "st_blocks", 0) * 512 or st.st_size
                    if e.is_dir(follow_symlinks=False):
                        stack.append(e.path)
        except OSError:
            continue
    return total
