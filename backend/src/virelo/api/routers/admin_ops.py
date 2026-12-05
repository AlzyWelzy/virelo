# SPDX-License-Identifier: AGPL-3.0-or-later
"""Administration of jobs, resource usage, local quotas and model defaults/benchmarks.

Usage figures exist for administration, capacity planning, fairness and local quotas only. Virelo has no
billing: nothing here is a price, a charge or a balance, and nothing leaves the server.
"""

from __future__ import annotations

import csv
import io
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select, update

from virelo.api.deps import Principal, client_ip, superadmin
from virelo.config import get_settings
from virelo.db import db_session
from virelo.db.models import (
    AIModel,
    Asset,
    Job,
    Run,
    RunStatus,
    UsageEvent,
    User,
    Workspace,
    WorkspaceMember,
    WorkspaceRole,
)
from virelo.inference.catalog import CATALOG
from virelo.inference.registry import model_out
from virelo.jobs.base import KINDS, QUEUES, kind_available
from virelo.jobs.handlers.models_benchmark import SUPPORTED as BENCHMARK_TASKS
from virelo.jobs.service import ACTIVE, create_job, job_out
from virelo.services import capacity as capacity_info
from virelo.services.audit import audit
from virelo.services.quotas import (
    SETTING_KEY as QUOTA_SETTING,
)
from virelo.services.quotas import (
    QuotaValues,
    builtin_defaults,
    clean,
    installation_defaults,
    merge,
)
from virelo.services.settings_store import put_setting
from virelo.temporal_client import get_client

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(superadmin)])


class BenchmarkOptions(BaseModel):
    max_tokens: int = Field(default=256, ge=32, le=2048)
    concurrency: int = Field(default=4, ge=1, le=16)
    repeats: int = Field(default=3, ge=1, le=10)


USAGE_NOTE = "For administration, capacity planning and local quotas only. Virelo has no billing."


# ---------------------------------------------------------------------------- jobs


def _duration(a: datetime | None, b: datetime | None) -> float | None:
    return round((b - a).total_seconds(), 3) if a and b else None


def admin_job_out(j: Job, email: str | None, ws_name: str | None) -> dict[str, Any]:
    return {
        **job_out(j),
        "user_email": email,
        "workspace_name": ws_name,
        "workflow_id": j.workflow_id,
        "usage": j.usage,
        "wait_s": _duration(j.created_at, j.started_at),
        "run_s": _duration(j.started_at, j.finished_at),
    }


@router.get("/jobs")
async def list_jobs(
    status: RunStatus | None = None,
    kind: str = Query(default="", max_length=60),
    queue: str = Query(default="", max_length=60),
    workspace_id: uuid.UUID | None = None,
    user_id: uuid.UUID | None = None,
    q: str = Query(default="", max_length=200),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0, le=1_000_000_000),  # beyond int64 Postgres errors out
) -> dict:
    """Every job on the installation, newest first, with filters."""
    conds: list[Any] = []
    if kind:
        conds.append(Job.kind.startswith(kind))
    if queue:
        conds.append(Job.queue == queue)
    if workspace_id:
        conds.append(Job.workspace_id == workspace_id)
    if user_id:
        conds.append(Job.created_by == user_id)
    if q:
        conds.append(or_(User.email.ilike(f"%{q}%"), Workspace.name.ilike(f"%{q}%")))
    # Status counts use every filter except the status itself, so the filter chips show what each would give.
    listed = [*conds, Job.status == status] if status else conds
    async with db_session(is_admin=True) as s:
        base = (
            select(Job, User.email, Workspace.name)
            .join(User, User.id == Job.created_by, isouter=True)
            .join(Workspace, Workspace.id == Job.workspace_id, isouter=True)
            .where(*listed)
        )
        total = await s.scalar(select(func.count()).select_from(base.subquery()))
        rows = (await s.execute(base.order_by(Job.created_at.desc()).limit(limit).offset(offset))).all()
        counts = dict(
            (
                await s.execute(
                    select(Job.status, func.count())
                    .select_from(Job)
                    .join(User, User.id == Job.created_by, isouter=True)
                    .join(Workspace, Workspace.id == Job.workspace_id, isouter=True)
                    .where(*conds)
                    .group_by(Job.status)
                )
            ).all()
        )
    return {
        "items": [admin_job_out(j, e, w) for j, e, w in rows],
        "total": int(total or 0),
        "counts": {k.value: v for k, v in counts.items()},
        "kinds": sorted(KINDS),
        "queues": sorted(QUEUES),
        "kind_info": [
            {"kind": k.name, "queue": k.queue, "about": k.about, "available": kind_available(k)}
            for k in sorted(KINDS.values(), key=lambda k: (k.queue, k.name))
        ],
    }


@router.get("/jobs/{job_id}")
async def get_job(job_id: uuid.UUID) -> dict:
    async with db_session(is_admin=True) as s:
        row = (
            await s.execute(
                select(Job, User.email, Workspace.name)
                .join(User, User.id == Job.created_by, isouter=True)
                .join(Workspace, Workspace.id == Job.workspace_id, isouter=True)
                .where(Job.id == job_id)
            )
        ).first()
    if row is None:
        raise HTTPException(404, "Job not found")
    return admin_job_out(*row)


@router.post("/jobs/{job_id}/cancel")
async def cancel_job(job_id: uuid.UUID, request: Request, p: Principal = Depends(superadmin)) -> dict:
    async with db_session(is_admin=True) as s:
        j = await s.get(Job, job_id)
        if j is None:
            raise HTTPException(404, "Job not found")
        if j.status not in ACTIVE:
            raise HTTPException(409, f"The job is already {j.status.value}.")
        wf, ws = j.workflow_id, j.workspace_id
        await audit(
            s,
            "admin.job_cancel",
            actor=p.user.id,
            target_type="job",
            target_id=job_id,
            workspace_id=ws,
            ip=client_ip(request),
            kind=j.kind,
        )
    try:
        await (await get_client()).get_workflow_handle(wf).cancel()
    except Exception as e:
        raise HTTPException(503, f"Could not cancel: {type(e).__name__}") from e
    return {"ok": True}


# ---------------------------------------------------------------------------- usage

Group = Literal["user", "workspace"]


def _since(days: int) -> datetime:
    now = datetime.now(UTC)
    return (now - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)


async def _usage(s, days: int, group: Group, entity: uuid.UUID | None) -> dict[str, Any]:
    since = _since(days)
    ucol = UsageEvent.user_id if group == "user" else UsageEvent.workspace_id
    acol = Asset.created_by if group == "user" else Asset.workspace_id
    jcol = Job.created_by if group == "user" else Job.workspace_id
    u_filter = [UsageEvent.at >= since] + ([ucol == entity] if entity else [])
    day = func.date_trunc("day", UsageEvent.at)
    series = (
        await s.execute(
            select(
                day,
                UsageEvent.kind,
                UsageEvent.unit,
                func.sum(UsageEvent.quantity),
                func.sum(UsageEvent.gpu_seconds),
                func.count(),
            )
            .where(*u_filter)
            .group_by(day, UsageEvent.kind, UsageEvent.unit)
            .order_by(day)
        )
    ).all()
    totals = (
        await s.execute(
            select(
                ucol,
                UsageEvent.kind,
                UsageEvent.unit,
                func.sum(UsageEvent.quantity),
                func.sum(UsageEvent.gpu_seconds),
            )
            .where(*u_filter)
            .group_by(ucol, UsageEvent.kind, UsageEvent.unit)
        )
    ).all()
    storage = (
        await s.execute(
            select(acol, func.coalesce(func.sum(Asset.size_bytes), 0), func.count())
            .where(*([acol == entity] if entity else []))
            .group_by(acol)
        )
    ).all()
    aday = func.date_trunc("day", Asset.created_at)
    storage_added = (
        await s.execute(
            select(aday, func.coalesce(func.sum(Asset.size_bytes), 0))
            .where(Asset.created_at >= since, *([acol == entity] if entity else []))
            .group_by(aday)
            .order_by(aday)
        )
    ).all()
    jday = func.date_trunc("day", Job.created_at)
    jobs = (
        await s.execute(
            select(
                jday,
                Job.queue,
                func.count(),
                func.coalesce(func.sum(func.extract("epoch", Job.finished_at - Job.started_at)), 0),
                func.coalesce(func.avg(func.extract("epoch", Job.started_at - Job.created_at)), 0),
            )
            .where(Job.created_at >= since, *([jcol == entity] if entity else []))
            .group_by(jday, Job.queue)
            .order_by(jday)
        )
    ).all()

    by_model = (
        await s.execute(
            select(
                UsageEvent.model,
                UsageEvent.kind,
                UsageEvent.unit,
                func.count(),
                func.sum(UsageEvent.quantity),
                func.sum(UsageEvent.gpu_seconds),
            )
            .where(*u_filter)
            .group_by(UsageEvent.model, UsageEvent.kind, UsageEvent.unit)
            .order_by(func.sum(UsageEvent.gpu_seconds).desc().nulls_last(), func.count().desc())
            .limit(200)
        )
    ).all()

    ids = {r[0] for r in totals if r[0]} | {r[0] for r in storage if r[0]}
    names: dict[Any, tuple[str, str]] = {}
    if ids:
        if group == "user":
            for i, e, n in (
                await s.execute(select(User.id, User.email, User.name).where(User.id.in_(ids)))
            ).all():
                names[i] = (e, n)
        else:
            for i, n in (
                await s.execute(select(Workspace.id, Workspace.name).where(Workspace.id.in_(ids)))
            ).all():
                names[i] = (n, "")
    entities: dict[Any, dict[str, Any]] = {}

    def ent(i: Any) -> dict[str, Any]:
        if i not in entities:
            label, extra = names.get(i, ("(deleted)" if i else "(none)", ""))
            entities[i] = {
                "id": str(i) if i else None,
                "label": label,
                "name": extra,
                "usage": {},
                "gpu_seconds": 0.0,
                "storage_bytes": 0,
                "assets": 0,
            }
        return entities[i]

    for i, kind, unit, qty, gpu in totals:
        e = ent(i)
        e["usage"][kind] = {"quantity": float(qty or 0), "unit": unit}
        e["gpu_seconds"] += float(gpu or 0)
    for i, size, n in storage:
        e = ent(i)
        e["storage_bytes"], e["assets"] = int(size or 0), int(n or 0)
    kinds: dict[str, str] = {}
    for _d, kind, unit, *_ in series:
        kinds[kind] = unit
    return {
        "note": USAGE_NOTE,
        "group": group,
        "days": days,
        "since": since.isoformat(),
        "entity": str(entity) if entity else None,
        "kinds": [{"kind": k, "unit": u} for k, u in sorted(kinds.items())],
        "series": [
            {
                "day": d.date().isoformat(),
                "kind": kind,
                "unit": unit,
                "quantity": float(qty or 0),
                "gpu_seconds": float(gpu or 0),
                "events": int(n),
            }
            for d, kind, unit, qty, gpu, n in series
        ],
        "storage_added": [{"day": d.date().isoformat(), "bytes": int(b or 0)} for d, b in storage_added],
        "jobs": [
            {
                "day": d.date().isoformat(),
                "queue": queue,
                "count": int(n),
                "run_seconds": round(float(run or 0), 1),
                "mean_wait_seconds": round(float(wait or 0), 2),
            }
            for d, queue, n, run, wait in jobs
        ],
        "entities": sorted(
            entities.values(),
            key=lambda e: (-sum(v["quantity"] for v in e["usage"].values()), -e["storage_bytes"]),
        ),
        "storage_total_bytes": sum(int(r[1] or 0) for r in storage),
        "models": [
            {
                "model": model or "",
                "kind": kind,
                "unit": unit,
                "events": int(n),
                "quantity": float(qty or 0),
                "gpu_seconds": round(float(gpu or 0), 3),
            }
            for model, kind, unit, n, qty, gpu in by_model
        ],
    }


@router.get("/usage")
async def usage(
    days: int = Query(default=30, ge=1, le=366),
    group: Group = "user",
    entity: uuid.UUID | None = Query(default=None, alias="id"),
) -> dict:
    """Resource usage over time from usage_events (tokens, embedding characters, GPU seconds, media), per user or
    per workspace, plus current storage and job queue statistics."""
    async with db_session(is_admin=True) as s:
        return await _usage(s, days, group, entity)


_FORMULA = ("=", "+", "-", "@", "\t", "\r")


def csv_cell(v: Any) -> Any:
    """Neutralise spreadsheet formula injection in user-controlled text (names, emails)."""
    if isinstance(v, str) and v.startswith(_FORMULA):
        return "'" + v
    return v


def usage_csv(data: dict[str, Any], rows: list[tuple]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(
        ["day", data["group"], f"{data['group']}_id", "kind", "unit", "quantity", "gpu_seconds", "events"]
    )
    for r in rows:
        w.writerow([csv_cell(c) for c in r])
    return buf.getvalue()


@router.get("/usage.csv")
async def usage_export(
    request: Request,
    days: int = Query(default=30, ge=1, le=366),
    group: Group = "user",
    p: Principal = Depends(superadmin),
) -> Response:
    """Daily usage per user or workspace as CSV, for local quota reviews and capacity planning (not billing)."""
    since = _since(days)
    ucol = UsageEvent.user_id if group == "user" else UsageEvent.workspace_id
    day = func.date_trunc("day", UsageEvent.at)
    async with db_session(is_admin=True) as s:
        label = (
            select(User.id.label("id"), User.email.label("label"))
            if group == "user"
            else select(Workspace.id.label("id"), Workspace.name.label("label"))
        ).subquery()
        rows = (
            await s.execute(
                select(
                    day,
                    label.c.label,
                    ucol,
                    UsageEvent.kind,
                    UsageEvent.unit,
                    func.sum(UsageEvent.quantity),
                    func.sum(UsageEvent.gpu_seconds),
                    func.count(),
                )
                .join(label, label.c.id == ucol, isouter=True)
                .where(UsageEvent.at >= since)
                .group_by(day, label.c.label, ucol, UsageEvent.kind, UsageEvent.unit)
                .order_by(day, label.c.label)
            )
        ).all()
        await audit(s, "admin.usage_export", actor=p.user.id, ip=client_ip(request), group=group, days=days)
    out = [
        (
            d.date().isoformat(),
            lbl or "",
            str(i) if i else "",
            k,
            u,
            round(float(q or 0), 3),
            round(float(g or 0), 3),
            n,
        )
        for d, lbl, i, k, u, q, g, n in rows
    ]
    body = usage_csv({"group": group}, out)
    fname = f"virelo-usage-local-quotas-{group}-{days}d-{datetime.now(UTC).date().isoformat()}.csv"
    return Response(
        body,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{fname}"', "X-Virelo-Note": USAGE_NOTE},
    )


@router.get("/storage")
async def storage() -> dict:
    """Object storage used by files and generated media, by kind."""
    async with db_session(is_admin=True) as s:
        rows = (
            await s.execute(
                select(Asset.kind, func.count(), func.coalesce(func.sum(Asset.size_bytes), 0)).group_by(
                    Asset.kind
                )
            )
        ).all()
    by_kind = {k: {"assets": int(n), "bytes": int(b)} for k, n, b in rows}
    return {
        "total_bytes": sum(v["bytes"] for v in by_kind.values()),
        "assets": sum(v["assets"] for v in by_kind.values()),
        "by_kind": by_kind,
    }


# ---------------------------------------------------------------------------- quotas


@router.get("/quotas/defaults")
async def get_quota_defaults() -> dict:
    async with db_session(is_admin=True) as s:
        inst = await installation_defaults(s)
    return {"builtin": builtin_defaults(), "installation": inst, "effective": merge(inst, None)}


@router.put("/quotas/defaults")
async def put_quota_defaults(body: QuotaValues, request: Request, p: Principal = Depends(superadmin)) -> dict:
    values = clean(body.model_dump())
    async with db_session(is_admin=True) as s:
        await put_setting(s, QUOTA_SETTING, values, None, actor=p.user.id)
        await audit(s, "admin.quota_defaults", actor=p.user.id, ip=client_ip(request), quotas=values)
    return {"builtin": builtin_defaults(), "installation": values, "effective": merge(values, None)}


@router.get("/quotas/users")
async def quota_users(
    q: str = Query(default="", max_length=200), limit: int = Query(default=200, ge=1, le=1000)
) -> list:
    """Every user's own quota overrides, the effective limits, and what they currently use."""
    since = datetime.now(UTC) - timedelta(days=1)
    async with db_session(is_admin=True) as s:
        inst = await installation_defaults(s)
        stmt = select(User).order_by(User.email).limit(limit)
        if q:
            stmt = stmt.where(or_(User.email.ilike(f"%{q}%"), User.name.ilike(f"%{q}%")))
        users = (await s.scalars(stmt)).all()
        ids = [u.id for u in users]
        storage = dict(
            (
                await s.execute(
                    select(Asset.created_by, func.coalesce(func.sum(Asset.size_bytes), 0))
                    .where(Asset.created_by.in_(ids))
                    .group_by(Asset.created_by)
                )
            ).all()
        )
        jobs = dict(
            (
                await s.execute(
                    select(Job.created_by, func.count())
                    .where(Job.created_by.in_(ids), Job.status.in_(ACTIVE))
                    .group_by(Job.created_by)
                )
            ).all()
        )
        runs = dict(
            (
                await s.execute(
                    select(Run.created_by, func.count())
                    .where(Run.created_by.in_(ids), Run.status.in_(ACTIVE))
                    .group_by(Run.created_by)
                )
            ).all()
        )
        tokens = dict(
            (
                await s.execute(
                    select(UsageEvent.user_id, func.coalesce(func.sum(UsageEvent.quantity), 0))
                    .where(
                        UsageEvent.user_id.in_(ids), UsageEvent.at > since, UsageEvent.kind == "llm_tokens"
                    )
                    .group_by(UsageEvent.user_id)
                )
            ).all()
        )
        owned = dict(
            (
                await s.execute(
                    select(WorkspaceMember.user_id, func.count())
                    .where(WorkspaceMember.user_id.in_(ids), WorkspaceMember.role == WorkspaceRole.owner)
                    .group_by(WorkspaceMember.user_id)
                )
            ).all()
        )
    return [
        {
            "id": str(u.id),
            "email": u.email,
            "name": u.name,
            "status": u.status.value,
            "quotas": clean(u.quotas),
            "effective": merge(inst, u.quotas),
            "used": {
                "storage_gb": round(int(storage.get(u.id, 0)) / 1024**3, 3),
                "active_jobs": int(jobs.get(u.id, 0)),
                "active_runs": int(runs.get(u.id, 0)),
                "tokens_24h": int(tokens.get(u.id, 0)),
                "owned_workspaces": int(owned.get(u.id, 0)),
            },
        }
        for u in users
    ]


# ---------------------------------------------------------------------------- models


async def _admin_workspace(s, user_id: uuid.UUID) -> uuid.UUID:
    ws_id = await s.scalar(
        select(WorkspaceMember.workspace_id)
        .where(WorkspaceMember.user_id == user_id)
        .order_by(WorkspaceMember.created_at)
        .limit(1)
    )
    if ws_id is None:
        raise HTTPException(409, "Create a workspace first; administrative jobs are recorded in it.")
    return ws_id


@router.put("/models/{model_id}/default")
async def set_default(model_id: str, request: Request, p: Principal = Depends(superadmin)) -> dict:
    """Mark an installed model as the default for its task (one per task)."""
    async with db_session(is_admin=True) as s:
        m = await s.get(AIModel, model_id)
        if m is None:
            raise HTTPException(404, "Unknown model")
        if m.status != "installed":
            raise HTTPException(409, "Install the model before making it the default.")
        await s.execute(
            update(AIModel).where(AIModel.task == m.task, AIModel.id != m.id).values(default_for_task=False)
        )
        m.default_for_task = True
        m.updated_at = func.now()
        await audit(
            s,
            "admin.model_default",
            actor=p.user.id,
            target_type="model",
            target_id=model_id,
            ip=client_ip(request),
            task=m.task,
        )
        await s.flush()
        await s.refresh(m)
        return model_out(m)


@router.post("/models/{model_id}/benchmark", status_code=202)
async def benchmark_model(
    model_id: str, request: Request, body: BenchmarkOptions | None = None, p: Principal = Depends(superadmin)
) -> dict:
    async with db_session(is_admin=True) as s:
        m = await s.get(AIModel, model_id)
        if m is None:
            raise HTTPException(404, "Unknown model")
        if m.status != "installed":
            raise HTTPException(409, "Install the model before benchmarking it.")
        if m.task not in BENCHMARK_TASKS:
            raise HTTPException(409, f"Benchmarks for {m.task} models are not available yet.")
        running = await s.scalar(
            select(func.count())
            .select_from(Job)
            .where(
                Job.kind == "models.benchmark",
                Job.status.in_(ACTIVE),
                Job.input["model_id"].astext == model_id,
            )
        )
        if running:
            raise HTTPException(409, "A benchmark of this model is already running.")
        ws_id = await _admin_workspace(s, p.user.id)
        await audit(
            s,
            "admin.model_benchmark",
            actor=p.user.id,
            target_type="model",
            target_id=model_id,
            ip=client_ip(request),
        )
    payload = {**(body or BenchmarkOptions()).model_dump(), "model_id": model_id}
    job = await create_job(p.user, ws_id, "models.benchmark", payload, priority=2)
    return job_out(job)


@router.get("/models/runtime")
async def models_runtime(days: int = Query(default=30, ge=1, le=366)) -> dict:
    """For every catalog model: the service and job queues that run it, whether those can run on this
    installation, and how it performed in practice (usage records of the last `days` days: events, quantity,
    GPU seconds), next to the job timings of its kinds. Media models have no synthetic benchmark; these
    observed figures are their performance record."""
    since = _since(days)
    async with db_session(is_admin=True) as s:
        rows = (
            await s.execute(
                select(
                    UsageEvent.model,
                    UsageEvent.kind,
                    UsageEvent.unit,
                    func.count(),
                    func.sum(UsageEvent.quantity),
                    func.sum(UsageEvent.gpu_seconds),
                )
                .where(UsageEvent.at >= since, UsageEvent.model != "")
                .group_by(UsageEvent.model, UsageEvent.kind, UsageEvent.unit)
            )
        ).all()
        run_s = func.extract("epoch", Job.finished_at - Job.started_at)
        wait_s = func.extract("epoch", Job.started_at - Job.created_at)
        timings = {
            kind: {
                "jobs": int(n),
                "succeeded": int(ok or 0),
                "failed": int(bad or 0),
                "median_run_s": round(float(med), 2) if med is not None else None,
                "p95_run_s": round(float(p95), 2) if p95 is not None else None,
                "mean_wait_s": round(float(wait), 2) if wait is not None else None,
            }
            for kind, n, ok, bad, med, p95, wait in (
                await s.execute(
                    select(
                        Job.kind,
                        func.count(),
                        func.count().filter(Job.status == RunStatus.succeeded),
                        func.count().filter(Job.status == RunStatus.failed),
                        func.percentile_cont(0.5)
                        .within_group(run_s)
                        .filter(Job.status == RunStatus.succeeded),
                        func.percentile_cont(0.95)
                        .within_group(run_s)
                        .filter(Job.status == RunStatus.succeeded),
                        func.avg(wait_s),
                    )
                    .where(Job.created_at >= since)
                    .group_by(Job.kind)
                )
            ).all()
        }
        registry = (await s.execute(select(AIModel.id, AIModel.task, AIModel.repo))).all()
    task_of = {i: t for i, t, _r in registry}
    # Catalog entries know the ComfyUI file names; models added through the API are matched by id and repo.
    known = {e["id"] for e in CATALOG}
    entries = [*CATALOG, *({"id": i, "repo": r} for i, _t, r in registry if i not in known)]
    observed = capacity_info.attribute_usage(
        [(m or "", k, u, int(n), float(q or 0), float(g or 0)) for m, k, u, n, q, g in rows], entries
    )
    gpu_mode = get_settings().gpu_count > 0
    out = {}
    for model_id, task in task_of.items():
        rt = capacity_info.runtime_for(task)
        out[model_id] = {
            **rt,
            "available": all(kind_available(KINDS[k]) for k in rt["kinds"])
            and (gpu_mode or rt["service"] not in capacity_info.GPU_ONLY_SERVICES),
            "observed": observed.get(model_id, []),
            "job_timings": {k: timings[k] for k in rt["kinds"] if k in timings},
        }
    return {"days": days, "since": since.isoformat(), "models": out}


@router.get("/capacity/services")
async def capacity_services() -> dict:
    """Reachability of the inference services (chat, embeddings, reranker, ComfyUI, speech), with the GPU
    memory ComfyUI reports. On CPU-only installations the GPU services are not expected to run."""
    return {
        "gpu_mode": get_settings().gpu_count > 0,
        "services": await capacity_info.probe_services(),
    }
