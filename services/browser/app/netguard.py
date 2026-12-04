# SPDX-License-Identifier: AGPL-3.0-or-later
"""Network guard: only public internet addresses, checked and pinned at connection time.

Chromium never opens a network connection itself. Every request it wants to make (navigations, redirects,
subresources, XHR/fetch) is intercepted and performed here, through an HTTP client whose network backend
resolves the host, refuses it unless every address is public, and then dials exactly the address it
checked. A DNS-rebinding server therefore cannot answer "public" for the check and "internal" for the
connection. This mirrors `_is_public_ip` / `_PublicOnlyBackend` in backend/src/virelo/agents/tools.py.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from urllib.parse import urlsplit

import httpcore
import httpx

ALLOWED_SCHEMES = ("http", "https")


_NAT64 = ipaddress.ip_network("64:ff9b::/96")


class BlockedAddress(ValueError):
    """The target resolves to a private, internal or otherwise non-public address."""


class UnresolvableHost(OSError):
    """The host name does not resolve."""


def _global(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return addr.is_global and not (addr.is_multicast or addr.is_reserved)


def is_public_ip(ip: str) -> bool:
    """True only for globally routable unicast addresses.

    Unwraps IPv4-mapped IPv6 (::ffff:10.0.0.1) first, then refuses loopback, RFC 1918, CGNAT (100.64/10),
    link-local (169.254/16, fe80::/10, which includes cloud metadata), unique-local (fc00::/7),
    multicast, reserved, unspecified and documentation ranges (anything not `is_global`). IPv6 forms that
    embed an IPv4 address (6to4, Teredo, NAT64) must be public both outside and inside.
    """
    addr = ipaddress.ip_address(ip.split("%", 1)[0])
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            return _global(addr.ipv4_mapped)
        embedded = [addr.sixtofour, addr.teredo[1] if addr.teredo else None]
        if addr in _NAT64:
            embedded.append(ipaddress.IPv4Address(int(addr) & 0xFFFFFFFF))
        if any(e is not None and not _global(e) for e in embedded):
            return False
    return _global(addr)


async def resolve_public(host: str) -> list[str]:
    """Resolve host and return its addresses, refusing if any of them is not public."""
    host = (host or "").strip().rstrip(".")
    if not host:
        raise BlockedAddress("missing host")
    try:
        ips = [str(ipaddress.ip_address(host.strip("[]")))]
    except ValueError:
        try:
            infos = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
        except socket.gaierror as e:
            raise UnresolvableHost(f"cannot resolve {host}: {e.strerror or e}") from None
        ips = list(dict.fromkeys(i[4][0] for i in infos))
    if not ips or not all(is_public_ip(ip) for ip in ips):
        raise BlockedAddress("this address is private or internal and cannot be fetched")
    return ips


def check_url_syntax(url: str) -> str:
    """Return the hostname of an acceptable URL, or raise ValueError explaining why it is refused."""
    if len(url) > 4096:
        raise ValueError("URL too long")
    try:
        p = urlsplit(url)
        _ = p.port  # raises on a malformed port
    except ValueError as e:
        raise ValueError(f"malformed URL: {e}") from None
    if p.scheme.lower() not in ALLOWED_SCHEMES:
        raise ValueError("only http and https URLs are allowed")
    if not p.hostname:
        raise ValueError("URL has no host")
    if p.username is not None or p.password is not None:
        raise ValueError("URLs with credentials are not allowed")
    return p.hostname


class PublicOnlyBackend(httpcore.AsyncNetworkBackend):
    """Resolves and checks the address at connect time, then dials that exact IP.

    TLS still verifies the original host name: httpcore passes it as server_hostname when it upgrades the
    stream, so pinning the IP does not weaken certificate checks.
    """

    def __init__(self) -> None:
        self._inner = httpcore.AnyIOBackend()

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):  # type: ignore[override]  # noqa: ASYNC109 (httpcore interface)
        ips = await resolve_public(host)  # a module global, looked up per call (tests substitute it)
        last: Exception | None = None
        for ip in ips:
            try:
                return await self._inner.connect_tcp(
                    ip, port, timeout=timeout, local_address=local_address, socket_options=socket_options
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout, OSError) as e:
                last = e
        raise httpcore.ConnectError(str(last) if last else "connection failed")

    async def connect_unix_socket(self, *a, **kw):  # type: ignore[override]
        raise httpcore.ConnectError("unix sockets are not allowed")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


def public_client(timeout: float) -> httpx.AsyncClient:
    """An HTTP client that can reach public addresses only. Never follows redirects or reads proxy env."""
    transport = httpx.AsyncHTTPTransport(trust_env=False, retries=0)
    # httpx does not expose network_backend; rebuild its pool with the guarded backend.
    transport._pool = httpcore.AsyncConnectionPool(
        ssl_context=httpx.create_ssl_context(),
        max_connections=32,
        max_keepalive_connections=16,
        network_backend=PublicOnlyBackend(),
    )
    return httpx.AsyncClient(
        transport=transport,
        follow_redirects=False,
        trust_env=False,
        timeout=httpx.Timeout(timeout, connect=min(timeout, 8.0)),
    )
