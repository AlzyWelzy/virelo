# SPDX-License-Identifier: AGPL-3.0-or-later
"""Minimal DNS forwarder for network-enabled sandboxes (stdlib only).

Docker points containers on user-defined networks at its embedded resolver, 127.0.0.11. That resolver is
reached through NAT rules in the container's network namespace, which gVisor's own network stack does not
use, so name resolution fails inside runsc sandboxes. sandboxd therefore runs this forwarder as the sandbox's
main process when the project has internet access: it listens on 127.0.0.11:53 (UDP and TCP) inside the
sandbox and relays queries to the upstream resolvers the administrator configured.

It only ever talks to those upstreams. If a user stops it, the sandbox's main process ends and sandboxd
recreates the sandbox on next use.
"""

from __future__ import annotations

import argparse
import asyncio
import ipaddress
import struct
import sys

LISTEN = "127.0.0.11"
TIMEOUT = 3.0


class _Once(asyncio.DatagramProtocol):
    """Takes the first upstream reply that carries the query's id."""

    def __init__(self, fut: asyncio.Future[bytes], qid: bytes) -> None:
        self.fut = fut
        self.qid = qid

    def datagram_received(self, data: bytes, _addr) -> None:  # type: ignore[override]
        if not self.fut.done() and data[:2] == self.qid:
            self.fut.set_result(data)

    def error_received(self, exc) -> None:  # type: ignore[override]
        if not self.fut.done():
            self.fut.set_exception(exc)


class UDPRelay(asyncio.DatagramProtocol):
    def __init__(self, upstreams: list[str]) -> None:
        self.upstreams = upstreams
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport) -> None:  # type: ignore[override]
        self.transport = transport

    def datagram_received(self, data: bytes, addr) -> None:  # type: ignore[override]
        if 12 <= len(data) <= 4096:
            asyncio.get_running_loop().create_task(self._answer(data, addr))

    async def _answer(self, query: bytes, addr) -> None:
        loop = asyncio.get_running_loop()
        for up in self.upstreams:
            fut: asyncio.Future[bytes] = loop.create_future()
            transport, _ = await loop.create_datagram_endpoint(
                lambda f=fut: _Once(f, query[:2]), remote_addr=(up, 53)
            )
            try:
                transport.sendto(query)
                answer = await asyncio.wait_for(fut, TIMEOUT)
            except (OSError, TimeoutError):
                continue
            finally:
                transport.close()
            if self.transport:
                self.transport.sendto(answer, addr)
            return


async def _tcp_client(upstreams: list[str], reader, writer) -> None:
    try:
        while True:
            head = await asyncio.wait_for(reader.readexactly(2), 30)
            (n,) = struct.unpack(">H", head)
            query = await asyncio.wait_for(reader.readexactly(n), 10)
            answer = None
            for up in upstreams:
                try:
                    ur, uw = await asyncio.wait_for(asyncio.open_connection(up, 53), TIMEOUT)
                    uw.write(head + query)
                    await uw.drain()
                    (m,) = struct.unpack(">H", await asyncio.wait_for(ur.readexactly(2), TIMEOUT))
                    answer = await asyncio.wait_for(ur.readexactly(m), TIMEOUT)
                    uw.close()
                    break
                except (OSError, TimeoutError, asyncio.IncompleteReadError):
                    continue
            if answer is None:
                break
            writer.write(struct.pack(">H", len(answer)) + answer)
            await writer.drain()
    except (OSError, TimeoutError, asyncio.IncompleteReadError):
        pass
    finally:
        writer.close()


async def main(upstreams: list[str]) -> None:
    loop = asyncio.get_running_loop()
    await loop.create_datagram_endpoint(lambda: UDPRelay(upstreams), local_addr=(LISTEN, 53))
    server = await asyncio.start_server(lambda r, w: _tcp_client(upstreams, r, w), LISTEN, 53)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--upstream", required=True, help="comma-separated IP addresses")
    a = p.parse_args()
    ups = [str(ipaddress.ip_address(x.strip())) for x in a.upstream.split(",") if x.strip()]
    if not ups:
        sys.exit("no upstream resolvers")
    asyncio.run(main(ups))
