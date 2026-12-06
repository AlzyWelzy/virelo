# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the sandbox DNS forwarder (dnsfwd.py) against fake upstream resolvers on 127.0.0.1."""

from __future__ import annotations

import asyncio
import importlib.util
import socket
import struct
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("dnsfwd", Path(__file__).resolve().parents[1] / "dnsfwd.py")
dnsfwd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dnsfwd)


def query(qid: int, name: str = "example.org") -> bytes:
    q = b"".join(bytes([len(p)]) + p.encode() for p in name.split(".")) + b"\0"
    return struct.pack(">HHHHHH", qid, 0x0100, 1, 0, 0, 0) + q + struct.pack(">HH", 1, 1)


def answer_for(q: bytes, extra: int = 0) -> bytes:
    """A reply to q: same id and question, QR set, one A record, and optional padding to make it big."""
    rr = b"\xc0\x0c" + struct.pack(">HHIH", 1, 1, 60, 4) + bytes([192, 0, 2, 1])
    return q[:2] + b"\x81\x80" + struct.pack(">HHHH", 1, 1, 0, 0) + q[12:] + rr + b"\0" * extra


class Upstream:
    """UDP and TCP on the same port; either can be silent. Counts what it was asked."""

    def __init__(self, udp: bool, tcp: bool, extra: int = 0) -> None:
        self.udp_on, self.tcp_on, self.extra = udp, tcp, extra
        self.asked = {"udp": 0, "tcp": 0}

    async def start(self) -> int:
        loop = asyncio.get_running_loop()
        up = self

        class UDP(asyncio.DatagramProtocol):
            def connection_made(self, t):
                self.t = t

            def datagram_received(self, data, addr):
                up.asked["udp"] += 1
                if up.udp_on:
                    self.t.sendto(answer_for(data, up.extra), addr)

        async def tcp(reader, writer):
            try:
                (n,) = struct.unpack(">H", await reader.readexactly(2))
                q = await reader.readexactly(n)
                up.asked["tcp"] += 1
                if up.tcp_on:
                    a = answer_for(q, up.extra)
                    writer.write(struct.pack(">H", len(a)) + a)
                    await writer.drain()
            finally:
                writer.close()

        # One port number for both: find a free TCP port, then bind UDP to the same number.
        for _ in range(20):
            self.server = await asyncio.start_server(tcp, "127.0.0.1", 0)
            port = self.server.sockets[0].getsockname()[1]
            try:
                self.udp, _ = await loop.create_datagram_endpoint(UDP, local_addr=("127.0.0.1", port))
                return port
            except OSError:
                self.server.close()
        raise RuntimeError("no free port")

    def close(self) -> None:
        self.server.close()
        self.udp.close()


async def ask_udp(port: int, q: bytes) -> bytes:
    loop = asyncio.get_running_loop()
    fut = loop.create_future()

    class C(asyncio.DatagramProtocol):
        def datagram_received(self, data, addr):
            if not fut.done():
                fut.set_result(data)

    t, _ = await loop.create_datagram_endpoint(C, remote_addr=("127.0.0.1", port))
    try:
        t.sendto(q)
        return await asyncio.wait_for(fut, 8)
    finally:
        t.close()


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as u:
        u.bind(("127.0.0.1", 0))
        return u.getsockname()[1]


async def run(upstream: Upstream, fn, monkeypatch) -> None:
    port = await upstream.start()
    monkeypatch.setattr(dnsfwd, "UPSTREAM_PORT", port)
    monkeypatch.setattr(dnsfwd, "UDP_TIMEOUT", 0.3)
    listen = free_port()
    task = asyncio.create_task(dnsfwd.main(["127.0.0.1"], "127.0.0.1", listen))
    await asyncio.sleep(0.1)
    try:
        await fn(listen)
    finally:
        task.cancel()
        upstream.close()


def test_udp_answered_over_udp(monkeypatch):
    up = Upstream(udp=True, tcp=True)

    async def check(port):
        q = query(0x1111)
        assert await ask_udp(port, q) == answer_for(q)
        assert up.asked == {"udp": 1, "tcp": 0}

    asyncio.run(run(up, check, monkeypatch))


def test_udp_blocked_falls_back_to_tcp_then_prefers_tcp(monkeypatch):
    up = Upstream(udp=False, tcp=True)

    async def check(port):
        q = query(0x2222)
        assert await ask_udp(port, q) == answer_for(q)
        assert up.asked == {"udp": 1, "tcp": 1}
        q2 = query(0x3333, "example.com")
        assert await ask_udp(port, q2) == answer_for(q2)
        assert up.asked == {"udp": 1, "tcp": 2}  # straight to TCP the second time

    asyncio.run(run(up, check, monkeypatch))


def test_large_answer_is_truncated_for_udp(monkeypatch):
    up = Upstream(udp=False, tcp=True, extra=2000)

    async def check(port):
        q = query(0x4444)
        a = await ask_udp(port, q)
        assert a[:2] == q[:2] and a[2] & 0x02  # same id, TC set
        assert struct.unpack(">HHHH", a[4:12]) == (1, 0, 0, 0)
        assert a[12:] == q[12:]  # just the question
        # Over TCP the client gets the whole answer.
        r, w = await asyncio.open_connection("127.0.0.1", port)
        w.write(struct.pack(">H", len(q)) + q)
        await w.drain()
        (n,) = struct.unpack(">H", await r.readexactly(2))
        assert await r.readexactly(n) == answer_for(q, 2000)
        w.close()

    asyncio.run(run(up, check, monkeypatch))


def test_nothing_answers(monkeypatch):
    up = Upstream(udp=False, tcp=False)

    async def check(port):
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(ask_udp(port, query(0x5555)), 2)

    asyncio.run(run(up, check, monkeypatch))
