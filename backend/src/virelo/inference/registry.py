# SPDX-License-Identifier: AGPL-3.0-or-later
"""Model registry: catalog sync, install status from disk, and the model-install job."""

from __future__ import annotations

import asyncio
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel
from sqlalchemy import select

from virelo.config import get_settings
from virelo.db import db_session
from virelo.db.models import AIModel, Job, RunStatus
from virelo.inference.catalog import CATALOG
from virelo.jobs.base import JobContext, JobFailed, job_kind


def model_dir(repo: str) -> Path:
    return get_settings().models_dir / repo


def installed_info(repo: str) -> dict[str, Any] | None:
    meta = model_dir(repo) / ".virelo-model.json"
    if meta.exists():
        try:
            return json.loads(meta.read_text())
        except ValueError:
            return {}
    return None


def model_out(m: AIModel) -> dict[str, Any]:
    return {
        "id": m.id,
        "task": m.task,
        "repo": m.repo,
        "revision": m.revision,
        "backend": m.backend,
        "license": m.license,
        "commercial_use": m.commercial_use,
        "size_gb": m.size_gb,
        "vram_gb": m.vram_gb,
        "gpu": m.gpu,
        "status": m.status,
        "default_for_task": m.default_for_task,
        "notes": m.notes,
        "benchmark": m.benchmark,
        "error": m.error,
        "updated_at": m.updated_at.isoformat() if m.updated_at else None,
    }


async def sync_catalog() -> None:
    """Insert or refresh catalog entries and reconcile install status with what is on disk."""
    async with db_session(is_admin=True) as s:
        existing = {m.id: m for m in (await s.scalars(select(AIModel))).all()}
        for entry in CATALOG:
            e = {
                "include": [],
                "exclude": [],
                "revision": "main",
                "commercial_use": True,
                "gpu": None,
                "default_for_task": False,
                "notes": "",
                **{k: v for k, v in entry.items() if k != "comfy_links"},
            }
            m = existing.get(e["id"])
            if m is None:
                m = AIModel(status="available", benchmark={}, error="", **e)
                s.add(m)
                existing[m.id] = m
            else:
                for k, v in e.items():
                    if k not in ("id", "default_for_task"):
                        setattr(m, k, v)
        # Install jobs still queued or running, by model: a model "queued" or "downloading" without one
        # is left over from an install that never started or whose worker died, and would stay stuck.
        active = {
            str((inp or {}).get("model_id"))
            for inp in (
                await s.scalars(
                    select(Job.input).where(
                        Job.kind == "models.install", Job.status.in_((RunStatus.queued, RunStatus.running))
                    )
                )
            ).all()
        }
        now = datetime.now(UTC)
        for m in existing.values():
            on_disk = installed_info(m.repo) is not None
            age = (now - m.updated_at).total_seconds() if m.updated_at else None
            stale = stale_install_status(m.status, on_disk, m.id in active, age)
            if stale:
                m.status, m.error = stale
            elif on_disk and m.status in ("available", "failed"):
                m.status, m.error = "installed", ""
            elif not on_disk and m.status == "installed":
                m.status = "available"


# An install request marks the model "queued" a moment before its job row exists; give it this long.
STALE_GRACE_S = 120


def stale_install_status(
    status: str, on_disk: bool, has_active_job: bool, age_s: float | None
) -> tuple[str, str] | None:
    """The (status, error) a model in an install state should get when no install job backs it, or None."""
    if status not in ("queued", "downloading") or has_active_job:
        return None
    if age_s is not None and age_s < STALE_GRACE_S:
        return None
    if on_disk:
        return "installed", ""
    return "failed", "The install did not finish (no install job is queued or running). Start it again."


class InstallIn(BaseModel):
    model_id: str


async def _set(model_id: str, **values: Any) -> None:
    async with db_session(is_admin=True) as s:
        m = await s.get(AIModel, model_id)
        if m:
            for k, v in values.items():
                setattr(m, k, v)


def link_comfy_files(model_id: str) -> list[str]:
    """Expose a ComfyUI model's files in /models/comfyui/<folder>/ with relative symlinks (as
    services/comfyui/scripts/pull-models.sh does), so ComfyUI finds them by file name."""
    entry = next((e for e in CATALOG if e["id"] == model_id), None)
    if not entry or not entry.get("comfy_links"):
        return []
    root = get_settings().models_dir
    out = []
    for folder, rel in entry["comfy_links"]:
        src = model_dir(entry["repo"]) / rel
        if not src.is_file():
            raise JobFailed(f"Downloaded model is missing {rel}")
        dst = root / "comfyui" / folder / Path(rel).name
        dst.parent.mkdir(parents=True, exist_ok=True)
        target = os.path.relpath(src, dst.parent)
        if dst.is_symlink() or dst.exists():
            if dst.is_symlink() and os.readlink(dst) == target:
                out.append(str(dst.relative_to(root)))
                continue
            dst.unlink()
        dst.symlink_to(target)
        out.append(str(dst.relative_to(root)))
    return out


def _bytes_under(p: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(p):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


async def _install_unsuccessful(inp: InstallIn, status: str, error: str) -> None:
    """However an install job ends without success (cancelled, timed out, worker lost), the model must not
    stay "queued" or "downloading"."""
    async with db_session(is_admin=True) as s:
        m = await s.get(AIModel, inp.model_id)
        if m and m.status in ("queued", "downloading"):
            on_disk = installed_info(m.repo) is not None
            m.status = "installed" if on_disk else "failed"
            m.error = "" if on_disk else (error or f"Install {status}")[:2000]


@job_kind(
    "models.install",
    queue="downloads",
    input_model=InstallIn,
    timeout_s=6 * 3600,
    max_attempts=3,
    about="Download a model from the catalog into the local models directory",
    on_unsuccessful=_install_unsuccessful,
    direct=False,  # administrators only: POST /api/admin/models/{id}/install
)
async def install(ctx: JobContext, inp: InstallIn) -> dict:
    from virelo.inference.downloader import _token_from_env, download

    async with db_session(is_admin=True) as s:
        m = await s.get(AIModel, inp.model_id)
        if m is None:
            raise JobFailed(f"Unknown model {inp.model_id}")
        repo, rev, inc, exc, size = m.repo, m.revision, list(m.include), list(m.exclude), m.size_gb
        m.status, m.error = "downloading", ""
    target = model_dir(repo)
    expected = max(size, 0.1) * 1e9
    task = asyncio.create_task(
        asyncio.to_thread(
            download,
            repo,
            get_settings().models_dir,
            revision=rev,
            include=inc,
            exclude=exc,
            token=_token_from_env(),
            log=lambda *_a, **_k: None,
        )
    )
    try:
        while not task.done():
            got = await asyncio.to_thread(_bytes_under, target) if target.exists() else 0
            await ctx.progress(min(0.99, got / expected), f"{got / 1e9:.1f} GB")
            await asyncio.wait({task}, timeout=10)
        await task
    except (Exception, SystemExit) as e:
        await _set(inp.model_id, status="failed", error=str(e)[:2000])
        raise JobFailed(f"Download failed: {e}") from e
    linked = link_comfy_files(inp.model_id)
    await _set(inp.model_id, status="installed", error="")
    return {"linked": linked, "model_id": inp.model_id, "path": str(target), "bytes": _bytes_under(target)}
