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

from virelo.security.outbound import Net, classify, own_networks

log = logging.getLogger("virelo.egress")

CONNECT_TIMEOUT = 10.0
HEADER_TIMEOUT = 10.0
MAX_HEADER = 8192


def _env(name: str, default: str) -> str:
    return os.environ.get(f"VIRELO_EGRESS_{name}", default).strip()


def parse_nets(value: str) -> tuple[Net, ...]:
    return tuple(ipaddress.ip_network(x.strip(), strict=False) for x in value.split(",") if x.strip())


@dataclass
class Policy:
    allow_lan: bool = True
    blocked: tuple[Net, ...] = field(default_factory=lambda: parse_nets("172.16.0.0/12"))
    own: Callable[[], tuple[Net, ...]] = own_networks

    @classmethod
    def from_env(cls) -> Policy:
        return cls(
            allow_lan=_env("ALLOW_LAN", "true").lower() in ("1", "true", "yes", "on"),
            blocked=parse_nets(_env("BLOCKED_NETS", "172.16.0.0/12")),
        )

    def refusal(self, ip: str) -> str | None:
        """Why this address may not be reached, or None if it may."""
        kind = classify(ip, self.own() + self.blocked)
        if kind == "public" or (kind == "lan" and self.allow_lan):
            return None
        if kind == "lan":
            return f"{ip} is a private address and LAN destinations are disabled"
        return f"{ip} is an internal, reserved or blocked address"


def parse_target(target: str) -> tuple[str, int]:
    """'1.2.3.4:443', '[2001:db8::1]:443' or 'example.org:443' -> (host, port)."""
    if target.startswith("["):
        host, sep, port = target[1:].partition("]:")
    else:
        host, sep, port = target.rpartition(":")
    if not sep or not host or not port.isdigit() or not 0 < int(port) < 65536:
        raise ValueError(f"bad CONNECT target {target!r}")
    return host, int(port)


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
            if parts[0] != "CONNECT":
                await self._reply(w, "405 Method Not Allowed", "only CONNECT is supported")
                return
            target = parts[1]
            try:
                host, port = parse_target(target)
            except ValueError as e:
                await self._reply(w, "400 Bad Request", str(e))
                return
            try:
                ips = await asyncio.wait_for(self.resolver(host, port), CONNECT_TIMEOUT)
            except (OSError, TimeoutError):
                await self._reply(w, "502 Bad Gateway", f"{host} could not be resolved")
                log.info("egress refused %s from %s: unresolvable", target, peer)
                return
            refused = [x for x in (self.policy.refusal(ip) for ip in ips) if x]
            if not ips or refused:
                reason = refused[0] if refused else f"{host} has no address"
                await self._reply(w, "403 Forbidden", reason)
                log.warning("egress refused %s from %s: %s", target, peer, reason)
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
                await self._reply(w, "502 Bad Gateway", f"connection to {target} failed: {last}"[:200])
                return
            ur, uw = upstream
            w.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            await w.drain()
            up, down = await asyncio.gather(self._pipe(r, uw), self._pipe(ur, w))
            log.info(
                "egress %s from %s up=%d down=%d %.1fs", target, peer, up, down, time.monotonic() - start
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


async def _main() -> None:
    host, port = parse_target(_env("LISTEN", "0.0.0.0:3128"))
    policy = Policy.from_env()
    proxy = EgressProxy(
        policy,
        max_connections=int(_env("MAX_CONNECTIONS", "256")),
        idle_seconds=float(_env("IDLE_SECONDS", "300")),
    )
    server = await proxy.serve(host, port)
    log.info(
        "virelo-egress listening on %s:%d (LAN %s; blocked %s; own networks %s)",
        host,
        port,
        "allowed" if policy.allow_lan else "refused",
        ",".join(map(str, policy.blocked)) or "none",
        ",".join(map(str, own_networks())) or "none",
    )
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    async with server:
        await stop.wait()


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("VIRELO_LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(message)s"
    )
    asyncio.run(_main())


if __name__ == "__main__":
    main()
