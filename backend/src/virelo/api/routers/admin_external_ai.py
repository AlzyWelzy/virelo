# SPDX-License-Identifier: AGPL-3.0-or-later
"""Administration of bring-your-own-key external AI providers (docs/EXTERNAL_PROVIDERS.md).

Superadmin with MFA only; every change is audited. The switch is off by default. Switching it off makes every
external provider unreachable at once (running answers fail at their next model request) but deletes nothing:
workspaces' stored keys stay encrypted and inert until it is switched on again.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from virelo.api.deps import Principal, client_ip, superadmin
from virelo.api.routers.external_ai import kinds_out
from virelo.byok.catalog import ALL_KINDS
from virelo.byok.http import normalise_private_host
from virelo.byok.policy import ExternalAIPolicy, load_policy, save_policy
from virelo.db import db_session
from virelo.db.models import UsageEvent
from virelo.db.models_byok import ExternalAIModel, ExternalAIProvider
from virelo.services.audit import audit

router = APIRouter(prefix="/admin/external-ai", tags=["admin"], dependencies=[Depends(superadmin)])


async def _out(s, policy: ExternalAIPolicy) -> dict:
    by_kind = dict(
        (
            await s.execute(select(ExternalAIProvider.kind, func.count()).group_by(ExternalAIProvider.kind))
        ).all()
    )
    workspaces = await s.scalar(select(func.count(func.distinct(ExternalAIProvider.workspace_id))))
    models = await s.scalar(select(func.count()).select_from(ExternalAIModel))
    since = datetime.now(UTC) - timedelta(days=30)
    usage = (
        await s.execute(
            select(UsageEvent.model, func.sum(UsageEvent.quantity))
            .where(UsageEvent.kind == "llm_tokens", UsageEvent.model.like("ext:%"), UsageEvent.at > since)
            .group_by(UsageEvent.model)
            .order_by(func.sum(UsageEvent.quantity).desc())
            .limit(50)
        )
    ).all()
    return {
        **policy.as_dict(),
        "kinds": kinds_out(policy),
        "stats": {
            "providers_by_kind": {k: int(v) for k, v in by_kind.items()},
            "workspaces_with_providers": int(workspaces or 0),
            "models": int(models or 0),
            "tokens_30d": [{"model": m, "tokens": int(t or 0)} for m, t in usage],
        },
    }


@router.get("")
async def get_settings_() -> dict:
    async with db_session(is_admin=True) as s:
        return await _out(s, await load_policy(s))


class PolicyIn(BaseModel):
    enabled: bool
    allowed_kinds: list[str] = Field(default_factory=lambda: list(ALL_KINDS), max_length=len(ALL_KINDS))
    private_hosts: list[str] = Field(default_factory=list, max_length=50)


@router.put("")
async def update_settings(body: PolicyIn, request: Request, p: Principal = Depends(superadmin)) -> dict:
    unknown = sorted(set(body.allowed_kinds) - set(ALL_KINDS))
    if unknown:
        raise HTTPException(422, f"Unknown provider kind(s): {', '.join(unknown)}")
    try:
        hosts = frozenset(normalise_private_host(h) for h in body.private_hosts if h.strip())
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    new = ExternalAIPolicy(
        enabled=body.enabled,
        allowed_kinds=tuple(k for k in ALL_KINDS if k in body.allowed_kinds),
        private_hosts=hosts,
    )
    async with db_session(is_admin=True) as s:
        before = await load_policy(s)
        await save_policy(s, new, p.user.id)
        await audit(s, "admin.external_ai_update", actor=p.user.id, target_type="system_setting",
                    target_id="external_ai", ip=client_ip(request), before=before.as_dict(),
                    after=new.as_dict())  # fmt: skip
        return await _out(s, new)
