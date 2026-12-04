# SPDX-License-Identifier: AGPL-3.0-or-later
"""Model registry: catalog sync, install status from disk, and the model-install job."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

from pydantic import BaseModel
from sqlalchemy import select

from virelo.config import get_settings
from virelo.db import db_session
from virelo.db.models import AIModel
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
        for m in existing.values():
            on_disk = installed_info(m.repo) is not None
            if on_disk and m.status in ("available", "failed"):
                m.status, m.error = "installed", ""
            elif not on_disk and m.status == "installed":
                m.status = "available"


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


@job_kind(
    "models.install",
    queue="downloads",
    input_model=InstallIn,
    timeout_s=6 * 3600,
    max_attempts=3,
    about="Download a model from the catalog into the local models directory",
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
