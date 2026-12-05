# SPDX-License-Identifier: AGPL-3.0-or-later
"""Open an outbound TCP connection, through the egress proxy when one is configured.

Works with httpcore and httpcore2 network backends (the SDK-facing `httpx2` client uses the latter): the
stream that comes back is the tunnel, and the caller's HTTP client runs TLS over it as usual, verifying the
original host name. The proxy never sees the content of an https connection.
"""

from __future__ import annotations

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
        await stream.write(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode(), timeout=timeout)
        reply = b""
        while b"\r\n\r\n" not in reply:
            chunk = await stream.read(1024, timeout=timeout)
            if not chunk:
                raise error("the egress proxy closed the connection")
            reply += chunk
            if len(reply) > MAX_REPLY:
                raise error("the egress proxy sent an oversized reply")
        head, _, rest = reply.partition(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        status = lines[0].split(" ", 2)
        if len(status) < 2 or status[1] != "200":
            reason = next(
                (
                    v.strip()
                    for k, _, v in (x.partition(":") for x in lines[1:])
                    if k.lower() == "x-egress-reason"
                ),
                lines[0],
            )
            raise error(f"Refused by the egress proxy: {reason}")
        if rest:
            raise error("the egress proxy sent data before the tunnel was used")
        return stream
    except BaseException:
        await stream.aclose()
        raise
