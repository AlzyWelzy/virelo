# SPDX-License-Identifier: AGPL-3.0-or-later
"""Optional alert webhook for administrators (off by default).

An administrator can point operations alerts at one endpoint (a chat room's incoming webhook, ntfy, their own
pager bridge, ...): https:// for a public host (alert bodies and their signatures never cross the internet in
clear text), http:// only for a host on the local network. The URL often embeds a token, so it is stored only encrypted (system_settings
secret, purpose "setting:ops.alert_webhook") and never returned by the API: only a short hint is.

Two body formats:

* ``json``: ``{"type": "ops.alert", "alert": ..., "incident": ...}``, signed exactly like workspace
  webhooks (``Virelo-Signature: t=<unix>,v1=<hex HMAC-SHA256(secret, "<t>.<raw body>")>``);
* ``chat``: ``{"text": "..."}`` understood by Slack-compatible incoming webhooks (Mattermost, Rocket.Chat,
  Zulip's Slack endpoint, ...). Also signed.

Every request goes through the shared outbound transport (virelo.security.outbound): the address is checked
at connect time (no loopback, link-local, metadata or Virelo's own networks, an http:// URL only to the
local network, not even through DNS rebinding) and redirects are not followed. One attempt per alert, short timeout; a failure is recorded in the incident timeline.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass
from typing import Any, Literal

import httpcore
import httpx

from virelo import __version__

SETTING_KEY = "ops.alert_webhook"
SIGNATURE_HEADER = "Virelo-Signature"
SECRET_PREFIX = "whsec_"
TIMEOUT_S = 10.0
DEADLINE_S = 15.0
MAX_RESPONSE_BYTES = 1024
USER_AGENT = f"Virelo-Ops-Alerts/{__version__}"
Format = Literal["json", "chat"]


def new_secret() -> str:
    return SECRET_PREFIX + secrets.token_urlsafe(32)


def sign(secret: str, body: bytes, timestamp: int | None = None) -> str:
    t = int(time.time()) if timestamp is None else int(timestamp)
    mac = hmac.new(secret.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={t},v1={mac}"


def url_hint(url: str) -> str:
    """Scheme and host only: enough to recognise the target, nothing secret (paths often hold tokens)."""
    try:
        u = httpx.URL(url)
    except Exception:
        return ""
    return f"{u.scheme}://{u.host}/…"


async def check_url(url: str) -> str:
    """Validate a webhook target. Raises ValueError with a message for the administrator.

    The installation-wide rule for outbound URLs (virelo.security.outbound): https:// for a public host,
    http:// only for a host on the local network; loopback, link-local, metadata and Virelo's own networks
    are refused. Applied again at connect time by the transport."""
    from virelo.security.outbound import check_outbound_url

    return await check_outbound_url(url)


def encode(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, separators=(",", ":"), sort_keys=True, default=str).encode()


def build_body(fmt: Format, kind: str, subject: str, text: str, incident: dict[str, Any]) -> dict[str, Any]:
    if fmt == "chat":
        return {"text": f"*{subject}*\n{text}"[:3500]}
    return {
        "type": "ops.alert",
        "created_at": int(time.time()),
        "alert": {"kind": kind, "subject": subject},
        "incident": incident,
    }


@dataclass
class SendResult:
    ok: bool
    status: int | None
    error: str
    ms: int


def _transport() -> httpx.AsyncBaseTransport:
    from virelo.security.outbound import outbound_transport

    return outbound_transport()


async def send(
    url: str, secret: str, payload: dict[str, Any], transport: httpx.AsyncBaseTransport | None = None
) -> SendResult:
    """One signed POST through the SSRF-safe transport. Never raises."""
    body = encode(payload)
    headers = {
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
        SIGNATURE_HEADER: sign(secret, body),
    }
    start = time.monotonic()

    def ms() -> int:
        return int((time.monotonic() - start) * 1000)

    try:
        async with asyncio.timeout(DEADLINE_S):
            async with (
                httpx.AsyncClient(
                    timeout=httpx.Timeout(TIMEOUT_S),
                    follow_redirects=False,
                    trust_env=False,
                    transport=transport or _transport(),
                ) as c,
                c.stream("POST", url, content=body, headers=headers) as r,
            ):
                read = 0
                async for chunk in r.aiter_bytes():
                    read += len(chunk)
                    if read >= MAX_RESPONSE_BYTES:
                        break
                if 200 <= r.status_code < 300:
                    return SendResult(True, r.status_code, "", ms())
                err = f"HTTP {r.status_code}"
                if r.is_redirect:
                    err += " (redirects are not followed; use the final URL)"
                return SendResult(False, r.status_code, err, ms())
    except TimeoutError:
        return SendResult(False, None, f"timed out after {int(DEADLINE_S)} s", ms())
    except (httpx.HTTPError, httpcore.ConnectError, ValueError, OSError) as e:
        msg = str(e) or type(e).__name__
        if "private or internal" in msg:
            msg = "refused: the host resolves to a private or internal address"
        return SendResult(False, None, f"{type(e).__name__}: {msg}"[:300], ms())
    except Exception as e:  # never fail the monitor because of a receiver
        return SendResult(False, None, f"delivery error: {type(e).__name__}", ms())


async def load(session: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """(public config, decrypted secret {url, signing_secret}) from system_settings."""
    from virelo.services.settings_store import get_setting

    return await get_setting(session, SETTING_KEY)
