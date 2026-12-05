# SPDX-License-Identifier: AGPL-3.0-or-later
"""The rule for user-configured outbound URLs: outgoing webhooks, alert webhooks, automation HTTP requests.

* A public host must be reached over ``https://``: event payloads and signatures do not cross the internet in
  clear text.
* ``http://`` (and ``https://``) is allowed to a host on the operator's own LAN: every address the name resolves
  to is private (RFC 1918 IPv4, unique-local IPv6), as for ``nas.lan`` or ``192.168.1.20``.
* Everything else stays refused, as before: loopback, link-local (and with it ``169.254.169.254``), cloud
  metadata addresses, carrier-grade NAT, multicast, reserved and unspecified addresses, NAT64/6to4 forms of
  any of them, a name that resolves to a mix of public and private addresses, and the networks Virelo's own
  containers are attached to (so a "LAN" address can never be one of Virelo's internal services).

Check a URL when it is saved (:func:`check_outbound_url`, a clear message for a 422) and send it through
:func:`outbound_transport`, which applies the same rule again at connect time to the address it actually dials
(DNS may have changed since the URL was saved, and DNS rebinding cannot slip past it).
"""

from __future__ import annotations

import asyncio
import contextvars
import ipaddress
import socket
from functools import lru_cache
from pathlib import Path
from typing import Literal

import httpcore
import httpx

from virelo.egress.client import dial

IP = ipaddress.IPv4Address | ipaddress.IPv6Address
Net = ipaddress.IPv4Network | ipaddress.IPv6Network
Kind = Literal["public", "lan"]

_LAN = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7"))
# Metadata services that live inside an otherwise "private" range.
_METADATA = (ipaddress.ip_address("fd00:ec2::254"),)
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_NAT64_LOCAL = ipaddress.ip_network("64:ff9b:1::/48")


class OutboundRefused(ValueError):
    """A URL or address the outbound rule does not allow. The message is meant for the user."""


class OutboundUnresolvable(OutboundRefused):
    """The host name did not resolve (possibly a passing DNS problem, so worth retrying later)."""


def _unwrap(addr: IP) -> IP:
    """The IPv4 address hidden in an IPv4-mapped, NAT64 or 6to4 IPv6 address (else the address itself)."""
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped:
            return addr.ipv4_mapped
        if addr in _NAT64 or addr in _NAT64_LOCAL:
            return ipaddress.IPv4Address(int(addr) & 0xFFFFFFFF)
        if addr.sixtofour:
            return addr.sixtofour
    return addr


def classify(ip: str | IP, own: tuple[Net, ...] | None = None) -> Kind | None:
    """The class of one address: "public", "lan", or None (refused)."""
    addr = _unwrap(ipaddress.ip_address(ip) if isinstance(ip, str) else ip)
    if addr in _METADATA or addr.is_multicast or addr.is_reserved or addr.is_unspecified:
        return None
    if addr.is_loopback or addr.is_link_local:
        return None
    if any(addr in n for n in (own_networks() if own is None else own)):
        return None  # one of Virelo's own container networks
    if addr.is_global:
        return "public"
    if any(addr in n for n in _LAN):
        return "lan"
    return None  # carrier-grade NAT, documentation and other special ranges


def _hex_v4(h: str) -> ipaddress.IPv4Address:
    return ipaddress.IPv4Address(int.from_bytes(bytes.fromhex(h), "little"))


@lru_cache(maxsize=1)
def own_networks() -> tuple[Net, ...]:
    """The networks this process's own interfaces are on (Linux; empty elsewhere).

    Inside the stack these are the Docker networks shared with Virelo's other containers (database, model
    servers, internal APIs), which are RFC 1918 addresses too: they must never count as "the LAN".
    """
    nets: list[Net] = []
    try:
        for line in Path("/proc/net/route").read_text().splitlines()[1:]:
            f = line.split()
            if len(f) < 8 or f[1] == "00000000":
                continue  # the default route
            mask = _hex_v4(f[7])
            nets.append(ipaddress.ip_network(f"{_hex_v4(f[1])}/{mask}", strict=False))
    except (OSError, ValueError):
        pass
    try:
        for line in Path("/proc/net/if_inet6").read_text().splitlines():
            f = line.split()
            if len(f) < 6:
                continue
            addr = ipaddress.IPv6Address(int(f[0], 16))
            if addr.is_loopback or addr.is_link_local:
                continue
            nets.append(ipaddress.ip_network(f"{addr}/{int(f[2], 16)}", strict=False))
    except (OSError, ValueError):
        pass
    return tuple(nets)


async def resolve(host: str) -> tuple[list[str], Kind]:
    """Resolve a host and classify it: all addresses public, or all on the LAN. Anything else is refused."""
    host = (host or "").strip().strip("[]")
    if not host:
        raise OutboundRefused("The URL has no host.")
    try:
        ips = [str(ipaddress.ip_address(host))]
    except ValueError:
        try:
            infos = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
        except OSError as e:
            raise OutboundUnresolvable(f"The host name '{host}' could not be resolved.") from e
        ips = list(dict.fromkeys(i[4][0] for i in infos))
    kinds = {classify(ip) for ip in ips}
    if not ips or None in kinds:
        raise OutboundRefused(
            f"'{host}' is a private or internal address that can't be used (loopback, link-local, metadata, "
            "reserved, or one of Virelo's own networks). Only public internet addresses (over https://) and "
            "hosts on your own local network can be used."
        )
    if len(kinds) > 1:
        raise OutboundRefused(
            f"'{host}' resolves to both public and private addresses; use a name that doesn't."
        )
    return ips, kinds.pop()  # type: ignore[return-value]


def _scheme_allowed(scheme: str, kind: Kind, host: str) -> None:
    if scheme == "http" and kind == "public":
        raise OutboundRefused(
            f"'{host}' is on the public internet, so the URL must start with https://. "
            "(http:// is only allowed for hosts on your own local network.)"
        )


def require_https_unless_private(u: httpx.URL, *, private: bool) -> None:
    """The scheme half of the rule, for callers that decide "private" themselves (social servers an
    administrator allowed by name): https:// for a public host, http:// only for a private one.
    Raises :class:`OutboundRefused` (a ValueError)."""
    _scheme_allowed(u.scheme, "lan" if private else "public", u.host)


async def check_outbound_url(url: str, *, max_length: int = 2000) -> str:
    """Validate a user-configured outbound URL when it is saved and again before it is used.

    Returns the stripped URL; raises :class:`OutboundRefused` (a ValueError) with a user-facing message.
    """
    url = (url or "").strip()
    if len(url) > max_length:
        raise OutboundRefused("The URL is too long.")
    try:
        u = httpx.URL(url)
    except Exception as e:
        raise OutboundRefused("That is not a valid URL.") from e
    if u.scheme not in ("http", "https") or not u.host:
        raise OutboundRefused(
            "The URL must start with https:// (or http:// on your local network) and include a host."
        )
    if u.userinfo:
        raise OutboundRefused("Put credentials in the receiver's own configuration, not in the URL.")
    _ips, kind = await resolve(u.host)
    _scheme_allowed(u.scheme, kind, u.host)
    return url


# ---------------------------------------------------------------------------- the transport

# The scheme of the request being connected (set by the transport for the duration of one request).
_scheme: contextvars.ContextVar[str] = contextvars.ContextVar("virelo_outbound_scheme", default="https")


class _OutboundBackend(httpcore.AsyncNetworkBackend):
    """Resolves and checks the address at connect time, then dials that exact IP (no DNS rebinding).
    TLS still verifies the original host name."""

    def __init__(self) -> None:
        self._inner = httpcore.AnyIOBackend()

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):  # type: ignore[override]
        try:
            ips, kind = await resolve(host)
            _scheme_allowed(_scheme.get(), kind, host)
        except OutboundRefused as e:
            raise httpcore.ConnectError(f"Refused: {e}") from e
        last: Exception | None = None
        for ip in ips:
            try:
                return await dial(
                    self._inner,
                    ip,
                    port,
                    error=httpcore.ConnectError,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout, OSError) as e:
                last = e
        raise httpcore.ConnectError(str(last) if last else "connection failed")

    async def connect_unix_socket(self, *a, **kw):  # type: ignore[override]
        raise httpcore.ConnectError("unix sockets are not allowed")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


class _OutboundTransport(httpx.AsyncBaseTransport):
    def __init__(self) -> None:
        self._inner = httpx.AsyncHTTPTransport(trust_env=False, retries=0)
        # httpx does not expose network_backend; rebuild its pool with the guarded backend.
        self._inner._pool = httpcore.AsyncConnectionPool(
            ssl_context=httpx.create_ssl_context(), max_connections=10, network_backend=_OutboundBackend()
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        token = _scheme.set(request.url.scheme)
        try:
            return await self._inner.handle_async_request(request)
        finally:
            _scheme.reset(token)

    async def aclose(self) -> None:
        await self._inner.aclose()


def outbound_transport() -> httpx.AsyncBaseTransport:
    """An httpx transport that only connects where :func:`check_outbound_url` would allow. Use it with
    ``follow_redirects=False`` (or re-check every hop)."""
    return _OutboundTransport()
