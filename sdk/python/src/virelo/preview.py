# SPDX-License-Identifier: AGPL-3.0-or-later
"""Forward a port of a coding project's sandbox to this computer (`virelo preview`, docs/PREVIEWS.md).

A local TCP listener; every connection made to it (a browser opens several) gets its own WebSocket to Virelo,
which carries that connection's bytes to the same port inside the sandbox. Sandboxes have no inbound network
access: this is the only way in, and only for people who may change the project.

    from virelo import Client
    from virelo.preview import Forwarder

    c = Client()
    fwd = Forwarder(c.coding.forward_url(project_id, 3000), c.api_key)
    asyncio.run(fwd.serve("127.0.0.1", 3000))
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Callable

from virelo._core import USER_AGENT

CHUNK = 65536


class Forwarder:
    def __init__(
        self,
        url: str,
        api_key: str | None,
        *,
        on_error: Callable[[str], None] | None = None,
        on_connection: Callable[[str], None] | None = None,
        open_timeout: float = 60,
    ) -> None:
        self.url = url
        self.headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self.on_error = on_error or (lambda _m: None)
        self.on_connection = on_connection or (lambda _m: None)
        self.open_timeout = open_timeout
        self.active = 0
        self.total = 0
        self._server: asyncio.base_events.Server | None = None

    async def start(self, host: str = "127.0.0.1", port: int = 0) -> int:
        """Listen on host:port (0: any free port); returns the port."""
        self._server = await asyncio.start_server(self._handle, host, port)
        return int(self._server.sockets[0].getsockname()[1])

    async def serve(self, host: str = "127.0.0.1", port: int = 0) -> None:
        await self.start(host, port)
        assert self._server is not None
        async with self._server:
            await self._server.serve_forever()

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            with contextlib.suppress(Exception):
                await self._server.wait_closed()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        from websockets.asyncio.client import connect
        from websockets.exceptions import InvalidStatus, WebSocketException

        self.active += 1
        self.total += 1
        peer = writer.get_extra_info("peername")
        self.on_connection(f"connection from {peer[0]}:{peer[1]}" if peer else "connection")
        try:
            try:
                ws = await connect(
                    self.url,
                    additional_headers=self.headers,
                    user_agent_header=USER_AGENT,
                    max_size=1 << 20,
                    open_timeout=self.open_timeout,
                    ping_interval=30,
                    compression=None,
                )
            except InvalidStatus as e:
                self.on_error(f"Virelo refused the connection (HTTP {e.response.status_code}).")
                return
            except (OSError, WebSocketException, TimeoutError) as e:
                self.on_error(f"Could not reach Virelo: {e}")
                return
            await self._pump(reader, writer, ws)
        finally:
            self.active -= 1
            with contextlib.suppress(Exception):
                writer.close()
                await writer.wait_closed()

    async def _pump(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, ws) -> None:
        async def up() -> None:
            while True:
                data = await reader.read(CHUNK)
                if not data:
                    return
                await ws.send(data)

        async def down() -> None:
            async for msg in ws:
                if isinstance(msg, bytes):
                    writer.write(msg)
                    await writer.drain()
                else:
                    self.on_error(_error_text(msg))

        tasks = [asyncio.ensure_future(up()), asyncio.ensure_future(down())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in tasks:
                t.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await t
            with contextlib.suppress(Exception):
                await ws.close()


def _error_text(msg: str) -> str:
    try:
        data = json.loads(msg)
    except ValueError:
        return msg[:500]
    if isinstance(data, dict) and data.get("message"):
        return str(data["message"])[:500]
    return msg[:500]
