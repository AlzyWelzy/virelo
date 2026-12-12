# SPDX-License-Identifier: AGPL-3.0-or-later
"""Minimal DNS forwarder for network-enabled sandboxes (stdlib only).

Docker points containers on user-defined networks at its embedded resolver, 127.0.0.11. That resolver is
reached through NAT rules in the container's network namespace, which gVisor's own network stack does not
use, so name resolution fails inside runsc sandboxes. sandboxd therefore runs this forwarder as the sandbox's
main process when the project has internet access: it listens on 127.0.0.11:53 (UDP and TCP) inside the
sandbox and relays queries to the egress proxy's DNS relay on the project's network, which asks the public
resolvers the administrator configured (VIRELO_SANDBOX_DNS).

Some networks drop DNS over UDP to some resolvers while TCP gets through. A query that no upstream answers
over UDP is therefore asked again over TCP, and after that the forwarder goes straight to TCP for a while.
An answer too large for a UDP reply is sent truncated (TC set), so the client asks again over TCP.

It only ever talks to those upstreams. If a user stops it, the sandbox's main process ends and sandboxd
recreates the sandbox on next use.
"""

from __future__ import annotations

import argparse
import asyncio
import ipaddress
import struct
import sys
import time

LISTEN = "127.0.0.11"
PORT = 53
UPSTREAM_PORT = 53
TIMEOUT = 3.0
UDP_TIMEOUT = 1.5  # per upstream, so that UDP and then TCP fit in a client's first 5-second wait
TCP_FIRST_S = 300.0  # after UDP failed and TCP worked, use TCP first for this long
MAX_UDP_ANSWER = 1232  # bytes; larger answers go back truncated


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


async def _ask_udp(up: str, query: bytes) -> bytes | None:
    loop = asyncio.get_running_loop()
    fut: asyncio.Future[bytes] = loop.create_future()
    try:
        transport, _ = await loop.create_datagram_endpoint(
            lambda: _Once(fut, query[:2]), remote_addr=(up, UPSTREAM_PORT)
        )
    except OSError:
        return None
    try:
        transport.sendto(query)
        return await asyncio.wait_for(fut, UDP_TIMEOUT)
    except (OSError, TimeoutError):
        return None
    finally:
        transport.close()


async def _ask_tcp(up: str, query: bytes) -> bytes | None:
    try:
        ur, uw = await asyncio.wait_for(asyncio.open_connection(up, UPSTREAM_PORT), TIMEOUT)
    except (OSError, TimeoutError):
        return None
    try:
        uw.write(struct.pack(">H", len(query)) + query)
        await uw.drain()
        (m,) = struct.unpack(">H", await asyncio.wait_for(ur.readexactly(2), TIMEOUT))
        answer = await asyncio.wait_for(ur.readexactly(m), TIMEOUT)
        return answer if answer[:2] == query[:2] else None
    except (OSError, TimeoutError, asyncio.IncompleteReadError):
        return None
    finally:
        uw.close()


def _truncated(query: bytes, answer: bytes) -> bytes:
    """The answer's header with TC set and only the question: tells the client to ask over TCP."""
    end = 12
    try:
        while query[end]:
            end += query[end] + 1
        end += 5  # the root label, then QTYPE and QCLASS
    except IndexError:
        end = 12
    qd = 1 if end > 12 and end <= len(query) else 0
    flags = (answer[2] | 0x02).to_bytes(1, "big") + answer[3:4]
    return answer[:2] + flags + struct.pack(">HHHH", qd, 0, 0, 0) + (query[12:end] if qd else b"")


class UDPRelay(asyncio.DatagramProtocol):
    def __init__(self, upstreams: list[str]) -> None:
        self.upstreams = upstreams
        self.transport: asyncio.DatagramTransport | None = None
        self.tcp_until = 0.0

    def connection_made(self, transport) -> None:  # type: ignore[override]
        self.transport = transport

    def datagram_received(self, data: bytes, addr) -> None:  # type: ignore[override]
        if 12 <= len(data) <= 4096:
            asyncio.get_running_loop().create_task(self._answer(data, addr))

    async def _answer(self, query: bytes, addr) -> None:
        answer = await self.resolve(query)
        if answer is None or not self.transport:
            return
        if len(answer) > MAX_UDP_ANSWER:
            answer = _truncated(query, answer)
        self.transport.sendto(answer, addr)

    async def resolve(self, query: bytes) -> bytes | None:
        tcp_first = time.monotonic() < self.tcp_until
        for proto in ("tcp", "udp") if tcp_first else ("udp", "tcp"):
            for up in self.upstreams:
                answer = await (_ask_tcp if proto == "tcp" else _ask_udp)(up, query)
                if answer is not None:
                    if proto == "tcp" and not tcp_first:
                        self.tcp_until = time.monotonic() + TCP_FIRST_S
                    elif proto == "udp" and tcp_first:
                        self.tcp_until = 0.0
                    return answer
        return None


async def _tcp_client(upstreams: list[str], reader, writer) -> None:
    try:
        while True:
            head = await asyncio.wait_for(reader.readexactly(2), 30)
            (n,) = struct.unpack(">H", head)
            query = await asyncio.wait_for(reader.readexactly(n), 10)
            answer = None
            for up in upstreams:
                answer = await _ask_tcp(up, query)
                if answer is not None:
                    break
            if answer is None:
                break
            writer.write(struct.pack(">H", len(answer)) + answer)
            await writer.drain()
    except (OSError, TimeoutError, asyncio.IncompleteReadError):
        pass
    finally:
        writer.close()


async def main(upstreams: list[str], listen: str = LISTEN, port: int = PORT) -> None:
    loop = asyncio.get_running_loop()
    await loop.create_datagram_endpoint(lambda: UDPRelay(upstreams), local_addr=(listen, port))
    server = await asyncio.start_server(lambda r, w: _tcp_client(upstreams, r, w), listen, port)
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
