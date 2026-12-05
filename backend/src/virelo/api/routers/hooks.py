# SPDX-License-Identifier: AGPL-3.0-or-later
"""Incoming webhooks for automations: POST /api/hooks/<secret token>.

The token is the only credential (only its hash is stored), so the endpoint takes no session and needs no
Origin check. Unknown tokens, disabled automations and automations without a webhook trigger all get the same
404. Requests are rate limited per client address and per automation, and the body is capped.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qsl

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import select

from virelo.api.deps import client_ip, rate_limit
from virelo.automation import graph as G
from virelo.automation import service
from virelo.automation.limits import limits
from virelo.db import db_session
from virelo.db.models_automation import Automation, AutomationVersion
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


@router.post("/hooks/{token}", status_code=202)
async def receive(token: str, request: Request) -> dict:
    lim = limits()
    await rate_limit(f"hook-ip:{client_ip(request)}", lim.webhook_per_ip_per_minute, 60)
    if not TOKEN.match(token):
        raise HTTPException(404, NOT_FOUND)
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
