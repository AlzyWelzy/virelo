# SPDX-License-Identifier: AGPL-3.0-or-later
"""HTTP for external providers, always through the SSRF-safe connection rules.

The provider SDKs (OpenAI, Anthropic, Google, Mistral) send their requests with `httpx2`, so this module gives
them an `httpx2` client whose connection backend applies the same rule as `fetch_url` (agents/tools.py): the
host is resolved at connect time, every address must be public, and the connection is pinned to the checked
address (no DNS rebinding). Redirects are not followed and proxy environment variables are ignored.

The one exception is the administrator's explicit allow-list of private hosts (admin console → External AI):
an OpenAI-compatible base URL whose exact host (or host:port) is on that list may resolve to a private address,
for a model server on the local network. Nothing is allowed by default.
"""

from __future__ import annotations

import httpcore2
import httpx2

from virelo import __version__
from virelo.agents.tools import _resolve_public
from virelo.egress.client import dial, dial_private
from virelo.social.http import host_allowed, normalise_private_host

TIMEOUT = httpx2.Timeout(120.0, connect=10.0)
USER_AGENT = f"Virelo/{__version__} (self-hosted; bring-your-own-key)"

__all__ = ["check_base_url", "make_client", "normalise_private_host"]


class _GuardedBackend(httpcore2.AsyncNetworkBackend):
    """Public addresses only (checked at connect time and pinned), except allow-listed private hosts."""

    def __init__(self, private_hosts: frozenset[str]) -> None:
        self._inner = httpcore2.AnyIOBackend()
        self._private = private_hosts

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):  # type: ignore[override]
        if host_allowed(host, port, self._private):
            return await dial_private(
                self._inner,
                host,
                port,
                error=httpcore2.ConnectError,
                timeout=timeout,
                local_address=local_address,
                socket_options=socket_options,
            )
        try:
            ips = await _resolve_public(host)
        except ValueError as e:
            raise httpcore2.ConnectError(f"{host} is a private or internal address") from e
        last: Exception | None = None
        for ip in ips:
            try:
                return await dial(
                    self._inner,
                    ip,
                    port,
                    error=httpcore2.ConnectError,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (httpcore2.ConnectError, httpcore2.ConnectTimeout, OSError) as e:
                last = e
        raise httpcore2.ConnectError(str(last) if last else "connection failed")

    async def connect_unix_socket(self, *a, **kw):  # type: ignore[override]
        raise httpcore2.ConnectError("unix sockets are not allowed")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


def guarded_transport(private_hosts: frozenset[str] = frozenset()) -> httpx2.AsyncHTTPTransport:
    t = httpx2.AsyncHTTPTransport(trust_env=False, retries=0)
    # httpx2 does not expose network_backend; rebuild its pool with the guarded backend (as agents/tools.py).
    t._pool = httpcore2.AsyncConnectionPool(
        ssl_context=httpx2.create_ssl_context(),
        max_connections=20,
        network_backend=_GuardedBackend(private_hosts),
    )
    return t


def make_client(
    private_hosts: frozenset[str] = frozenset(),
    *,
    transport: httpx2.AsyncBaseTransport | None = None,
    timeout: httpx2.Timeout = TIMEOUT,
) -> httpx2.AsyncClient:
    """The client every provider SDK gets. `transport` is for tests (httpx2.MockTransport)."""
    return httpx2.AsyncClient(
        transport=transport or guarded_transport(private_hosts),
        timeout=timeout,
        follow_redirects=False,
        trust_env=False,
        headers={"User-Agent": USER_AGENT},
    )


async def check_base_url(url: str, private_hosts: frozenset[str]) -> str:
    """Validate and normalise an OpenAI-compatible base URL. Raises ValueError with a user-facing message.

    `https://api.example.org/v1/` -> `https://api.example.org/v1`. Plain http is only accepted for an
    allow-listed private host (a server on the local network); credentials, queries and fragments never.
    """
    raw = url.strip().rstrip("/")
    if raw and "://" not in raw:
        raw = "https://" + raw
    try:
        u = httpx2.URL(raw)
    except Exception as e:
        raise ValueError("That is not a valid URL.") from e
    if u.scheme not in ("http", "https") or not u.host:
        raise ValueError("Enter an http(s) URL, for example https://models.example.org/v1.")
    if u.userinfo or u.query or u.fragment:
        raise ValueError("The base URL must not contain a user name, password, query or fragment.")
    if len(raw) > 500:
        raise ValueError("The base URL is too long.")
    allowed = host_allowed(u.host, u.port, private_hosts)
    if u.scheme == "http" and not allowed:
        raise ValueError(
            "The server must use https. Plain http is only possible for a local server an administrator "
            "allowed in the admin console (External AI → Local servers)."
        )
    if not allowed:
        try:
            await _resolve_public(u.host)
        except ValueError as e:
            raise ValueError(
                "This address is private or internal. An administrator can allow a specific local model "
                "server in the admin console (External AI → Local servers)."
            ) from e
        except OSError as e:
            raise ValueError(f"The server name '{u.host}' could not be resolved.") from e
    port = f":{u.port}" if u.port else ""
    path = u.path.rstrip("/")
    host = f"[{u.host}]" if ":" in u.host else u.host  # an IPv6 literal keeps its brackets
    return f"{u.scheme}://{host}{port}{path}"
