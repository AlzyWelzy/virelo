# SPDX-License-Identifier: AGPL-3.0-or-later
"""`http_request`: call a public HTTP API, including requests with side effects (POST, PUT, PATCH, DELETE).

This is a high-risk tool: a request can change data somewhere else. Custom agents only get it when a workspace
member grants it, and by default every call waits for a person to approve it in the chat (see
agents/custom.py). Guards are enforced here, in code, whatever the model does:

- http(s) only; every connection is pinned to an address that was checked to be public, so internal services,
  private networks and cloud metadata endpoints cannot be reached (same transport as fetch_url);
- redirects are not followed (a redirect could turn an approved request into a different one);
- request bodies, header counts and response sizes are capped; no cookies, no proxy environment.
"""

from __future__ import annotations

import json
from typing import Literal
from urllib.parse import urlparse

import httpcore
import httpx

from virelo.agents.tools import _public_transport, _resolve_public

MAX_BODY_CHARS = 100_000
MAX_RESPONSE_BYTES = 500_000
MAX_RESPONSE_CHARS = 20_000
MAX_HEADERS = 20
# Headers the caller may not set: they are managed by the client or would leak or spoof context.
_BLOCKED_HEADERS = {
    "host",
    "content-length",
    "transfer-encoding",
    "connection",
    "cookie",
    "proxy-authorization",
    "x-forwarded-for",
    "x-forwarded-host",
    "x-real-ip",
    "forwarded",
}

Method = Literal["GET", "POST", "PUT", "PATCH", "DELETE"]


def _clean_headers(headers: dict[str, str] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in list((headers or {}).items())[:MAX_HEADERS]:
        name = str(k).strip()
        if not name or name.lower() in _BLOCKED_HEADERS or "\n" in name or "\r" in name:
            continue
        value = str(v)
        if "\n" in value or "\r" in value:
            continue
        out[name] = value[:2000]
    return out


async def http_request(
    url: str,
    method: Method = "GET",
    json_body: dict | list | None = None,
    text_body: str | None = None,
    headers: dict[str, str] | None = None,
) -> str:
    """Send an HTTP request to a public API and return the status, content type and (truncated) response body.

    Use this to call a web API on the user's behalf, for example to create an issue, post a webhook or update a
    record. Requests can have side effects; describe what you are about to do before calling it. Internal and
    private network addresses are refused, and redirects are not followed.

    Args:
        url: An absolute http:// or https:// URL.
        method: GET, POST, PUT, PATCH or DELETE.
        json_body: A JSON object or array to send as the request body (sets Content-Type: application/json).
        text_body: A plain-text body to send instead of json_body.
        headers: Extra request headers, for example {"Accept": "application/json"}.
    """
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        return "Only absolute http and https URLs can be requested."
    if json_body is not None and text_body is not None:
        return "Give either json_body or text_body, not both."
    content: bytes | None = None
    hdrs = _clean_headers(headers)
    if json_body is not None:
        raw = json.dumps(json_body)
        if len(raw) > MAX_BODY_CHARS:
            return f"Request body too large (over {MAX_BODY_CHARS} characters)."
        content = raw.encode()
        hdrs.setdefault("Content-Type", "application/json")
    elif text_body is not None:
        if len(text_body) > MAX_BODY_CHARS:
            return f"Request body too large (over {MAX_BODY_CHARS} characters)."
        content = text_body.encode()
        hdrs.setdefault("Content-Type", "text/plain; charset=utf-8")
    hdrs.setdefault("User-Agent", "VireloAgent/0.1 (+self-hosted AI assistant)")
    try:
        await _resolve_public(p.hostname)  # early, friendly refusal; enforced again at connect time
        async with (
            httpx.AsyncClient(
                timeout=httpx.Timeout(20.0),
                follow_redirects=False,
                trust_env=False,
                transport=_public_transport(),
            ) as c,
            c.stream(method, url, content=content, headers=hdrs) as r,
        ):
            body = bytearray()
            async for chunk in r.aiter_bytes():
                body += chunk
                if len(body) > MAX_RESPONSE_BYTES:
                    break
            status, ctype, location = (
                r.status_code,
                r.headers.get("content-type", ""),
                r.headers.get("location"),
            )
            text = body.decode(r.encoding or "utf-8", errors="replace")
    except (httpx.HTTPError, httpcore.ConnectError, ValueError, OSError) as e:
        return f"Request to {url} failed: {e}"
    truncated = len(text) > MAX_RESPONSE_CHARS
    head = f"{method} {url}\nStatus: {status}\nContent-Type: {ctype or 'unknown'}\n"
    if location:
        head += f"Location: {location} (redirects are not followed)\n"
    return head + "\n" + text[:MAX_RESPONSE_CHARS] + ("\n\n[truncated]" if truncated else "")
