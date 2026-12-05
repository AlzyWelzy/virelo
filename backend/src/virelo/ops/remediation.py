# SPDX-License-Identifier: AGPL-3.0-or-later
"""Asking the recovery service to restart a service, and recording the request and its outcome.

The worker never talks to Docker. It asks the recovery service (internal `ops` network, shared bearer
token), which applies its own allowlist and rate limits and is the only holder of restart rights. Every
request is recorded here as well (ops_actions, the incident timeline and the audit log), before the call, so
even a restart of the worker itself leaves a trace.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import httpx

from virelo.ops.settings import OpsSettings, ops_settings


async def call_recovery(
    service: str,
    *,
    reason: str,
    requested_by: str,
    incident_id: str = "",
    allow_protected: bool = False,
    s: OpsSettings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    s = s or ops_settings()
    if len(s.recovery_token) < 32:
        return {"result": "unavailable", "message": "the recovery service token is not configured"}
    try:
        # trust_env=False: the recovery service is on the internal network; an HTTP(S)_PROXY set for the
        # worker's outbound traffic must never receive this call (or its bearer token).
        async with httpx.AsyncClient(transport=transport, trust_env=False) as c:
            r = await c.post(
                f"{s.recovery_url}/v1/restart",
                headers={"Authorization": f"Bearer {s.recovery_token}"},
                json={
                    "service": service,
                    "reason": reason[:500],
                    "requested_by": requested_by,
                    "incident_id": incident_id,
                    "allow_protected": allow_protected,
                },
                timeout=150,
            )
    except httpx.HTTPError as e:
        return {"result": "unavailable", "message": f"recovery service unreachable: {type(e).__name__}"}
    try:
        body = r.json()
    except ValueError:
        body = {}
    if r.status_code == 401:
        return {"result": "unavailable", "message": "the recovery service rejected the token"}
    return {
        "result": str(body.get("result") or ("restarted" if r.status_code == 200 else "error")),
        "message": str(body.get("message") or f"HTTP {r.status_code}")[:1000],
        "restarts_last_hour": body.get("restarts_last_hour"),
    }


async def restart_service(
    service: str,
    *,
    reason: str,
    incident_id: str = "",
    actor: uuid.UUID | None = None,
    allow_protected: bool = False,
    s: OpsSettings | None = None,
) -> dict[str, Any]:
    """Record, request, record the outcome. Returns the outcome (`result`, `message`, `action_id`)."""
    from virelo.db import db_session
    from virelo.db.models_ops import OpsAction, OpsIncident, OpsIncidentEvent
    from virelo.ops import metrics
    from virelo.services.audit import audit

    requested_by = f"admin:{actor}" if actor else "auto"
    inc_uuid = uuid.UUID(incident_id) if incident_id else None
    action_id = uuid.uuid4()
    async with db_session(actor, is_admin=True) as sess:
        sess.add(
            OpsAction(
                id=action_id,
                at=datetime.now(UTC),
                action="restart",
                service=service,
                requested_by=requested_by,
                actor_user_id=actor,
                incident_id=inc_uuid,
                reason=reason[:2000],
                result="pending",
                message="requested",
            )
        )
        if inc_uuid:
            sess.add(
                OpsIncidentEvent(
                    incident_id=inc_uuid,
                    kind="action",
                    actor_user_id=actor,
                    message=f"Restart of '{service}' requested ({requested_by}).",
                    data={"action_id": str(action_id)},
                )
            )
    out = await call_recovery(
        service,
        reason=reason,
        requested_by=requested_by,
        incident_id=incident_id,
        allow_protected=allow_protected,
        s=s,
    )
    metrics.RESTARTS.labels(service, out["result"]).inc()
    async with db_session(actor, is_admin=True) as sess:
        a = await sess.get(OpsAction, action_id)
        if a is not None:
            a.result, a.message = out["result"], out["message"]
        if inc_uuid:
            msg = {
                "restarted": f"Recovery service restarted '{service}'.",
                "rate_limited": f"Restart of '{service}' refused by the rate limit: {out['message']}",
                "refused": f"Restart of '{service}' refused: {out['message']}",
            }.get(out["result"], f"Restart of '{service}' failed: {out['message']}")
            sess.add(
                OpsIncidentEvent(
                    incident_id=inc_uuid,
                    kind="action",
                    actor_user_id=actor,
                    message=msg,
                    data={"action_id": str(action_id), "result": out["result"]},
                )
            )
            if out["result"] in ("rate_limited", "refused") and not actor:
                inc = await sess.get(OpsIncident, inc_uuid)
                if inc is not None and not inc.escalated:
                    inc.escalated = True
                    sess.add(
                        OpsIncidentEvent(
                            incident_id=inc_uuid,
                            kind="escalated",
                            message="Automatic recovery is not allowed to continue; an "
                            "administrator needs to look at it.",
                        )
                    )
        await audit(
            sess,
            "ops.restart",
            actor=actor,
            target_type="service",
            target_id=service,
            result=out["result"],
            message=out["message"][:300],
            incident_id=incident_id,
            automatic=actor is None,
            allow_protected=allow_protected,
        )
    return {**out, "action_id": str(action_id), "service": service}
