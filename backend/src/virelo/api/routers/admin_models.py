# SPDX-License-Identifier: AGPL-3.0-or-later
"""Administration of models and capacity: the model registry, installs, and what the hardware is doing."""

from __future__ import annotations

import os

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select

from virelo.api.deps import Principal, client_ip, superadmin
from virelo.config import get_settings
from virelo.db import db_session
from virelo.db.models import AIModel, Job, WorkspaceMember
from virelo.inference.registry import model_out, sync_catalog
from virelo.jobs.base import KINDS, QUEUES
from virelo.jobs.service import ACTIVE, create_job, job_out
from virelo.services.audit import audit

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(superadmin)])

PROMETHEUS = "http://prometheus:9090"


@router.get("/models")
async def list_models(sync: bool = False) -> list[dict]:
    if sync:
        await sync_catalog()
    async with db_session(is_admin=True) as s:
        rows = (await s.scalars(select(AIModel).order_by(AIModel.task, AIModel.id))).all()
        return [model_out(m) for m in rows]


@router.post("/models/{model_id}/install", status_code=202)
async def install_model(model_id: str, request: Request, p: Principal = Depends(superadmin)) -> dict:
    async with db_session(is_admin=True) as s:
        m = await s.get(AIModel, model_id)
        if not m:
            raise HTTPException(404, "Unknown model")
        if m.status in ("queued", "downloading"):
            raise HTTPException(409, "This model is already being installed.")
        ws_id = await s.scalar(
            select(WorkspaceMember.workspace_id)
            .where(WorkspaceMember.user_id == p.user.id)
            .order_by(WorkspaceMember.created_at)
            .limit(1)
        )
        if ws_id is None:
            raise HTTPException(409, "Create a workspace first; install jobs are recorded in it.")
        m.status, m.error = "queued", ""
        await audit(
            s,
            "admin.model_install",
            actor=p.user.id,
            target_type="model",
            target_id=model_id,
            ip=client_ip(request),
        )
    job = await create_job(p.user, ws_id, "models.install", {"model_id": model_id}, priority=2)
    return job_out(job)


async def _prom(q: str) -> list[dict]:
    try:
        async with httpx.AsyncClient(timeout=4, trust_env=False) as c:
            r = await c.get(f"{PROMETHEUS}/api/v1/query", params={"query": q})
            r.raise_for_status()
            return r.json()["data"]["result"]
    except (httpx.HTTPError, KeyError, ValueError):
        return []


@router.get("/capacity")
async def capacity() -> dict:
    """GPU memory and utilisation, disk, and the job queues: enough to decide what can run where."""
    gpus: dict[str, dict] = {}
    for key, q in (
        ("memory_used_mb", "DCGM_FI_DEV_FB_USED"),
        ("memory_free_mb", "DCGM_FI_DEV_FB_FREE"),
        ("utilization_pct", "DCGM_FI_DEV_GPU_UTIL"),
        ("temperature_c", "DCGM_FI_DEV_GPU_TEMP"),
        ("power_w", "DCGM_FI_DEV_POWER_USAGE"),
    ):
        for r in await _prom(q):
            g = gpus.setdefault(r["metric"].get("gpu", "?"), {"name": r["metric"].get("modelName", "")})
            g[key] = float(r["value"][1])
    st = os.statvfs(get_settings().models_dir)
    async with db_session(is_admin=True) as s:
        counts = (
            await s.execute(
                select(Job.queue, Job.status, func.count(), func.min(Job.created_at))
                .where(Job.status.in_(ACTIVE))
                .group_by(Job.queue, Job.status)
            )
        ).all()
        now = await s.scalar(select(func.now()))
        installed = (
            await s.execute(
                select(AIModel.id, AIModel.task, AIModel.gpu, AIModel.vram_gb).where(
                    AIModel.status == "installed"
                )
            )
        ).all()
    gpu_mode = get_settings().gpu_count > 0
    queues: dict[str, dict] = {}
    for name, info in QUEUES.items():
        kinds = sorted(k.name for k in KINDS.values() if k.queue == name)
        queues[name] = {
            **info,
            "queued": 0,
            "running": 0,
            "oldest_queued_s": None,
            "kinds": kinds,
            # GPU queues have no backing service (ComfyUI, speech) on CPU-only installs.
            "available": not (info["resource"].startswith("gpu") and not gpu_mode),
        }
    for queue, status, n, oldest in counts:
        if queue in queues:
            queues[queue][status.value] = n
            if status.value == "queued" and oldest is not None:
                queues[queue]["oldest_queued_s"] = round((now - oldest).total_seconds(), 1)
    return {
        "gpu_mode": gpu_mode,
        "gpus": [{"index": int(k) if k.isdigit() else k, **v} for k, v in sorted(gpus.items())],
        "gpu_metrics_available": bool(gpus),
        "disk": {
            "models_free_gb": round(st.f_bavail * st.f_frsize / 1e9, 1),
            "models_total_gb": round(st.f_blocks * st.f_frsize / 1e9, 1),
        },
        "queues": queues,
        "installed_models": [{"id": i, "task": t, "gpu": g, "vram_gb": v} for i, t, g, v in installed],
    }
