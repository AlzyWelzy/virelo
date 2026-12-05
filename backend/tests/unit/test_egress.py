# SPDX-License-Identifier: AGPL-3.0-or-later
"""The egress proxy (virelo.egress): its address policy, the CONNECT tunnel, and the guarded HTTP transports
dialling through it (and failing closed when it is configured but unreachable)."""

from __future__ import annotations

import asyncio
import ipaddress

import httpcore
import httpx
import pytest

from virelo.agents import tools
from virelo.config import get_settings
from virelo.egress import client
from virelo.egress.proxy import EgressProxy, Policy, parse_nets, parse_target


class Open(Policy):
    """Allows everything (the tests' upstream servers listen on loopback, which the real policy refuses)."""

    def refusal(self, ip: str) -> str | None:
        return None


@pytest.fixture
def use_proxy(monkeypatch):
    def set_(addr: str) -> None:
        monkeypatch.setenv("VIRELO_EGRESS_PROXY", addr)
        get_settings.cache_clear()

    yield set_
    monkeypatch.delenv("VIRELO_EGRESS_PROXY", raising=False)
    get_settings.cache_clear()


async def start(proxy: EgressProxy) -> tuple[asyncio.Server, str]:
    server = await proxy.serve("127.0.0.1", 0)
    return server, f"127.0.0.1:{server.sockets[0].getsockname()[1]}"


async def echo_server() -> tuple[asyncio.Server, int]:
    async def handle(r, w):
        while data := await r.read(1024):
            w.write(data.upper())
            await w.drain()
        w.close()

    s = await asyncio.start_server(handle, "127.0.0.1", 0)
    return s, s.sockets[0].getsockname()[1]


def test_policy():
    p = Policy(own=lambda: (ipaddress.ip_network("172.22.0.0/16"),))
    assert p.refusal("93.184.215.14") is None  # public
    assert p.refusal("2606:4700::1111") is None
    assert p.refusal("192.168.1.20") is None  # the operator's LAN
    for ip in ("127.0.0.1", "::1", "169.254.169.254", "0.0.0.0", "100.64.0.1", "::ffff:127.0.0.1",
               "64:ff9b::a9fe:a9fe", "172.20.0.5", "172.22.0.9", "224.0.0.1", "fd00:ec2::254"):  # fmt: skip
        assert p.refusal(ip), ip  # loopback, metadata, CGNAT, mapped/NAT64 forms, Docker networks, multicast
    assert Policy(allow_lan=False).refusal("192.168.1.20") == (
        "192.168.1.20 is a private address and LAN destinations are disabled"
    )
    assert Policy(blocked=parse_nets("")).refusal("172.20.0.5") is None  # unblocked: then it is just LAN
    assert parse_nets("10.1.0.0/16, 172.16.0.0/12") == (
        ipaddress.ip_network("10.1.0.0/16"),
        ipaddress.ip_network("172.16.0.0/12"),
    )


def test_parse_target():
    assert parse_target("1.2.3.4:443") == ("1.2.3.4", 443)
    assert parse_target("[2001:db8::1]:8443") == ("2001:db8::1", 8443)
    assert parse_target("example.org:80") == ("example.org", 80)
    for bad in ("example.org", "1.2.3.4:0", "1.2.3.4:70000", ":443", "[::1]"):
        with pytest.raises(ValueError):
            parse_target(bad)
    assert client.connect_target("2001:db8::1", 443) == "[2001:db8::1]:443"


async def test_tunnel_through_the_proxy(use_proxy):
    up, port = await echo_server()
    server, addr = await start(EgressProxy(Open()))
    use_proxy(addr)
    async with server, up:
        stream = await client.dial(
            httpcore.AnyIOBackend(), "127.0.0.1", port, error=httpcore.ConnectError, timeout=5
        )
        await stream.write(b"hello", timeout=5)
        assert await stream.read(100, timeout=5) == b"HELLO"
        await stream.aclose()


async def test_refusal_reason_reaches_the_client(use_proxy):
    up, port = await echo_server()
    server, addr = await start(EgressProxy(Policy()))
    use_proxy(addr)
    async with server, up:
        with pytest.raises(
            httpcore.ConnectError, match="Refused by the egress proxy: 127.0.0.1 is an internal"
        ):
            await client.dial(
                httpcore.AnyIOBackend(), "127.0.0.1", port, error=httpcore.ConnectError, timeout=5
            )


async def test_names_are_resolved_and_checked_by_the_proxy():
    async def resolver(host, port):
        return {"good.example": ["93.184.215.14"], "rebind.example": ["93.184.215.14", "10.0.0.1"],
                "meta.example": ["169.254.169.254"]}[host]  # fmt: skip

    server, addr = await start(EgressProxy(Policy(allow_lan=False), resolver=resolver))
    host, port = addr.split(":")
    async with server:
        for name in ("rebind.example", "meta.example"):
            r, w = await asyncio.open_connection(host, int(port))
            w.write(f"CONNECT {name}:443 HTTP/1.1\r\n\r\n".encode())
            assert (await r.read(200)).startswith(b"HTTP/1.1 403"), name
            w.close()


async def test_only_connect_and_bounded_headers():
    server, addr = await start(EgressProxy(Open()))
    host, port = addr.split(":")
    async with server:
        r, w = await asyncio.open_connection(host, int(port))
        w.write(b"GET http://example.org/ HTTP/1.1\r\nHost: example.org\r\n\r\n")
        assert (await r.read(200)).startswith(b"HTTP/1.1 405")
        w.close()
        r, w = await asyncio.open_connection(host, int(port))
        w.write(b"CONNECT 1.2.3.4:443 HTTP/1.1\r\nX: " + b"a" * 9000 + b"\r\n\r\n")
        assert (await r.read(200)).startswith(b"HTTP/1.1 400")
        w.close()
        r, w = await asyncio.open_connection(host, int(port))
        w.write(b"GET /health HTTP/1.1\r\n\r\n")
        assert (await r.read(200)).startswith(b"HTTP/1.1 200 OK")
        w.close()


async def test_connection_limit():
    proxy = EgressProxy(Open(), max_connections=0)
    server, addr = await start(proxy)
    host, port = addr.split(":")
    async with server:
        r, w = await asyncio.open_connection(host, int(port))
        w.write(b"CONNECT 1.2.3.4:443 HTTP/1.1\r\n\r\n")
        assert (await r.read(200)).startswith(b"HTTP/1.1 503")
        w.close()


async def test_fails_closed_when_the_proxy_is_down(use_proxy):
    s = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
    port = s.sockets[0].getsockname()[1]
    s.close()
    await s.wait_closed()
    use_proxy(f"127.0.0.1:{port}")
    with pytest.raises(httpcore.ConnectError, match="egress proxy .* is not reachable"):
        await client.dial(
            httpcore.AnyIOBackend(), "93.184.215.14", 443, error=httpcore.ConnectError, timeout=5
        )


async def test_direct_without_a_proxy(use_proxy):
    use_proxy("")
    up, port = await echo_server()
    async with up:
        stream = await client.dial(
            httpcore.AnyIOBackend(), "127.0.0.1", port, error=httpcore.ConnectError, timeout=5
        )
        await stream.write(b"x", timeout=5)
        assert await stream.read(10, timeout=5) == b"X"
        await stream.aclose()


async def test_guarded_http_client_goes_through_the_proxy(use_proxy, monkeypatch):
    async def http(r, w):
        await r.readuntil(b"\r\n\r\n")
        w.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok"
        )
        await w.drain()
        w.close()

    up = await asyncio.start_server(http, "127.0.0.1", 0)
    port = up.sockets[0].getsockname()[1]
    proxy = EgressProxy(Open())
    seen = []
    original = proxy.handle

    async def handle(r, w):
        seen.append(1)
        await original(r, w)

    proxy.handle = handle  # type: ignore[method-assign]
    server, addr = await start(proxy)
    use_proxy(addr)

    async def resolve_public(host):  # the app-level check, as if the name were public
        return ["127.0.0.1"]

    monkeypatch.setattr(tools, "_resolve_public", resolve_public)
    async with server, up, httpx.AsyncClient(transport=tools._public_transport()) as c:
        r = await c.get(f"http://site.example:{port}/")
    assert r.text == "ok" and seen == [1]
