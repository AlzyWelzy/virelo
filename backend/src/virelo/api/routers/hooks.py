# SPDX-License-Identifier: AGPL-3.0-or-later
"""Incoming webhooks for automations: POST /api/hooks/<secret token>.

The token is the only credential (only its hash is stored), so the endpoint takes no session and needs no
Origin check. Unknown tokens, disabled automations and automations without a webhook trigger all get the same
404. Requests are rate limited per client address and per automation, and the body is capped.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qsl

from fastapi import APIRouter, HTTPException, Request, Response
from sqlalchemy import select

from virelo.api.deps import client_ip, rate_limit
from virelo.automation import graph as G
from virelo.automation import service
from virelo.automation.limits import limits
from virelo.db import db_session, xact_lock
from virelo.db.models_automation import Automation, AutomationRun, AutomationVersion
from virelo.security.tokens import token_hash

router = APIRouter(tags=["automations"])

TOKEN = re.compile(r"^whk_[A-Za-z0-9_-]{20,100}$")
SKIP_HEADERS = ("x-forwarded-", "x-real-ip", "cf-", "x-virelo")
KEEP_HEADERS = ("content-type", "user-agent")
# Shared secrets some senders put in headers (X-Gitlab-Token, X-Api-Key, ...): never stored, since run history,
# including the trigger payload, is readable by every member of the workspace.
SECRET_HEADER_WORDS = ("token", "secret", "key", "auth", "password", "passwd", "session", "cookie")


def _headers(request: Request) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in request.headers.items():
        k = k.lower()
        if any(w in k for w in SECRET_HEADER_WORDS):
            continue
        if k in KEEP_HEADERS or (k.startswith("x-") and not k.startswith(SKIP_HEADERS)):
            out[k] = v[:1000]
        if len(out) >= 30:
            break
    return out


def _no_constants(name: str) -> Any:
    raise ValueError(
        f"{name} is not valid JSON"
    )  # Python accepts NaN and Infinity; JSON (and Postgres) do not


def _parse(body: bytes, content_type: str) -> Any:
    if not body:
        return {}
    text = body.decode("utf-8", errors="replace")
    if "json" in content_type:
        try:
            return json.loads(text, parse_constant=_no_constants)
        except (ValueError, RecursionError):
            raise HTTPException(400, "The body is not valid JSON.") from None
    if "application/x-www-form-urlencoded" in content_type:
        return dict(parse_qsl(text, keep_blank_values=True))
    return text


NOT_FOUND = "Not found"


IDEMPOTENCY_HOURS = 24
IDEMPOTENCY_KEY = re.compile(r"^[\x21-\x7e]{1,200}$")  # printable ASCII, no spaces


def _idempotency_key(request: Request) -> str | None:
    raw = request.headers.get("idempotency-key")
    if raw is None:
        return None
    key = raw.strip()
    if not IDEMPOTENCY_KEY.match(key):
        raise HTTPException(400, "Idempotency-Key must be 1-200 printable ASCII characters without spaces.")
    return key


@router.post("/hooks/{token}", status_code=202)
async def receive(token: str, request: Request, response: Response) -> dict:
    lim = limits()
    await rate_limit(f"hook-ip:{client_ip(request)}", lim.webhook_per_ip_per_minute, 60)
    if not TOKEN.match(token):
        raise HTTPException(404, NOT_FOUND)
    idem = _idempotency_key(request)
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > lim.max_trigger_payload_bytes:
            raise HTTPException(413, "The request body is too large.")
    payload = {
        "body": _parse(bytes(body), request.headers.get("content-type", "")),
        "headers": _headers(request),
        "query": dict(request.query_params),
        "received_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    # The caller has no session; look the automation up by the token hash in the system context.
    async with db_session(is_admin=True) as s:
        a = await s.scalar(select(Automation).where(Automation.webhook_token_hash == token_hash(token)))
        if a is None or not a.enabled or a.run_as is None:
            raise HTTPException(404, NOT_FOUND)
        if idem is not None:
            # A sender retrying a delivery (same Idempotency-Key within 24 hours) gets the first run back
            # instead of starting a second one. The lock makes two copies arriving at once wait for each other.
            await xact_lock(s, f"hook-idempotency:{a.id}:{idem}")
            first = await s.scalar(
                select(AutomationRun)
                .where(
                    AutomationRun.automation_id == a.id,
                    AutomationRun.trigger == "webhook",
                    AutomationRun.created_at > datetime.now(UTC) - timedelta(hours=IDEMPOTENCY_HOURS),
                    AutomationRun.trigger_payload["idempotency_key"].astext == idem,
                )
                .order_by(AutomationRun.created_at)
                .limit(1)
            )
            if first is not None:
                response.status_code = 200
                return {"run_id": str(first.id), "status": first.status, "duplicate": True}
            payload["idempotency_key"] = idem
        await rate_limit(f"hook:{a.id}", lim.webhook_per_minute, 60)
        raw = await s.scalar(
            select(AutomationVersion.graph).where(
                AutomationVersion.automation_id == a.id, AutomationVersion.version == a.version
            )
        )
        g, problems = G.validate(raw or {})
        trigger = G.pick_trigger(g, "webhook") if g and not problems else None
        if trigger is None or trigger.type != "trigger.webhook":
            raise HTTPException(404, NOT_FOUND)
        run = await service.create_run(
            s,
            a,
            trigger="webhook",
            payload=payload,
            actor_id=a.run_as,
            created_by=None,
            trigger_node_id=trigger.id,
        )
    await service.launch(run)
    return {"run_id": str(run.id), "status": "queued"}
