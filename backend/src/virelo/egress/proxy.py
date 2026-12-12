# SPDX-License-Identifier: AGPL-3.0-or-later
"""virelo-egress: the proxy every SSRF-guarded outbound connection goes through (docs/security.md#egress-proxy).

A plain-TCP CONNECT proxy. It accepts only `CONNECT host:port` (and `GET /health`), resolves the host, and refuses any address that
is not public internet or the operator's own LAN (the same rule as `security/outbound.py`): loopback,
link-local, cloud metadata, reserved and special ranges, its own networks, and the blocked networks
(`VIRELO_EGRESS_BLOCKED_NETS`, by default Docker's 172.16.0.0/12, so the host's addresses on Virelo's other
Docker networks cannot be used to reach it). It then connects to the address it checked and copies bytes both
ways. It does not look inside https connections and logs only destination, size and duration.

It runs in its own container on two networks: `egress` (internet) and the internal `outbound` network shared
with the api and the worker. Not being on `backend`, it cannot reach the database, the model servers or any
other internal service, whatever an address check says.

Settings (environment):
  VIRELO_EGRESS_LISTEN           host:port to listen on (default 0.0.0.0:3128)
  VIRELO_EGRESS_ALLOW_LAN        allow private LAN addresses (outgoing webhooks to a NAS, ...), default true
  VIRELO_EGRESS_BLOCKED_NETS     comma-separated networks refused in addition (default 172.16.0.0/12)
  VIRELO_EGRESS_MAX_CONNECTIONS  concurrent tunnels (default 256)
  VIRELO_EGRESS_IDLE_SECONDS     close a tunnel idle this long (default 300)
  VIRELO_EGRESS_INFRA_HOSTS      host names any client may reach without its own address check (comma-separated,
                                 "*.example.org" matches subdomains; default: model hubs, GitHub, PyPI, mail APIs)
  VIRELO_EGRESS_DNS_LISTEN       host:port for the DNS relay (default off; compose sets 0.0.0.0:53)
  VIRELO_EGRESS_DNS_UPSTREAM     resolver the relay forwards to (default Docker's 127.0.0.11:53)
  VIRELO_EGRESS_SANDBOX_NETS     networks code sandboxes connect from (default off; compose sets sandboxd's pool)
  VIRELO_EGRESS_SANDBOX_DNS      resolvers for sandbox DNS queries (default 9.9.9.9,149.112.112.112)
  VIRELO_EGRESS_SANDBOX_BLOCKED_PORTS  ports sandboxes may not connect to (default 25: no direct mail)

Three kinds of client use it. Virelo's guarded clients have already resolved and checked the address and send
`X-Virelo-Egress: checked` with `CONNECT ip:port`; the proxy checks the address again and connects. Everything
else (a library honouring HTTPS_PROXY, the model downloader, SMTP) gets only the infrastructure host names: the
target must be a name on the list, and its addresses must still pass the address rule.

Code sandboxes whose project has internet access connect from VIRELO_EGRESS_SANDBOX_NETS (sandboxd gives each such
project its own internal network shared only with this proxy). They may name any host and use CONNECT or plain
`GET http://...`, but only public addresses are reached: never the LAN, never an internal or blocked address,
whatever header they send. Their DNS queries go to public resolvers, not Docker's (which knows the stack's
container names).

The api, the worker and migrate sit only on internal networks, so the proxy is their one way out; the DNS relay
lets them resolve names (Docker's resolver cannot reach upstream DNS from an internal-only network).
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import os
import signal
import socket
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from virelo.security.outbound import Net, classify, own_networks

log = logging.getLogger("virelo.egress")

CONNECT_TIMEOUT = 10.0
HEADER_TIMEOUT = 10.0
MAX_HEADER = 8192


def _env(name: str, default: str) -> str:
    return os.environ.get(f"VIRELO_EGRESS_{name}", default).strip()


def parse_nets(value: str) -> tuple[Net, ...]:
    return tuple(ipaddress.ip_network(x.strip(), strict=False) for x in value.split(",") if x.strip())


DEFAULT_INFRA_HOSTS = (
    "huggingface.co,*.huggingface.co,hf.co,*.hf.co,github.com,*.github.com,*.githubusercontent.com,ghcr.io,"
    "pypi.org,files.pythonhosted.org,api.resend.com,api.brevo.com"
)
CHECKED_HEADER = "x-virelo-egress"


def parse_hosts(value: str) -> tuple[str, ...]:
    return tuple(x.strip().lower().rstrip(".") for x in value.split(",") if x.strip())


def host_allowed(host: str, patterns: tuple[str, ...]) -> bool:
    host = host.lower().rstrip(".")
    for p in patterns:
        if p.startswith("*."):
            if host.endswith(p[1:]) and len(host) > len(p) - 1:
                return True
        elif host == p:
            return True
    return False


@dataclass
class Policy:
    allow_lan: bool = True
    blocked: tuple[Net, ...] = field(default_factory=lambda: parse_nets("172.16.0.0/12"))
    own: Callable[[], tuple[Net, ...]] = own_networks
    infra: tuple[str, ...] = field(default_factory=lambda: parse_hosts(DEFAULT_INFRA_HOSTS))
    sandbox_nets: tuple[Net, ...] = ()
    sandbox_blocked_ports: frozenset[int] = frozenset({25})

    def __post_init__(self) -> None:
        # Nobody reaches a sandbox through the proxy, whatever the LAN setting.
        self.blocked = tuple(dict.fromkeys(self.blocked + self.sandbox_nets))

    @classmethod
    def from_env(cls) -> Policy:
        return cls(
            allow_lan=_env("ALLOW_LAN", "true").lower() in ("1", "true", "yes", "on"),
            blocked=parse_nets(_env("BLOCKED_NETS", "172.16.0.0/12")),
            infra=parse_hosts(_env("INFRA_HOSTS", DEFAULT_INFRA_HOSTS)),
            sandbox_nets=parse_nets(_env("SANDBOX_NETS", "")),
            sandbox_blocked_ports=parse_ports(_env("SANDBOX_BLOCKED_PORTS", "25")),
        )

    def is_sandbox(self, peer: str | None) -> bool:
        return in_nets(peer, self.sandbox_nets)

    def target_refusal(self, host: str, checked: bool, port: int = 443, sandbox: bool = False) -> str | None:
        """Sandboxes may name any host (but not every port); unchecked clients may only name an infrastructure
        host; checked ones may name any address."""
        if sandbox:
            if port in self.sandbox_blocked_ports:
                return f"port {port} is closed to code sandboxes"
            return None
        if checked:
            return None
        try:
            ipaddress.ip_address(host)
            return "an address target needs the caller's own address check"
        except ValueError:
            pass
        if host_allowed(host, self.infra):
            return None
        return f"{host} is not on the egress allowlist (VIRELO_EGRESS_INFRA_HOSTS)"

    def refusal(self, ip: str, sandbox: bool = False) -> str | None:
        """Why this address may not be reached, or None if it may. Sandboxes only ever reach public addresses."""
        kind = classify(ip, self.own() + self.blocked)
        if kind == "public" or (kind == "lan" and self.allow_lan and not sandbox):
            return None
        if kind == "lan" and sandbox:
            return f"{ip} is a private address; code sandboxes only reach the public internet"
        if kind == "lan":
            return f"{ip} is a private address and LAN destinations are disabled"
        return f"{ip} is an internal, reserved or blocked address"


def in_nets(peer: str | None, nets: tuple[Net, ...]) -> bool:
    if not peer or not nets:
        return False
    try:
        addr = ipaddress.ip_address(peer)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return any(addr in n for n in nets)


def parse_ports(value: str) -> frozenset[int]:
    return frozenset(int(x) for x in value.split(",") if x.strip())


def parse_target(target: str) -> tuple[str, int]:
    """'1.2.3.4:443', '[2001:db8::1]:443' or 'example.org:443' -> (host, port)."""
    if target.startswith("["):
        host, sep, port = target[1:].partition("]:")
    else:
        host, sep, port = target.rpartition(":")
    if not sep or not host or not port.isdigit() or not 0 < int(port) < 65536:
        raise ValueError(f"bad CONNECT target {target!r}")
    return host, int(port)


_HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-connection",
    "proxy-authorization",
    "proxy-authenticate",
    "te",
    "trailer",
    "upgrade",
}


def origin_request(head: bytes, method: str, url: str, version: str) -> tuple[str, int, bytes]:
    """A proxy request (`GET http://host/path HTTP/1.1`) -> (host, port, the request to send the origin).

    The origin gets the path form, the client's end-to-end headers and `Connection: close`: one request per
    connection, so every request is checked on its own.
    """
    u = urlsplit(url)
    try:
        port = u.port or 80
    except ValueError as e:
        raise ValueError(f"bad URL {url[:200]!r}") from e
    host = u.hostname or ""
    if not host or u.username or u.password or any(c in url for c in "\r\n "):
        raise ValueError(f"bad URL {url[:200]!r}")
    path = (u.path or "/") + (f"?{u.query}" if u.query else "")
    lines = []
    has_host = False
    for line in head.decode("latin-1").split("\r\n")[1:]:
        if not line:
            continue
        name = line.partition(":")[0].strip().lower()
        if name in _HOP_HEADERS or name == CHECKED_HEADER:
            continue
        has_host = has_host or name == "host"
        lines.append(line)
    if not has_host:
        lines.insert(0, f"Host: {u.netloc}")
    lines.append("Connection: close")
    return host, port, (f"{method} {path} {version}\r\n" + "\r\n".join(lines) + "\r\n\r\n").encode("latin-1")


async def resolve(host: str, port: int) -> list[str]:
    try:
        return [str(ipaddress.ip_address(host))]
    except ValueError:
        pass
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(i[4][0]) for i in infos))


class EgressProxy:
    def __init__(
        self,
        policy: Policy | None = None,
        *,
        max_connections: int = 256,
        idle_seconds: float = 300.0,
        resolver: Callable = resolve,
    ) -> None:
        self.policy = policy or Policy()
        self.idle = idle_seconds
        self.max_connections = max_connections
        self.active = 0
        self.resolver = resolver

    async def _reply(self, w: asyncio.StreamWriter, status: str, reason: str = "") -> None:
        extra = f"X-Egress-Reason: {reason}\r\n" if reason else ""
        w.write(
            f"HTTP/1.1 {status}\r\n{extra}Connection: close\r\nContent-Length: 0\r\n\r\n".encode("latin-1")
        )
        with contextlib.suppress(OSError):
            await w.drain()

    async def handle(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        peer = w.get_extra_info("peername")
        if self.active >= self.max_connections:
            await self._reply(w, "503 Service Unavailable", "too many connections")
            w.close()
            return
        self.active += 1
        start = time.monotonic()
        target = "-"
        try:
            try:
                head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), HEADER_TIMEOUT)
            except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, TimeoutError, ValueError):
                await self._reply(w, "400 Bad Request", "malformed request")
                return
            parts = head.split(b"\r\n", 1)[0].decode("latin-1").split(" ")
            if len(parts) != 3 or not parts[2].startswith("HTTP/1."):
                await self._reply(w, "400 Bad Request", "malformed request line")
                return
            if parts[0] == "GET" and parts[1] == "/health":  # the container and ops health checks
                w.write(
                    b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: 3\r\nConnection: close\r\n\r\nok\n"
                )
                await w.drain()
                return
            sandbox = self.policy.is_sandbox(peer[0] if isinstance(peer, tuple) and peer else None)
            method = parts[0]
            target = parts[1]
            forward = b""  # a plain-HTTP request, rewritten for the origin server
            try:
                if method == "CONNECT":
                    host, port = parse_target(target)
                elif sandbox and target[:7].lower() == "http://":
                    host, port, forward = origin_request(head, method, target, parts[2])
                else:
                    allowed = "CONNECT and http:// requests are" if sandbox else "only CONNECT is"
                    await self._reply(w, "405 Method Not Allowed", f"{allowed} supported")
                    return
            except ValueError as e:
                await self._reply(w, "400 Bad Request", str(e))
                return
            checked = any(
                k.strip().lower() == CHECKED_HEADER and v.strip().lower() == "checked"
                for k, _, v in (x.partition(":") for x in head.decode("latin-1").split("\r\n")[1:])
            )
            who = f"sandbox {peer[0]}" if sandbox else str(peer)
            if why := self.policy.target_refusal(host, checked, port, sandbox):
                await self._reply(w, "403 Forbidden", why)
                log.warning("egress refused %s from %s: %s", target, who, why)
                return
            try:
                ips = await asyncio.wait_for(self.resolver(host, port), CONNECT_TIMEOUT)
            except (OSError, TimeoutError):
                await self._reply(w, "502 Bad Gateway", f"{host} could not be resolved")
                log.info("egress refused %s from %s: unresolvable", target, who)
                return
            refused = [x for x in (self.policy.refusal(ip, sandbox) for ip in ips) if x]
            if not ips or refused:
                reason = refused[0] if refused else f"{host} has no address"
                await self._reply(w, "403 Forbidden", reason)
                log.warning("egress refused %s from %s: %s", target, who, reason)
                return
            upstream = None
            last = ""
            for ip in ips:
                try:
                    upstream = await asyncio.wait_for(asyncio.open_connection(ip, port), CONNECT_TIMEOUT)
                    break
                except (OSError, TimeoutError) as e:
                    last = str(e) or type(e).__name__
            if upstream is None:
                await self._reply(w, "502 Bad Gateway", f"connection to {host}:{port} failed: {last}"[:200])
                return
            ur, uw = upstream
            if forward:
                uw.write(forward)
            else:
                w.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
                await w.drain()
            up, down = await asyncio.gather(self._pipe(r, uw), self._pipe(ur, w))
            log.info(
                "egress %s%s from %s up=%d down=%d %.1fs",
                "" if method == "CONNECT" else method + " ",
                target if method == "CONNECT" else f"{host}:{port}",
                who,
                up,
                down,
                time.monotonic() - start,
            )
        except OSError:
            pass
        finally:
            self.active -= 1
            with contextlib.suppress(Exception):
                w.close()

    async def _pipe(self, src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> int:
        n = 0
        try:
            while True:
                data = await asyncio.wait_for(src.read(65536), self.idle)
                if not data:
                    break
                n += len(data)
                dst.write(data)
                await dst.drain()
        except (OSError, TimeoutError, asyncio.IncompleteReadError):
            pass
        finally:
            with contextlib.suppress(Exception):
                if dst.can_write_eof():
                    dst.write_eof()
                else:
                    dst.close()
        return n

    async def serve(self, host: str, port: int) -> asyncio.Server:
        return await asyncio.start_server(self.handle, host, port, limit=MAX_HEADER)


Upstream = tuple[str, int]


@dataclass(frozen=True)
class DnsRoutes:
    """Where a query goes: sandboxes' to public resolvers, everybody else's to Docker's resolver."""

    default: tuple[Upstream, ...]
    sandbox_nets: tuple[Net, ...] = ()
    sandbox: tuple[Upstream, ...] = ()

    def for_peer(self, peer: str | None) -> tuple[Upstream, ...]:
        return self.sandbox if self.sandbox and in_nets(peer, self.sandbox_nets) else self.default


class DnsRelay(asyncio.DatagramProtocol):
    """Forwards each UDP query to an upstream resolver and sends the answer back. No caching, no parsing."""

    def __init__(self, routes: DnsRoutes | Upstream, timeout: float = 5.0) -> None:
        self.routes = routes if isinstance(routes, DnsRoutes) else DnsRoutes((routes,))
        self.timeout = timeout
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple) -> None:
        asyncio.get_running_loop().create_task(self._forward(data, addr))

    async def _forward(self, data: bytes, addr: tuple) -> None:
        ups = self.routes.for_peer(addr[0] if addr else None)
        each = self.timeout / len(ups)
        for up in ups:
            answer = await self._ask(up, data, each)
            if answer is not None:
                if self.transport is not None:
                    self.transport.sendto(answer, addr)
                return

    async def _ask(self, up: Upstream, data: bytes, timeout: float) -> bytes | None:
        loop = asyncio.get_running_loop()
        sock = socket.socket(socket.AF_INET6 if ":" in up[0] else socket.AF_INET, socket.SOCK_DGRAM)
        sock.setblocking(False)
        try:
            await loop.sock_connect(sock, up)
            await loop.sock_sendall(sock, data)
            return await asyncio.wait_for(loop.sock_recv(sock, 65535), timeout)
        except (OSError, TimeoutError):
            return None
        finally:
            sock.close()


async def _dns_tcp(routes: DnsRoutes, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
    """DNS over TCP (large answers): copy length-prefixed messages both ways."""
    peer = w.get_extra_info("peername")
    conn = None
    for up in routes.for_peer(peer[0] if isinstance(peer, tuple) and peer else None):
        try:
            conn = await asyncio.wait_for(asyncio.open_connection(*up), 5.0)
            break
        except (OSError, TimeoutError):
            continue
    if conn is None:
        w.close()
        return
    ur, uw = conn

    async def pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
        try:
            while data := await asyncio.wait_for(src.read(65536), 30.0):
                dst.write(data)
                await dst.drain()
        except (OSError, TimeoutError):
            pass
        finally:
            with contextlib.suppress(Exception):
                dst.close()

    await asyncio.gather(pipe(r, uw), pipe(ur, w))


def parse_upstreams(value: str, default_port: int = 53) -> tuple[Upstream, ...]:
    """'9.9.9.9,149.112.112.112:53,[2620:fe::fe]:53' -> ((ip, port), ...)."""
    out = []
    for x in value.split(","):
        x = x.strip()
        if not x:
            continue
        try:
            out.append((str(ipaddress.ip_address(x)), default_port))
        except ValueError:
            out.append(parse_target(x))
    return tuple(out)


async def serve_dns(
    listen: str, upstream: str | DnsRoutes
) -> tuple[asyncio.DatagramTransport, asyncio.Server]:
    host, port = parse_target(listen)
    routes = upstream if isinstance(upstream, DnsRoutes) else DnsRoutes((parse_target(upstream),))
    loop = asyncio.get_running_loop()
    transport, _ = await loop.create_datagram_endpoint(lambda: DnsRelay(routes), local_addr=(host, port))
    try:
        server = await asyncio.start_server(lambda r, w: _dns_tcp(routes, r, w), host, port)
    except OSError:
        transport.close()
        raise
    return transport, server  # type: ignore[return-value]


async def _main() -> None:
    host, port = parse_target(_env("LISTEN", "0.0.0.0:3128"))
    policy = Policy.from_env()
    proxy = EgressProxy(
        policy,
        max_connections=int(_env("MAX_CONNECTIONS", "256")),
        idle_seconds=float(_env("IDLE_SECONDS", "300")),
    )
    server = await proxy.serve(host, port)
    dns = None
    if listen := _env("DNS_LISTEN", ""):
        routes = DnsRoutes(
            (parse_target(_env("DNS_UPSTREAM", "127.0.0.11:53")),),
            policy.sandbox_nets,
            parse_upstreams(_env("SANDBOX_DNS", "9.9.9.9,149.112.112.112")),
        )
        dns = await serve_dns(listen, routes)
        log.info("virelo-egress DNS relay on %s", listen)
    log.info(
        "virelo-egress listening on %s:%d (LAN %s; blocked %s; sandboxes %s; own networks %s)",
        host,
        port,
        "allowed" if policy.allow_lan else "refused",
        ",".join(map(str, policy.blocked)) or "none",
        ",".join(map(str, policy.sandbox_nets)) or "none",
        ",".join(map(str, own_networks())) or "none",
    )
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    async with server:
        await stop.wait()
    if dns is not None:
        dns[0].close()
        dns[1].close()


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("VIRELO_LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(message)s"
    )
    asyncio.run(_main())


if __name__ == "__main__":
    main()
