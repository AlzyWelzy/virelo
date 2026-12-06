# SPDX-License-Identifier: AGPL-3.0-or-later
"""Background processes, ports and `virelo preview`: the client methods, the CLI and the port forwarder."""

from __future__ import annotations

import asyncio
import json

import httpx
from conftest import KEY
from test_cli import invoke, wired  # noqa: F401  (fixture)

from virelo.preview import Forwarder

PID = "22222222-2222-2222-2222-222222222222"
SID = "33333333-3333-3333-3333-333333333333"
PROC = {
    "id": "a1b2c3d4e5f6",
    "name": "web",
    "command": "npm run dev",
    "cwd": "/workspace",
    "running": True,
    "exit_code": None,
    "stopped": False,
    "started_at": "2026-12-06T10:00:00Z",
    "ended_at": None,
    "log_bytes": 12,
}
PORT = {"port": 3000, "addresses": ["0.0.0.0"], "reachable": True, "process": {"id": PROC["id"], "name": "web"},
        "mine": True}  # fmt: skip


def _routes(api):
    base = f"/api/code/projects/{PID}"
    api.on("GET", f"{base}/processes", [PROC, {**PROC, "id": "0" * 12, "running": False, "exit_code": 1}])
    api.on(
        "POST",
        f"{base}/processes",
        lambda req, m: httpx.Response(201, json={**PROC, "command": json.loads(req.content)["command"]}),
    )
    api.on(
        "GET", f"{base}/processes/a1b2c3d4e5f6/log", {"log": "ready on :3000\n", "truncated": False, "process": PROC}
    )
    api.on("POST", f"{base}/processes/a1b2c3d4e5f6/stop", {"stopped": True, "process": {**PROC, "running": False}})
    api.on("GET", f"{base}/ports", [PORT])
    api.on(
        "POST",
        f"{base}/forward",
        lambda req, m: httpx.Response(
            200,
            json={
                **PORT,
                "port": json.loads(req.content)["port"],
                "listening": json.loads(req.content)["port"] == 3000,
            },
        ),
    )


def test_client_processes(api, client):
    _routes(api)
    procs = client.coding.processes(PID, session=SID)
    assert [p.id for p in procs] == [PROC["id"], "0" * 12] and procs[1].exit_code == 1
    assert api.last("GET", "/processes$").url.params["session"] == SID
    p = client.coding.start_process(PID, "python -m http.server 8000", name="web")
    assert p.command == "python -m http.server 8000"
    assert api.json_of(api.last("POST", "/processes$")) == {"command": "python -m http.server 8000", "name": "web"}
    assert "session" not in api.last("POST", "/processes$").url.params
    log = client.coding.process_log(PID, PROC["id"], tail=100)
    assert log["log"] == "ready on :3000\n" and api.last("GET", "/log$").url.params["tail"] == "100"
    assert client.coding.stop_process(PID, PROC["id"]) is True
    ports = client.coding.ports(PID)
    assert ports[0].port == 3000 and ports[0].process == {"id": PROC["id"], "name": "web"} and ports[0].mine
    assert client.coding.check_forward(PID, 3000, session=SID).listening
    assert not client.coding.check_forward(PID, 4000).listening
    assert client.coding.forward_url(PID, 3000, session=SID) == (
        f"wss://virelo.test/api/code/projects/{PID}/forward?port=3000&session={SID}"
    )
    assert client.api_key == KEY


async def test_async_processes(api, aclient):
    _routes(api)
    assert (await aclient.coding.processes(PID))[0].name == "web"
    assert (await aclient.coding.ports(PID))[0].reachable
    assert await aclient.coding.stop_process(PID, PROC["id"])


def test_cli_process_commands(wired):  # noqa: F811
    _routes(wired)
    r = invoke("process", "list", PID)
    assert r.exit_code == 0 and "a1b2c3d4e5f6" in r.stdout and "running" in r.stdout and "exit 1" in r.stdout
    r = invoke("process", "start", PID, "--name", "web", "--session", SID, "--", "npm", "run", "dev", "--port", "3000")
    assert r.exit_code == 0 and "Started a1b2c3d4e5f6 (web)" in r.stdout, r.output
    req = wired.last("POST", "/processes$")
    assert wired.json_of(req) == {"command": "npm run dev --port 3000", "name": "web"}
    assert req.url.params["session"] == SID
    r = invoke("process", "logs", PID, PROC["id"])
    assert r.exit_code == 0 and r.stdout == "ready on :3000\n"
    r = invoke("process", "stop", PID, PROC["id"])
    assert r.exit_code == 0 and "Stopped." in r.stdout
    r = invoke("ports", PID)
    assert r.exit_code == 0 and "3000" in r.stdout and "a1b2c3d4e5f6 (web)" in r.stdout


async def _fake_virelo(handler):
    """A WebSocket server standing in for Virelo's forward endpoint."""
    from websockets.asyncio.server import serve
    from websockets.datastructures import Headers
    from websockets.http11 import Response

    def auth(conn, request):
        if request.headers.get("Authorization") != f"Bearer {KEY}":
            return Response(401, "Unauthorized", Headers(), b"")
        return None

    return await serve(handler, "127.0.0.1", 0, process_request=auth)


async def _exchange(port: int, payload: bytes) -> bytes:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(payload)
    await writer.drain()
    data = await asyncio.wait_for(reader.read(), 10)
    writer.close()
    return data


async def test_forwarder_pipes_each_connection():
    seen: list[bytes] = []

    async def handler(ws):
        msg = await ws.recv()
        seen.append(msg)
        await ws.send(b"HTTP/1.0 200 OK\r\n\r\n")
        await ws.send(b"x" * 200_000)  # a large reply, in frames
        await ws.close()

    server = await _fake_virelo(handler)
    url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/forward?port=3000"
    errors: list[str] = []
    fwd = Forwarder(url, KEY, on_error=errors.append)
    local = await fwd.start("127.0.0.1", 0)
    try:
        replies = await asyncio.gather(*(_exchange(local, f"GET /{i} HTTP/1.0\r\n\r\n".encode()) for i in range(3)))
        assert all(r.startswith(b"HTTP/1.0 200 OK") and len(r) == 19 + 200_000 for r in replies)
        assert sorted(seen) == [f"GET /{i} HTTP/1.0\r\n\r\n".encode() for i in range(3)]
        assert fwd.total == 3 and errors == []
    finally:
        await fwd.close()
        server.close()


async def test_forwarder_reports_errors():
    async def nothing_listening(ws):
        await ws.send(json.dumps({"type": "error", "message": "Nothing is listening on port 3000 in the sandbox."}))
        await ws.close()

    server = await _fake_virelo(nothing_listening)
    url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/forward?port=3000"
    errors: list[str] = []
    for key, expect in ((KEY, "Nothing is listening on port 3000"), ("vk_wrong", "refused the connection (HTTP 401)")):
        fwd = Forwarder(url, key, on_error=errors.append)
        local = await fwd.start("127.0.0.1", 0)
        try:
            assert await _exchange(local, b"GET / HTTP/1.0\r\n\r\n") == b""
        finally:
            await fwd.close()
        assert expect in errors[-1], errors
    server.close()
