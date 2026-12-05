# SPDX-License-Identifier: AGPL-3.0-or-later
"""Administration of the model gateway (docs/MODEL_GATEWAY.md): model aliases and recent usage.

Superadmin with MFA only; every change is audited. An alias is the stable name clients use (virelo-coder, ...);
pointing it at another served model changes what every IDE and agent using it gets, without touching their
configuration. The gateway picks up changes within ten seconds.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, StringConstraints, field_validator
from sqlalchemy import Integer, case, func, select

from virelo.api.deps import Principal, client_ip, superadmin
from virelo.db import db_session
from virelo.db.models import AIModel
from virelo.db.models_gateway import GatewayRequest, ModelAlias
from virelo.gateway import aliases as A
from virelo.gateway.fim import TEMPLATES
from virelo.services.audit import audit

router = APIRouter(prefix="/admin/gateway", tags=["admin"], dependencies=[Depends(superadmin)])

AliasName = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9._-]{1,63}$")]


class AliasIn(BaseModel):
    upstream: Literal["llm", "coder", "embed", "rerank"]
    served_model: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    model_id: str | None = Field(default=None, max_length=120)
    description: str = Field(default="", max_length=300)
    defaults: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True
    sort: int = Field(default=100, ge=0, le=10_000)

    @field_validator("defaults")
    @classmethod
    def _defaults(cls, v: dict[str, Any]) -> dict[str, Any]:
        """Only settings the gateway knows how to apply; anything else could change requests in surprising ways."""
        allowed = {"reasoning_effort", "fim", "temperature", "top_p"}
        unknown = set(v) - allowed
        if unknown:
            raise ValueError(
                f"unknown default(s): {', '.join(sorted(unknown))}; allowed: {', '.join(sorted(allowed))}"
            )
        if "reasoning_effort" in v and v["reasoning_effort"] not in ("low", "medium", "high"):
            raise ValueError("reasoning_effort must be low, medium or high")
        if "fim" in v and v["fim"] not in TEMPLATES:
            raise ValueError(f"fim must be one of: {', '.join(TEMPLATES)}")
        for k in ("temperature", "top_p"):
            if k in v and (not isinstance(v[k], int | float) or isinstance(v[k], bool) or not 0 <= v[k] <= 2):
                raise ValueError(f"{k} must be a number between 0 and 2")
        return v


def _alias_out(r: ModelAlias, live: dict[str, A.Alias]) -> dict:
    a = live.get(r.alias)
    return {
        "alias": r.alias,
        "upstream": r.upstream,
        "served_model": r.served_model,
        "model_id": r.model_id,
        "description": r.description,
        "defaults": r.defaults or {},
        "enabled": r.enabled,
        "sort": r.sort,
        "updated_at": r.updated_at.isoformat() if r.updated_at else None,
        "available": bool(a and a.available),
        "context_length": a.context_length if a else None,
        "capabilities": a.capabilities if a else {},
    }


@router.get("")
async def overview() -> dict:
    A.forget()  # show the current state, not the gateway's ten-second cache
    try:
        live = await A.all_aliases()
    except Exception:
        live = {}
    since = datetime.now(UTC) - timedelta(days=1)
    async with db_session(is_admin=True) as s:
        rows = (await s.scalars(select(ModelAlias).order_by(ModelAlias.sort, ModelAlias.alias))).all()
        models = (await s.scalars(select(AIModel).order_by(AIModel.task, AIModel.id))).all()
        usage = (
            await s.execute(
                select(
                    GatewayRequest.alias,
                    GatewayRequest.protocol,
                    func.count(),
                    func.sum(func.cast(GatewayRequest.status_code >= 400, Integer)),
                    func.coalesce(func.sum(GatewayRequest.prompt_tokens), 0),
                    func.coalesce(func.sum(GatewayRequest.completion_tokens), 0),
                    func.percentile_cont(0.5).within_group(GatewayRequest.ttft_ms),
                    func.percentile_cont(0.95).within_group(GatewayRequest.ttft_ms),
                    func.count(func.distinct(GatewayRequest.user_id)),
                    func.sum(case((GatewayRequest.status_code == 429, 1), else_=0)),
                    func.sum(case((GatewayRequest.status_code == 503, 1), else_=0)),
                )
                .where(GatewayRequest.created_at > since)
                .group_by(GatewayRequest.alias, GatewayRequest.protocol)
                .order_by(func.count().desc())
            )
        ).all()
    return {
        "aliases": [_alias_out(r, live) for r in rows],
        "models": [
            {"id": m.id, "task": m.task, "repo": m.repo, "license": m.license, "status": m.status}
            for m in models
        ],
        "fim_formats": list(TEMPLATES),
        "usage_24h": [
            {
                "alias": u[0],
                "protocol": u[1],
                "requests": u[2],
                "errors": int(u[3] or 0),
                "prompt_tokens": int(u[4]),
                "completion_tokens": int(u[5]),
                "ttft_p50_ms": None if u[6] is None else int(u[6]),
                "ttft_p95_ms": None if u[7] is None else int(u[7]),
                "users": u[8],
                "rate_limited": int(u[9] or 0),
                "busy": int(u[10] or 0),
            }
            for u in usage
        ],
    }


@router.put("/aliases/{alias}")
async def put_alias(
    alias: AliasName, body: AliasIn, request: Request, p: Principal = Depends(superadmin)
) -> dict:
    async with db_session(is_admin=True) as s:
        if body.model_id and not await s.get(AIModel, body.model_id):
            raise HTTPException(422, f"No model '{body.model_id}' in the model registry.")
        row = await s.get(ModelAlias, alias)
        before = None if row is None else {"served_model": row.served_model, "upstream": row.upstream}
        if row is None:
            row = ModelAlias(alias=alias)
            s.add(row)
        for k, v in body.model_dump().items():
            setattr(row, k, v)
        row.updated_by = p.user.id
        row.updated_at = datetime.now(UTC)
        await audit(
            s,
            "gateway.alias_update" if before else "gateway.alias_create",
            actor=p.user.id,
            target_type="model_alias",
            target_id=alias,
            ip=client_ip(request),
            before=before,
            after={"served_model": body.served_model, "upstream": body.upstream, "enabled": body.enabled},
        )
        await s.flush()
        await s.refresh(row)
        out = _alias_out(row, {})
    A.forget()
    return out


@router.delete("/aliases/{alias}", status_code=204)
async def delete_alias(alias: AliasName, request: Request, p: Principal = Depends(superadmin)) -> None:
    async with db_session(is_admin=True) as s:
        row = await s.get(ModelAlias, alias)
        if row is None:
            raise HTTPException(404, "Not found")
        await s.delete(row)
        await audit(
            s,
            "gateway.alias_delete",
            actor=p.user.id,
            target_type="model_alias",
            target_id=alias,
            ip=client_ip(request),
            served_model=row.served_model,
        )
    A.forget()
