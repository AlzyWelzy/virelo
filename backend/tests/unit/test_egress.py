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
from virelo.egress.proxy import (
    DnsRoutes,
    EgressProxy,
    Policy,
    host_allowed,
    origin_request,
    parse_hosts,
    parse_nets,
    parse_ports,
    parse_target,
    parse_upstreams,
    serve_dns,
)


class Open(Policy):
    """Allows everything (the tests' upstream servers listen on loopback, which the real policy refuses)."""

    def refusal(self, ip: str, sandbox: bool = False) -> str | None:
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
            w.write(f"CONNECT {name}:443 HTTP/1.1\r\nX-Virelo-Egress: checked\r\n\r\n".encode())
            reply = await r.read(200)
            assert reply.startswith(b"HTTP/1.1 403") and b"allowlist" not in reply, name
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


def test_unchecked_clients_get_only_infrastructure_hosts():
    p = Policy(infra=parse_hosts("huggingface.co,*.hf.co, PyPI.org."))
    assert p.target_refusal("huggingface.co", checked=False) is None
    assert p.target_refusal("cas-bridge.xethub.hf.co", checked=False) is None
    assert p.target_refusal("pypi.org", checked=False) is None
    assert "allowlist" in p.target_refusal("example.com", checked=False)
    assert "allowlist" in p.target_refusal("hf.co.evil.example", checked=False)
    assert "allowlist" in p.target_refusal("evilhf.co", checked=False)
    assert "address check" in p.target_refusal("93.184.215.14", checked=False)
    assert p.target_refusal("93.184.215.14", checked=True) is None
    assert p.target_refusal("example.com", checked=True) is None
    assert not host_allowed("hf.co", parse_hosts("*.hf.co"))


async def test_unchecked_connect_names_an_allowed_host():
    async def resolver(host, port):
        return ["93.184.215.14"]

    server, addr = await start(EgressProxy(Policy(infra=("allowed.example",)), resolver=resolver))
    host, port = addr.split(":")
    async with server:
        for target, ok in (("other.example:443", False), ("93.184.215.14:443", False)):
            r, w = await asyncio.open_connection(host, int(port))
            w.write(f"CONNECT {target} HTTP/1.1\r\n\r\n".encode())
            reply = await r.read(300)
            assert reply.startswith(b"HTTP/1.1 403") and b"X-Egress-Reason" in reply, target
            w.close()


async def test_sync_tunnel_for_smtp(use_proxy):
    up, port = await echo_server()
    server, addr = await start(EgressProxy(Open()))
    use_proxy(addr)
    async with server, up:

        def run() -> bytes:
            sock = client.open_tunnel("127.0.0.1", port, 5, checked=True)
            try:
                sock.sendall(b"ehlo")
                return sock.recv(10)
            finally:
                sock.close()

        assert await asyncio.to_thread(run) == b"EHLO"

        def refused() -> None:
            client.open_tunnel("127.0.0.1", port, 5)  # unchecked address target

        with pytest.raises(OSError, match="needs the caller's own address check"):
            await asyncio.to_thread(refused)


async def test_dns_relay_forwards_udp_and_tcp():
    loop = asyncio.get_running_loop()

    class Upstream(asyncio.DatagramProtocol):
        def connection_made(self, t):
            self.t = t

        def datagram_received(self, data, addr):
            self.t.sendto(b"answer:" + data, addr)

    async def tcp_up(r, w):
        w.write(b"tcp:" + await r.read(100))
        await w.drain()
        w.close()

    # The upstream and the relay each need one port for both UDP and TCP; a port free for one protocol can be
    # taken for the other (or taken again between probing and binding), so try a few.
    for _ in range(20):
        ut, _ = await loop.create_datagram_endpoint(Upstream, local_addr=("127.0.0.1", 0))
        uport = ut.get_extra_info("sockname")[1]
        try:
            tserver = await asyncio.start_server(tcp_up, "127.0.0.1", uport)
            break
        except OSError:
            ut.close()
    for _ in range(20):
        probe = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
        lport = probe.sockets[0].getsockname()[1]
        probe.close()
        await probe.wait_closed()
        try:
            transport, server = await serve_dns(f"127.0.0.1:{lport}", f"127.0.0.1:{uport}")
            break
        except OSError:
            continue
    try:
        got: asyncio.Future = loop.create_future()

        class Client(asyncio.DatagramProtocol):
            def datagram_received(self, data, addr):
                got.set_result(data)

        ct, _ = await loop.create_datagram_endpoint(Client, remote_addr=("127.0.0.1", lport))
        ct.sendto(b"q1")
        assert await asyncio.wait_for(got, 5) == b"answer:q1"
        ct.close()
        r, w = await asyncio.open_connection("127.0.0.1", lport)
        w.write(b"q2")
        await w.drain()
        assert await asyncio.wait_for(r.read(100), 5) == b"tcp:q2"
        w.close()
    finally:
        transport.close()
        server.close()
        tserver.close()
        ut.close()


async def test_smtp_goes_through_the_proxy_to_a_checked_address(use_proxy, monkeypatch):
    from virelo.services import email as email_service

    async def smtp(r, w):
        w.write(b"220 mail.example ESMTP\r\n")
        await w.drain()
        await r.readline()  # EHLO
        w.write(b"250 mail.example\r\n")
        await w.drain()
        await r.readline()  # QUIT
        w.write(b"221 bye\r\n")
        await w.drain()
        w.close()

    up = await asyncio.start_server(smtp, "127.0.0.1", 0)
    port = up.sockets[0].getsockname()[1]
    seen: list[str] = []

    class Record(Open):
        def target_refusal(
            self, host: str, checked: bool, port: int = 443, sandbox: bool = False
        ) -> str | None:
            seen.append(f"{host}:{checked}")
            return None

    server, addr = await start(EgressProxy(Record()))
    use_proxy(addr)
    monkeypatch.setattr(email_service, "classify", lambda ip: "public")
    async with server, up:

        def run() -> None:
            s = email_service._SMTP("127.0.0.1", port, timeout=5)
            s.ehlo()
            s.quit()

        await asyncio.to_thread(run)
    assert seen == ["127.0.0.1:True"]
    monkeypatch.setattr(email_service, "classify", lambda ip: None)
    with pytest.raises(OSError, match="internal or reserved"):
        email_service._smtp_socket("127.0.0.1", 25, 5)


async def test_private_hosts_go_through_the_proxy_unless_they_are_own_containers(use_proxy, monkeypatch):
    from virelo.security import outbound

    up, port = await echo_server()
    seen: list[str] = []

    class Record(Open):
        def target_refusal(
            self, host: str, checked: bool, port: int = 443, sandbox: bool = False
        ) -> str | None:
            seen.append(host)
            return None

    server, addr = await start(EgressProxy(Record()))
    use_proxy(addr)
    async with server, up:
        monkeypatch.setattr(outbound, "own_networks", lambda: ())
        s = await client.dial_private(httpcore.AnyIOBackend(), "127.0.0.1", port, error=httpcore.ConnectError)
        await s.aclose()
        assert seen == ["127.0.0.1"]  # a LAN host: through the proxy
        monkeypatch.setattr(outbound, "own_networks", lambda: (ipaddress.ip_network("127.0.0.0/8"),))
        s = await client.dial_private(httpcore.AnyIOBackend(), "127.0.0.1", port, error=httpcore.ConnectError)
        await s.aclose()
        assert seen == ["127.0.0.1"]  # one of Virelo's own containers: direct


# ---------------------------------------------------------------- code sandboxes

SANDBOX_NETS = parse_nets("127.0.0.0/8")  # the tests' clients connect from loopback


def test_sandbox_policy():
    p = Policy(own=lambda: (), sandbox_nets=parse_nets("10.253.64.0/18"))
    assert p.is_sandbox("10.253.64.3") and p.is_sandbox("::ffff:10.253.70.3")
    assert not p.is_sandbox("10.253.53.7") and not p.is_sandbox(None) and not Policy().is_sandbox("10.0.0.1")
    # any host name, any port but mail; the checked header changes nothing for a sandbox
    assert p.target_refusal("example.org", checked=False, port=443, sandbox=True) is None
    assert p.target_refusal("93.184.215.14", checked=True, port=8080, sandbox=True) is None
    assert "port 25" in (p.target_refusal("smtp.example.org", checked=True, port=25, sandbox=True) or "")
    assert p.target_refusal("example.org", checked=False) is not None  # not a sandbox: allowlist only
    # sandboxes reach public addresses only, even when the LAN is allowed for Virelo's own clients
    assert p.refusal("93.184.215.14", sandbox=True) is None
    assert "public internet" in (p.refusal("192.168.1.20", sandbox=True) or "")
    assert p.refusal("192.168.1.20") is None
    # nobody reaches a sandbox network through the proxy
    assert p.refusal("10.253.64.3") and p.refusal("10.253.64.3", sandbox=True)
    assert parse_ports("25, 465") == frozenset({25, 465}) and parse_ports("") == frozenset()


async def sandbox_connect(addr: str, target: str, extra: str = "") -> bytes:
    host, port = addr.split(":")
    r, w = await asyncio.open_connection(host, int(port))
    w.write(f"CONNECT {target} HTTP/1.1\r\n{extra}\r\n".encode())
    reply = await r.read(300)
    w.close()
    return reply


async def test_sandbox_any_public_host_but_never_private():
    async def resolver(host, port):
        return {"pypi.example": ["93.184.215.14"], "nas.example": ["192.168.1.5"]}.get(host, [host])

    policy = Policy(own=lambda: (), sandbox_nets=SANDBOX_NETS)  # LAN allowed for Virelo's own clients
    server, addr = await start(EgressProxy(policy, resolver=resolver))
    async with server:
        refused = await sandbox_connect(addr, "nas.example:443", "X-Virelo-Egress: checked\r\n")
        assert refused.startswith(b"HTTP/1.1 403") and b"public internet" in refused
        refused = await sandbox_connect(addr, "192.168.1.5:443", "X-Virelo-Egress: checked\r\n")
        assert refused.startswith(b"HTTP/1.1 403")
        assert b"port 25" in await sandbox_connect(addr, "pypi.example:25")


async def test_sandbox_tunnel_to_any_host():
    up, port = await echo_server()

    async def resolver(host, p):
        return ["127.0.0.1"]

    server, addr = await start(EgressProxy(Open(sandbox_nets=SANDBOX_NETS), resolver=resolver))
    host, pport = addr.split(":")
    async with server, up:
        r, w = await asyncio.open_connection(host, int(pport))
        w.write(f"CONNECT some-registry.example:{port} HTTP/1.1\r\n\r\n".encode())
        assert (await r.readuntil(b"\r\n\r\n")).startswith(b"HTTP/1.1 200")
        w.write(b"hi")
        assert await r.read(10) == b"HI"
        w.close()


async def test_sandbox_plain_http_is_forwarded_one_request_per_connection():
    seen: list[bytes] = []

    async def origin(r, w):
        seen.append(await r.readuntil(b"\r\n\r\n"))
        seen.append(await r.readexactly(4))
        w.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
        await w.drain()
        w.close()

    up = await asyncio.start_server(origin, "127.0.0.1", 0)
    port = up.sockets[0].getsockname()[1]
    server, addr = await start(EgressProxy(Open(sandbox_nets=SANDBOX_NETS)))
    host, pport = addr.split(":")
    async with server, up:
        r, w = await asyncio.open_connection(host, int(pport))
        w.write(
            f"POST http://127.0.0.1:{port}/simple/pkg/?x=1 HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
            "Proxy-Connection: keep-alive\r\nProxy-Authorization: Basic eDp5\r\nX-Virelo-Egress: checked\r\n"
            "Content-Length: 4\r\n\r\nbody".encode()
        )
        reply = await r.read(500)
        w.close()
    assert reply.startswith(b"HTTP/1.1 200") and reply.endswith(b"ok")
    head = seen[0].decode()
    assert head.startswith("POST /simple/pkg/?x=1 HTTP/1.1\r\n")
    assert "Connection: close" in head and "Proxy-" not in head and "X-Virelo" not in head
    assert f"Host: 127.0.0.1:{port}" in head and seen[1] == b"body"


async def test_plain_http_only_for_sandboxes():
    server, addr = await start(EgressProxy(Open()))  # no sandbox networks: loopback is a Virelo client
    host, port = addr.split(":")
    async with server:
        r, w = await asyncio.open_connection(host, int(port))
        w.write(b"GET http://example.org/ HTTP/1.1\r\nHost: example.org\r\n\r\n")
        assert (await r.read(200)).startswith(b"HTTP/1.1 405")
        w.close()


def test_origin_request():
    head = b"GET http://example.org/a HTTP/1.1\r\nAccept: */*\r\nConnection: keep-alive\r\n\r\n"
    host, port, req = origin_request(head, "GET", "http://example.org/a", "HTTP/1.1")
    assert (host, port) == ("example.org", 80)
    assert req == b"GET /a HTTP/1.1\r\nHost: example.org\r\nAccept: */*\r\nConnection: close\r\n\r\n"
    assert origin_request(b"x\r\n\r\n", "GET", "http://[2001:db8::1]:8080", "HTTP/1.0")[:2] == (
        "2001:db8::1",
        8080,
    )
    for bad in ("http://user:pw@example.org/", "http:///x", "http://example.org:99999/"):
        with pytest.raises(ValueError):
            origin_request(b"x\r\n\r\n", "GET", bad, "HTTP/1.1")


def test_dns_routes():
    routes = DnsRoutes(
        (("127.0.0.11", 53),), parse_nets("10.253.64.0/18"), parse_upstreams("9.9.9.9, [2620:fe::fe]:53")
    )
    assert routes.for_peer("10.253.64.3") == (("9.9.9.9", 53), ("2620:fe::fe", 53))
    assert routes.for_peer("10.253.53.7") == (("127.0.0.11", 53),)
    assert DnsRoutes((("127.0.0.11", 53),)).for_peer("10.253.64.3") == (("127.0.0.11", 53),)
