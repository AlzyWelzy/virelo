# SPDX-License-Identifier: AGPL-3.0-or-later
"""A fake Docker client: records containers and execs so the manager and API can be tested without Docker."""

from __future__ import annotations

import json
import os
import time
from dataclasses import replace
from typing import Any

import pytest

os.environ.setdefault("SANDBOXD_NO_AUTOAPP", "1")

from app.config import Config
from app.docker import DockerError

PID = "11111111-2222-4333-8444-555555555555"
WID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"


class FakeStream:
    def __init__(self, frames: list[tuple[int, bytes]], delay: float = 0.0) -> None:
        self._frames = frames
        self.sent = bytearray()
        self.closed = False
        self.delay = delay

    async def frames(self):
        import asyncio

        if self.delay:
            await asyncio.sleep(self.delay)
        for f in self._frames:
            yield f

    async def send(self, data: bytes) -> None:
        self.sent += data

    async def close(self) -> None:
        self.closed = True


class FakeDocker:
    def __init__(self) -> None:
        self.containers: dict[str, dict[str, Any]] = {}
        self.created: list[tuple[str, dict[str, Any]]] = []
        self.removed: list[str] = []
        self.execs: dict[str, dict[str, Any]] = {}
        self.next_output: list[tuple[int, bytes]] = [(1, b"ok\n")]
        self.next_exit = 0
        self.next_delay = 0.0
        self.streams: list[FakeStream] = []
        self.resolve_to: list[str] = ["140.82.112.3"]
        self.exec_conflicts = 0  # exec_create answers 409 "not running" this many times
        self.exec_gone = False  # exec_inspect answers 404 (its sandbox was torn down)
        self.start_conflicts = 0  # exec start (the stream) answers 409 this many times
        # networks: name -> {"body": create body, "members": {container name: ip}}
        self.networks: dict[str, dict[str, Any]] = {}
        self.foreign_subnets: list[str] = []  # subnets other networks on the host already use
        self.net_log: list[tuple[str, str]] = []

    # ------------------------------------------------------------------ networks

    def _net_info(self, name: str) -> dict[str, Any]:
        n = self.networks[name]
        members = dict(n["members"])
        for cname, c in self.containers.items():
            if c["running"] and c["spec"]["HostConfig"].get("NetworkMode") == name:
                members[cname] = ""
        return {
            "Name": name,
            "Labels": n["body"]["Labels"],
            "Internal": n["body"]["Internal"],
            "Options": n["body"]["Options"],
            "IPAM": n["body"]["IPAM"],
            "Containers": {f"id-{k}": {"Name": k, "IPv4Address": v} for k, v in members.items()},
        }

    async def network_inspect(self, name: str) -> dict[str, Any] | None:
        return self._net_info(name) if name in self.networks else None

    async def network_list(self) -> list[dict[str, Any]]:
        out = [{**self._net_info(n), "Containers": {}} for n in self.networks]
        out += [{"Name": f"other{i}", "Labels": {}, "IPAM": {"Config": [{"Subnet": s}]}}
                for i, s in enumerate(self.foreign_subnets)]  # fmt: skip
        return out

    async def network_create(self, body: dict[str, Any]) -> str:
        if body["Name"] in self.networks:
            raise DockerError(409, "network with name already exists")
        self.networks[body["Name"]] = {"body": body, "members": {}}
        self.net_log.append(("create", body["Name"]))
        return "net-" + body["Name"]

    async def network_connect(self, name: str, container: str, ip: str) -> None:
        if name not in self.networks:
            raise DockerError(404, "network not found")
        self.networks[name]["members"][container] = ip
        self.net_log.append(("connect", f"{container}@{ip}"))

    async def network_disconnect(self, name: str, container: str) -> None:
        if name in self.networks:
            self.networks[name]["members"].pop(container, None)

    async def network_remove(self, name: str) -> None:
        self.networks.pop(name, None)
        self.net_log.append(("remove", name))

    async def aclose(self) -> None:
        pass

    async def ping(self) -> bool:
        return True

    async def inspect(self, name: str) -> dict[str, Any] | None:
        c = self.containers.get(name)
        if not c:
            return None
        return {
            "Name": "/" + name,
            "Config": {"Labels": c["spec"]["Labels"]},
            "State": {"Running": c["running"], "StartedAt": "2026-12-04T00:00:00Z"},
        }

    async def create(self, name: str, spec: dict[str, Any]) -> str:
        self.created.append((name, spec))
        self.containers[name] = {"spec": spec, "running": False, "created": int(time.time())}
        return "id-" + name

    async def start(self, name: str) -> None:
        self.containers[name]["running"] = True

    async def stop(self, name: str, t: int = 2) -> None:
        if name in self.containers:
            self.containers[name]["running"] = False

    async def remove(self, name: str) -> None:
        self.removed.append(name)
        self.containers.pop(name, None)

    async def list(self, labels: dict[str, str]) -> list[dict[str, Any]]:
        out = []
        for name, c in self.containers.items():
            lab = c["spec"]["Labels"]
            if all(lab.get(k) == v for k, v in labels.items()):
                out.append(
                    {
                        "Names": ["/" + name],
                        "Labels": lab,
                        "State": "running" if c["running"] else "exited",
                        "Created": c["created"],
                    }
                )
        return out

    async def exec_create(
        self, name, argv, *, env=None, workdir="/workspace", tty=False, stdin=False, user=None
    ):
        if self.exec_conflicts:
            self.exec_conflicts -= 1
            raise DockerError(409, f"container {name} is not running")
        eid = f"exec{len(self.execs)}"
        self.execs[eid] = {
            "name": name,
            "argv": argv,
            "env": env,
            "workdir": workdir,
            "tty": tty,
            "stdin": stdin,
        }
        return eid

    async def exec_inspect(self, exec_id: str) -> dict[str, Any]:
        if self.exec_gone:
            raise DockerError(404, f"No such exec instance: {exec_id}")
        return {"ExitCode": self.next_exit, "Running": False}

    async def exec_resize(self, exec_id: str, rows: int, cols: int) -> None:
        self.execs[exec_id]["size"] = (rows, cols)

    async def exec_stream(self, exec_id: str, *, tty: bool):
        if self.start_conflicts:
            self.start_conflicts -= 1
            raise DockerError(409, "container is not running")
        argv = self.execs[exec_id]["argv"]
        if "getaddrinfo" in " ".join(argv):  # sandboxd resolving a git remote inside the git container
            s = FakeStream([(1, (json.dumps(self.resolve_to) + "\n").encode())])
            self.streams.append(s)
            return s
        s = FakeStream(list(self.next_output), self.next_delay)
        self.streams.append(s)
        return s


@pytest.fixture
def cfg(tmp_path) -> Config:
    return replace(
        Config(),
        projects_dir=tmp_path,
        projects_host_dir="/srv/virelo/projects",
        token="t0ken",
        max_running=2,
        reap_interval_s=3600,
    )


@pytest.fixture
def docker() -> FakeDocker:
    return FakeDocker()
