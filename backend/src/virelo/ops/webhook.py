# SPDX-License-Identifier: AGPL-3.0-or-later
"""Optional alert webhook for administrators (off by default).

An administrator can point operations alerts at one HTTPS endpoint (https:// is required: alert bodies and their
signatures never cross the internet in clear text) (a chat room's incoming webhook, ntfy,
their own pager bridge, ...). The URL often embeds a token, so it is stored only encrypted (system_settings
secret, purpose "setting:ops.alert_webhook") and never returned by the API: only a short hint is.

Two body formats:

* ``json``: ``{"type": "ops.alert", "alert": ..., "incident": ...}``, signed exactly like workspace
  webhooks (``Virelo-Signature: t=<unix>,v1=<hex HMAC-SHA256(secret, "<t>.<raw body>")>``);
* ``chat``: ``{"text": "..."}`` understood by Slack-compatible incoming webhooks (Mattermost, Rocket.Chat,
  Zulip's Slack endpoint, ...). Also signed.

Every request goes through the SSRF-safe transport from agents/tools.py: addresses are checked at connect
time (no internal services, host, or private networks, not even through DNS rebinding) and redirects are
not followed. One attempt per alert, short timeout; a failure is recorded in the incident timeline.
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


def require_https_unless_private(u: httpx.URL, *, private: bool) -> None:
    """The installation-wide rule for outbound URLs Virelo is configured with: https:// for a public host,
    http:// only for a host on the local network (`private`). Raises ValueError with a message for the user.

    Interim copy for operations alerts and social servers; the integrator replaces it with the shared helper
    (virelo.security.outbound) when both land."""
    if u.scheme == "http" and not private:
        raise ValueError(
            f"'{u.host}' is on the public internet, so the URL must start with https:// "
            "(http:// is only allowed for servers on your local network)."
        )


async def check_url(url: str) -> str:
    """Validate a webhook target. Raises ValueError with a message for the administrator."""
    from virelo.agents.tools import _resolve_public

    url = url.strip()
    if len(url) > 2000:
        raise ValueError("The URL is too long.")
    try:
        u = httpx.URL(url)
    except Exception as e:
        raise ValueError("That is not a valid URL.") from e
    if u.scheme not in ("http", "https") or not u.host:
        raise ValueError("The webhook URL must start with https:// (or http://) and include a host.")
    if u.userinfo:
        raise ValueError("Put credentials in the receiver's own configuration, not in the URL.")
    # Alert webhooks only ever go to public addresses (checked below and again at connect time).
    require_https_unless_private(u, private=False)
    try:
        await _resolve_public(u.host)
    except ValueError as e:
        raise ValueError(
            "This address is private or internal. Alert webhooks can only go to public internet addresses."
        ) from e
    except OSError as e:
        raise ValueError(f"The host name '{u.host}' could not be resolved.") from e
    return url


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
    from virelo.agents.tools import _public_transport

    return _public_transport()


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
