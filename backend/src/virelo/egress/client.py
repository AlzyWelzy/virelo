# SPDX-License-Identifier: AGPL-3.0-or-later
"""Open an outbound TCP connection, through the egress proxy when one is configured.

Works with httpcore and httpcore2 network backends (the SDK-facing `httpx2` client uses the latter): the
stream that comes back is the tunnel, and the caller's HTTP client runs TLS over it as usual, verifying the
original host name. The proxy never sees the content of an https connection.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from typing import Any

from virelo.config import get_settings

MAX_REPLY = 8192


def proxy_address() -> tuple[str, int] | None:
    """(host, port) of the egress proxy, or None to connect directly."""
    value = get_settings().egress_proxy.strip()
    if not value:
        return None
    host, sep, port = value.rpartition(":")
    if not sep or not host or not port.isdigit():
        raise ValueError(f"VIRELO_EGRESS_PROXY must be host:port, not {value!r}")
    return host.strip("[]"), int(port)


def connect_target(ip: str, port: int) -> str:
    return f"[{ip}]:{port}" if ":" in ip else f"{ip}:{port}"


def connect_request(target: str) -> bytes:
    # The marker tells the proxy the caller has resolved and checked this address itself (it is checked again).
    return f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\nX-Virelo-Egress: checked\r\n\r\n".encode()


def _reply_error(head: bytes) -> str | None:
    lines = head.decode("latin-1").split("\r\n")
    status = lines[0].split(" ", 2)
    if len(status) >= 2 and status[1] == "200":
        return None
    reason = next(
        (v.strip() for k, _, v in (x.partition(":") for x in lines[1:]) if k.lower() == "x-egress-reason"),
        lines[0],
    )
    return f"Refused by the egress proxy: {reason}"


def open_tunnel(
    host: str, port: int, timeout: float | None = None, *, checked: bool = False
) -> socket.socket:
    """Blocking: a socket to `host`:`port`, through the proxy when one is configured (for smtplib and the like).

    Unchecked, the proxy only allows infrastructure host names (VIRELO_EGRESS_INFRA_HOSTS); pass an address the
    caller has checked itself with `checked=True` for anything else."""
    proxy = proxy_address()
    if proxy is None:
        return socket.create_connection((host, port), timeout)
    sock = socket.create_connection(proxy, timeout)
    try:
        target = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
        sock.sendall(
            connect_request(target)
            if checked
            else f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode()
        )
        # One byte at a time, so nothing past the proxy's reply is consumed: a mail server speaks first, and its
        # greeting may follow the reply in the same packet.
        reply = b""
        while not reply.endswith(b"\r\n\r\n"):
            chunk = sock.recv(1)
            if not chunk:
                raise OSError("the egress proxy closed the connection")
            reply += chunk
            if len(reply) > MAX_REPLY:
                raise OSError("the egress proxy sent an oversized reply")
        if err := _reply_error(reply[:-4]):
            raise OSError(err)
        return sock
    except BaseException:
        sock.close()
        raise


async def dial(
    inner: Any,
    ip: str,
    port: int,
    *,
    error: type[Exception],
    timeout: float | None = None,
    local_address: str | None = None,
    socket_options: Any = None,
) -> Any:
    """Connect to `ip`:`port` (an address the caller has already checked), via the proxy if configured.

    `inner` is an httpcore(2) AnyIO backend and `error` its ConnectError, raised when the proxy refuses or
    fails. Fails closed: with a proxy configured there is no direct fallback.
    """
    proxy = proxy_address()
    if proxy is None:
        return await inner.connect_tcp(
            ip, port, timeout=timeout, local_address=local_address, socket_options=socket_options
        )
    try:
        stream = await inner.connect_tcp(proxy[0], proxy[1], timeout=timeout, socket_options=socket_options)
    except Exception as e:  # OSError, or the backend's own ConnectError/ConnectTimeout
        raise error(f"the egress proxy {proxy[0]}:{proxy[1]} is not reachable: {e}") from e
    try:
        target = connect_target(ip, port)
        await stream.write(connect_request(target), timeout=timeout)
        reply = b""
        while b"\r\n\r\n" not in reply:
            chunk = await stream.read(1024, timeout=timeout)
            if not chunk:
                raise error("the egress proxy closed the connection")
            reply += chunk
            if len(reply) > MAX_REPLY:
                raise error("the egress proxy sent an oversized reply")
        head, _, rest = reply.partition(b"\r\n\r\n")
        if err := _reply_error(head):
            raise error(err)
        if rest:
            raise error("the egress proxy sent data before the tunnel was used")
        return stream
    except BaseException:
        await stream.aclose()
        raise


async def dial_private(
    inner: Any,
    host: str,
    port: int,
    *,
    error: type[Exception],
    timeout: float | None = None,
    local_address: str | None = None,
    socket_options: Any = None,
) -> Any:
    """An administrator-allowed private host (a LAN Mastodon or model server): direct when it is one of Virelo's
    own containers, otherwise through the egress proxy (the api and worker have no other route to the LAN)."""
    from virelo.security.outbound import own_networks

    if proxy_address() is None:
        return await inner.connect_tcp(
            host, port, timeout=timeout, local_address=local_address, socket_options=socket_options
        )
    bare = host.strip("[]")
    try:
        ips = [str(ipaddress.ip_address(bare))]
    except ValueError:
        try:
            infos = await asyncio.get_running_loop().getaddrinfo(bare, port, type=socket.SOCK_STREAM)
        except OSError as e:
            raise error(f"{bare} could not be resolved") from e
        ips = list(dict.fromkeys(str(i[4][0]) for i in infos))
    own = own_networks()
    if ips and all(any(ipaddress.ip_address(ip) in n for n in own) for ip in ips):
        return await inner.connect_tcp(
            host, port, timeout=timeout, local_address=local_address, socket_options=socket_options
        )
    last: Exception | None = None
    for ip in ips:
        try:
            return await dial(
                inner,
                ip,
                port,
                error=error,
                timeout=timeout,
                local_address=local_address,
                socket_options=socket_options,
            )
        except error as e:
            last = e
    raise last or error(f"{bare} has no address")
