# SPDX-License-Identifier: AGPL-3.0-or-later
"""A small Docker Engine API client for the handful of endpoints sandboxd uses.

It talks to the filtering socket proxy over TCP, never to the Docker socket. JSON endpoints use httpx; the
interactive part of `exec` (a hijacked HTTP connection carrying stdin/stdout) uses a raw asyncio stream.
Containers and networks are always addressed by name, because the proxy only allows container and network
endpoints whose path contains the sandbox name prefix.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlsplit

import httpx


class DockerError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"Docker API {status}: {message}")
        self.status = status
        self.message = message


@dataclass
class ExecStream:
    """A hijacked exec connection. Non-TTY output is multiplexed (8-byte frame headers)."""

    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter
    tty: bool

    async def frames(self) -> AsyncIterator[tuple[int, bytes]]:
        """Yield (stream, data): 1 = stdout, 2 = stderr. For TTY sessions everything is stream 1."""
        while True:
            if self.tty:
                data = await self.reader.read(65536)
                if not data:
                    return
                yield 1, data
                continue
            try:
                header = await self.reader.readexactly(8)
            except asyncio.IncompleteReadError:
                return
            size = int.from_bytes(header[4:8], "big")
            try:
                data = await self.reader.readexactly(size)
            except asyncio.IncompleteReadError as e:
                data = e.partial
                if data:
                    yield header[0], data
                return
            yield header[0], data

    async def send(self, data: bytes) -> None:
        self.writer.write(data)
        await self.writer.drain()

    async def close(self) -> None:
        try:
            self.writer.close()
            await asyncio.wait_for(self.writer.wait_closed(), 5)
        except (OSError, TimeoutError):
            pass


class Docker:
    def __init__(self, base_url: str, api_version: str, transport: httpx.AsyncBaseTransport | None = None):
        self.base_url = base_url.rstrip("/")
        self.prefix = f"/v{api_version}"
        self.http = httpx.AsyncClient(
            base_url=self.base_url, timeout=httpx.Timeout(30.0), transport=transport, trust_env=False
        )

    async def aclose(self) -> None:
        await self.http.aclose()

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        body: Any = None,
        ok: tuple[int, ...] = (200, 201, 204, 304),
        timeout: float | None = None,
    ) -> Any:
        kw: dict[str, Any] = {"params": params}
        if body is not None:
            kw["json"] = body
        if timeout is not None:
            kw["timeout"] = timeout
        r = await self.http.request(method, self.prefix + path, **kw)
        if r.status_code not in ok:
            try:
                msg = r.json().get("message", r.text)
            except ValueError:
                msg = r.text
            raise DockerError(r.status_code, str(msg)[:500])
        if not r.content:
            return None
        try:
            return r.json()
        except ValueError:
            return r.text

    # ------------------------------------------------------------------ containers

    async def ping(self) -> bool:
        r = await self.http.get("/_ping")
        return r.status_code == 200

    async def inspect(self, name: str) -> dict[str, Any] | None:
        try:
            return await self.request("GET", f"/containers/{quote(name)}/json")
        except DockerError as e:
            if e.status == 404:
                return None
            raise

    async def create(self, name: str, spec: dict[str, Any]) -> str:
        res = await self.request("POST", "/containers/create", params={"name": name}, body=spec)
        return res["Id"]

    async def start(self, name: str) -> None:
        await self.request("POST", f"/containers/{quote(name)}/start")

    async def stop(self, name: str, t: int = 2) -> None:
        try:
            await self.request("POST", f"/containers/{quote(name)}/stop", params={"t": t}, timeout=t + 30)
        except DockerError as e:
            if e.status != 404:
                raise

    async def remove(self, name: str) -> None:
        try:
            await self.request(
                "DELETE", f"/containers/{quote(name)}", params={"force": "true", "v": "true"}, timeout=60
            )
        except DockerError as e:
            if e.status not in (404, 409):
                raise

    async def list(self, labels: dict[str, str]) -> list[dict[str, Any]]:
        filters = {"label": [f"{k}={v}" for k, v in labels.items()]}
        return await self.request(
            "GET", "/containers/json", params={"all": "true", "filters": json.dumps(filters)}
        )

    # ------------------------------------------------------------------ networks

    async def network_inspect(self, name: str) -> dict[str, Any] | None:
        try:
            return await self.request("GET", f"/networks/{quote(name)}")
        except DockerError as e:
            if e.status == 404:
                return None
            raise

    async def network_list(self) -> list[dict[str, Any]]:
        return await self.request("GET", "/networks") or []

    async def network_create(self, body: dict[str, Any]) -> str:
        res = await self.request("POST", "/networks/create", body=body)
        return res["Id"]

    async def network_connect(self, name: str, container: str, ip: str) -> None:
        body = {"Container": container, "EndpointConfig": {"IPAMConfig": {"IPv4Address": ip}}}
        await self.request("POST", f"/networks/{quote(name)}/connect", body=body)

    async def network_disconnect(self, name: str, container: str) -> None:
        try:
            await self.request(
                "POST", f"/networks/{quote(name)}/disconnect", body={"Container": container, "Force": True}
            )
        except DockerError as e:
            if e.status not in (404, 403):
                raise

    async def network_remove(self, name: str) -> None:
        try:
            await self.request("DELETE", f"/networks/{quote(name)}")
        except DockerError as e:
            if e.status != 404:
                raise

    # ------------------------------------------------------------------ exec

    async def exec_create(
        self,
        name: str,
        argv: list[str],
        *,
        env: list[str] | None = None,
        workdir: str = "/workspace",
        tty: bool = False,
        stdin: bool = False,
        user: str | None = None,
    ) -> str:
        body: dict[str, Any] = {
            "Cmd": argv,
            "Env": env or [],
            "WorkingDir": workdir,
            "AttachStdin": stdin,
            "AttachStdout": True,
            "AttachStderr": True,
            "Tty": tty,
            "Privileged": False,
        }
        if user:
            body["User"] = user
        res = await self.request("POST", f"/containers/{quote(name)}/exec", body=body)
        return res["Id"]

    async def exec_inspect(self, exec_id: str) -> dict[str, Any]:
        return await self.request("GET", f"/exec/{quote(exec_id)}/json")

    async def exec_resize(self, exec_id: str, rows: int, cols: int) -> None:
        try:
            await self.request("POST", f"/exec/{quote(exec_id)}/resize", params={"h": rows, "w": cols})
        except DockerError:
            pass  # resizing a finished exec is harmless

    async def exec_stream(self, exec_id: str, *, tty: bool) -> ExecStream:
        """Start an exec and take over the connection (HTTP upgrade), as the Docker CLI does."""
        u = urlsplit(self.base_url)
        host, port = u.hostname or "localhost", u.port or 80
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port, limit=1 << 20), 15)
        body = json.dumps({"Detach": False, "Tty": tty}).encode()
        head = (
            f"POST {self.prefix}/exec/{quote(exec_id)}/start HTTP/1.1\r\n"
            f"Host: docker\r\n"
            f"Content-Type: application/json\r\n"
            f"Connection: Upgrade\r\n"
            f"Upgrade: tcp\r\n"
            f"Content-Length: {len(body)}\r\n\r\n"
        ).encode()
        writer.write(head + body)
        await writer.drain()
        try:
            status_line = await asyncio.wait_for(reader.readline(), 30)
            parts = status_line.decode("latin-1").split(" ", 2)
            status = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
            headers: dict[str, str] = {}
            while True:
                line = await asyncio.wait_for(reader.readline(), 30)
                if line in (b"\r\n", b"\n", b""):
                    break
                k, _, v = line.decode("latin-1").partition(":")
                headers[k.strip().lower()] = v.strip()
        except TimeoutError as e:
            writer.close()
            raise DockerError(504, "exec start timed out") from e
        if status not in (101, 200):
            n = int(headers.get("content-length", "0") or 0)
            detail = (await reader.read(min(n, 4096))).decode("utf-8", "replace") if n else ""
            writer.close()
            try:
                detail = json.loads(detail).get("message", detail)
            except ValueError:
                pass
            raise DockerError(status, detail or "exec start failed")
        return ExecStream(reader, writer, tty)
