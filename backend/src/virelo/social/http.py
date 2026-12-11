# SPDX-License-Identifier: AGPL-3.0-or-later
"""HTTP for platform APIs.

Every request goes through the SSRF-safe transport (agents/tools.py): the host is resolved and every address
checked at connect time, and the connection is pinned to the address that was checked, so a Mastodon instance
or Bluesky server URL typed by a user can never reach Virelo's internal services or the private network.
Redirects are never followed.

The one exception is an administrator's explicit allow-list of private hosts (admin console → Social
platforms), for a Mastodon-compatible server or Bluesky PDS on the local network. Only exact host names (or
host:port pairs) on that list may resolve to private addresses.
"""

from __future__ import annotations

import ipaddress
import re

import httpcore
import httpx

from virelo import __version__
from virelo.agents.tools import _PublicOnlyBackend, _resolve_public
from virelo.egress.client import dial_private

TIMEOUT = httpx.Timeout(20.0, connect=10.0)
UPLOAD_TIMEOUT = httpx.Timeout(300.0, connect=10.0)
USER_AGENT = f"Virelo-Social/{__version__} (self-hosted)"
HOST_RE = re.compile(
    r"^(?=.{1,253}$)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$"
)


def normalise_private_host(entry: str) -> str:
    """'Masto.LAN:8443' -> 'masto.lan:8443'. Raises ValueError for anything that is not a host[:port]."""
    e = entry.strip().lower()
    if not e:
        raise ValueError("empty host")
    host, port = e, ""
    if e.startswith("["):  # [v6]:port
        host, _, rest = e[1:].partition("]")
        port = rest.removeprefix(":")
    elif e.count(":") == 1:
        host, port = e.split(":")
    if port and (not port.isdigit() or not 0 < int(port) < 65536):
        raise ValueError(f"{entry!r}: invalid port")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if not HOST_RE.match(host):
            raise ValueError(f"{entry!r} is not a host name or IP address") from None
    return f"{host}:{port}" if port else host


def host_allowed(host: str, port: int | None, private_hosts: frozenset[str]) -> bool:
    h = host.strip("[]").lower()
    return h in private_hosts or (port is not None and f"{h}:{port}" in private_hosts)


class _SocialBackend(_PublicOnlyBackend):
    def __init__(self, private_hosts: frozenset[str]) -> None:
        super().__init__()
        self._private = private_hosts

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):  # type: ignore[override]
        if host_allowed(host, port, self._private):
            return await dial_private(
                self._inner,
                host,
                port,
                error=httpcore.ConnectError,
                timeout=timeout,
                local_address=local_address,
                socket_options=socket_options,
            )
        return await super().connect_tcp(
            host, port, timeout=timeout, local_address=local_address, socket_options=socket_options
        )


def transport(private_hosts: frozenset[str] = frozenset()) -> httpx.AsyncHTTPTransport:
    t = httpx.AsyncHTTPTransport(trust_env=False, retries=0)
    t._pool = httpcore.AsyncConnectionPool(
        ssl_context=httpx.create_ssl_context(),
        max_connections=10,
        network_backend=_SocialBackend(private_hosts),
    )
    return t


def client(
    private_hosts: frozenset[str] = frozenset(),
    *,
    transport_: httpx.AsyncBaseTransport | None = None,
    timeout: httpx.Timeout = TIMEOUT,
) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=transport_ or transport(private_hosts),
        timeout=timeout,
        follow_redirects=False,
        trust_env=False,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )


async def check_instance_url(url: str, private_hosts: frozenset[str]) -> str:
    """Validate and normalise a Mastodon / Bluesky server URL. Raises ValueError with a user-facing message."""
    raw = url.strip().rstrip("/")
    if raw and "://" not in raw:
        raw = "https://" + raw
    try:
        u = httpx.URL(raw)
    except Exception as e:
        raise ValueError("That is not a valid server address.") from e
    if u.scheme not in ("http", "https") or not u.host or u.userinfo or u.query or u.fragment:
        raise ValueError("Enter the server address, for example https://mastodon.social.")
    if u.path not in ("", "/"):
        raise ValueError("Enter only the server address, without a path.")
    allowed = host_allowed(u.host, u.port, private_hosts)
    from virelo.security.outbound import require_https_unless_private

    require_https_unless_private(u, private=allowed)
    if not allowed:
        try:
            await _resolve_public(u.host)
        except ValueError as e:
            raise ValueError(
                "This address is private or internal. An administrator can allow specific local servers "
                "in the admin console."
            ) from e
        except OSError as e:
            raise ValueError(f"The server name '{u.host}' could not be resolved.") from e
    port = f":{u.port}" if u.port else ""
    return f"{u.scheme}://{u.host}{port}"
