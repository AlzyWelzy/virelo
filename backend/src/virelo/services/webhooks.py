# SPDX-License-Identifier: AGPL-3.0-or-later
"""Outbound webhooks: secrets, signatures, URL checks and single delivery attempts.

Signature scheme (documented for receivers in docs/WEBHOOKS.md):

    Virelo-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256(secret, "<t>.<raw body>")>

The secret is the full `whsec_...` string, used as UTF-8 bytes. Receivers recompute the HMAC over the exact
bytes they received, compare in constant time and reject timestamps more than five minutes old.

Every request goes through the SSRF-safe transport from agents/tools.py: the target host is resolved and
every address checked at connect time, so a webhook can never reach Virelo's internal services, the host,
or a private network, not even through DNS rebinding. Redirects are not followed.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import secrets
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpcore
import httpx
from sqlalchemy import delete

from virelo import __version__
from virelo.security import crypto

log = logging.getLogger("virelo.webhooks")

SIGNATURE_HEADER = "Virelo-Signature"
SIGNATURE_TOLERANCE_S = 300
SECRET_PREFIX = "whsec_"
# Seconds to wait before each attempt: 9 attempts spread over about 23 hours.
RETRY_SCHEDULE: tuple[int, ...] = (0, 30, 120, 600, 1800, 3600, 3 * 3600, 6 * 3600, 12 * 3600)
# Consecutive deliveries that fail after all retries before a webhook is switched off.
AUTO_DISABLE_AFTER = 5
TIMEOUT_S = 15.0
# Hard cap on one whole attempt (connect + send + reading the capped response), so a receiver that trickles
# its answer cannot hold an attempt open until the activity times out and is retried.
ATTEMPT_DEADLINE_S = 30.0
MAX_RESPONSE_BYTES = 2048
USER_AGENT = f"Virelo-Webhooks/{__version__}"


# ---------------------------------------------------------------------------- secrets and signatures


def new_secret() -> str:
    return SECRET_PREFIX + secrets.token_urlsafe(32)


def secret_hint(secret: str) -> str:
    """A recognisable but useless fragment: the whsec_ prefix (if any) plus 4 characters.

    A secret the user chose has no prefix, so only its first 4 characters are shown, never 10.
    """
    head = SECRET_PREFIX if secret.startswith(SECRET_PREFIX) else ""
    return head + secret[len(head) : len(head) + 4] + "…"


def secret_purpose(webhook_id: uuid.UUID) -> str:
    return f"webhook:{webhook_id}"


def encrypt_secret(webhook_id: uuid.UUID, secret: str) -> bytes:
    return crypto.encrypt(secret, secret_purpose(webhook_id))


def decrypt_secret(webhook_id: uuid.UUID, blob: bytes) -> str:
    return crypto.decrypt_str(blob, secret_purpose(webhook_id))


def sign(secret: str, body: bytes, timestamp: int | None = None) -> str:
    """The Virelo-Signature header value for `body`."""
    t = int(time.time()) if timestamp is None else int(timestamp)
    mac = hmac.new(secret.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={t},v1={mac}"


def verify(secret: str, body: bytes, header: str, tolerance_s: int = SIGNATURE_TOLERANCE_S) -> bool:
    """Reference verifier (the SDKs ship the same logic)."""
    t: int | None = None
    candidates: list[bytes] = []
    for part in (header or "").split(","):
        k, _, v = part.strip().partition("=")
        if k == "t":
            if not v.isascii() or not v.isdigit():
                return False
            t = int(v)
        elif k == "v1" and v:
            # Compare bytes: hmac.compare_digest raises TypeError on non-ASCII str input.
            candidates.append(v.encode("utf-8", "replace"))
    if t is None or not candidates or abs(time.time() - t) > tolerance_s:
        return False
    expected = hmac.new(secret.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest().encode()
    return any(hmac.compare_digest(expected, c) for c in candidates)


def encode_body(payload: dict[str, Any]) -> bytes:
    """Deterministic JSON encoding: the bytes that are signed are exactly the bytes that are sent."""
    return json.dumps(payload, separators=(",", ":"), sort_keys=True, default=str).encode()


# ---------------------------------------------------------------------------- URL checks


async def check_url(url: str) -> str:
    """Validate a webhook target (security/outbound.py: https:// for public hosts, http:// only on the local
    network, internal addresses never). Raises ValueError with a user-facing message."""
    from virelo.security.outbound import check_outbound_url

    return await check_outbound_url(url)


# ---------------------------------------------------------------------------- deliveries


def new_delivery(
    hook, body: dict[str, Any], *, event_id=None, created_by=None, redelivery_of=None, max_attempts=None
):
    from virelo.db.models_devplatform import WebhookDelivery

    return WebhookDelivery(
        id=uuid.uuid4(),
        workspace_id=hook.workspace_id,
        webhook_id=hook.id,
        event_id=event_id,
        event_type=str(body.get("type", "")),
        payload=body,
        status="pending",
        attempts=0,
        max_attempts=max_attempts or len(RETRY_SCHEDULE),
        response_body="",
        error="",
        created_by=created_by,
        redelivery_of=redelivery_of,
    )


async def start_delivery(delivery_id: uuid.UUID) -> bool:
    """Start the durable delivery workflow. False (and the delivery stays pending) if Temporal is down."""
    from virelo.config import get_settings
    from virelo.temporal_client import get_client
    from virelo.workflows.webhooks import WebhookDeliveryWorkflow

    try:
        client = await get_client()
        await client.start_workflow(
            WebhookDeliveryWorkflow.run,
            str(delivery_id),
            id=f"webhook-delivery-{delivery_id}",
            task_queue=get_settings().temporal_task_queue,
        )
        return True
    except Exception as e:
        log.warning("could not start webhook delivery %s: %s", delivery_id, type(e).__name__)
        await _mark_unqueued(delivery_id)
        return False


async def _mark_unqueued(delivery_id: uuid.UUID) -> None:
    """A delivery whose workflow could not be started is marked failed, so it can be redelivered."""
    from sqlalchemy import func, update

    from virelo.db import db_session
    from virelo.db.models_devplatform import WebhookDelivery

    try:
        async with db_session(is_admin=True) as s:
            await s.execute(
                update(WebhookDelivery)
                .where(WebhookDelivery.id == delivery_id, WebhookDelivery.status == "pending")
                .values(
                    status="failed",
                    error="Could not be queued (the delivery system was unavailable). Redeliver it to retry.",
                    finished_at=func.now(),
                )
            )
    except Exception:
        log.exception("could not mark webhook delivery %s as failed", delivery_id)


async def prune_deliveries(s, workspace_id: uuid.UUID, cutoff: datetime) -> None:
    from virelo.db.models_devplatform import WebhookDelivery

    await s.execute(
        delete(WebhookDelivery).where(
            WebhookDelivery.workspace_id == workspace_id,
            WebhookDelivery.created_at < cutoff,
            WebhookDelivery.status.in_(("succeeded", "failed", "cancelled")),
        )
    )


@dataclass
class AttemptResult:
    ok: bool
    status: int | None = None
    body: str = ""
    error: str = ""
    duration_ms: int = 0
    # Retrying cannot help (410 Gone): stop now.
    permanent: bool = False
    # The URL is no longer allowed (security/outbound.py): the webhook is switched off with this reason.
    refused: bool = False


def _transport() -> httpx.AsyncBaseTransport:
    from virelo.security.outbound import outbound_transport

    return outbound_transport()


async def attempt(
    url: str,
    secret: str,
    payload: dict[str, Any],
    *,
    delivery_id: str,
    attempt_no: int,
    transport: httpx.AsyncBaseTransport | None = None,
) -> AttemptResult:
    """Send one signed POST. Never raises; the result says what happened."""
    body = encode_body(payload)
    headers = {
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
        SIGNATURE_HEADER: sign(secret, body),
        "Virelo-Event-Id": str(payload.get("id", "")),
        "Virelo-Event-Type": str(payload.get("type", "")),
        "Virelo-Delivery-Id": delivery_id,
        "Virelo-Delivery-Attempt": str(attempt_no),
    }
    start = time.monotonic()
    if transport is None:
        # Checked again before every send: DNS may have changed since the URL was saved, and a webhook saved
        # before the https rule may still point at a public http:// URL. (The transport enforces the same rule
        # on the address it dials.)
        from virelo.security.outbound import OutboundRefused, OutboundUnresolvable, check_outbound_url

        try:
            await check_outbound_url(url)
        except OutboundUnresolvable as e:
            return AttemptResult(False, None, "", str(e), int((time.monotonic() - start) * 1000))
        except OutboundRefused as e:
            ms = int((time.monotonic() - start) * 1000)
            return AttemptResult(False, None, "", f"Not sent: {e}", ms, permanent=True, refused=True)
    try:
        async with asyncio.timeout(ATTEMPT_DEADLINE_S):
            return await _send(url, body, headers, transport, start)
    except TimeoutError:
        ms = int((time.monotonic() - start) * 1000)
        return AttemptResult(False, None, "", f"Timed out after {int(ATTEMPT_DEADLINE_S)} s", ms)


async def _send(
    url: str, body: bytes, headers: dict[str, str], transport: httpx.AsyncBaseTransport | None, start: float
) -> AttemptResult:
    try:
        async with (
            httpx.AsyncClient(
                timeout=httpx.Timeout(TIMEOUT_S),
                follow_redirects=False,
                trust_env=False,
                transport=transport or _transport(),
            ) as c,
            c.stream("POST", url, content=body, headers=headers) as r,
        ):
            chunks = bytearray()
            async for chunk in r.aiter_bytes():
                chunks += chunk
                if len(chunks) >= MAX_RESPONSE_BYTES:
                    break
            # NUL cannot be stored in Postgres text: a receiver answering with binary data made recording the
            # outcome fail, so Temporal retried the activity, POSTing the event again each time.
            text = (
                bytes(chunks[:MAX_RESPONSE_BYTES]).decode("utf-8", errors="replace").replace("\x00", "\ufffd")
            )
            ms = int((time.monotonic() - start) * 1000)
            if 200 <= r.status_code < 300:
                return AttemptResult(True, r.status_code, text, "", ms)
            err = f"HTTP {r.status_code}"
            if r.is_redirect:
                err += " (redirects are not followed; use the final URL)"
            return AttemptResult(False, r.status_code, text, err, ms, permanent=r.status_code == 410)
    except (httpx.HTTPError, httpcore.ConnectError, ValueError, OSError) as e:
        ms = int((time.monotonic() - start) * 1000)
        msg = str(e) or type(e).__name__
        if "private or internal" in msg:
            msg = "Refused: the host now resolves to a private or internal address."
        return AttemptResult(False, None, "", f"{type(e).__name__}: {msg}".replace("\x00", "")[:500], ms)
    except Exception as e:  # never let an unexpected client error fail the activity
        log.warning("webhook attempt failed unexpectedly: %s", type(e).__name__)
        ms = int((time.monotonic() - start) * 1000)
        return AttemptResult(False, None, "", f"Delivery error: {type(e).__name__}", ms)
