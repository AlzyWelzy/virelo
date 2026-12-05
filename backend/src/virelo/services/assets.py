# SPDX-License-Identifier: AGPL-3.0-or-later
"""Creating assets (stored objects with provenance) and recording resource usage."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select

from virelo.db.models import Asset, Upload, UsageEvent
from virelo.services import storage
from virelo.services.files import kind_of, safe_name, sniff


def storage_key(workspace_id: uuid.UUID, asset_id: uuid.UUID, name: str) -> str:
    return f"ws/{workspace_id}/{asset_id}/{safe_name(name)}"


async def create_asset(
    s,
    *,
    workspace_id: uuid.UUID,
    created_by: uuid.UUID | None,
    data: bytes,
    name: str,
    source: str,
    provenance: dict[str, Any] | None = None,
    meta: dict[str, Any] | None = None,
    parent_id: uuid.UUID | None = None,
    job_id: uuid.UUID | None = None,
    mime: str | None = None,
) -> Asset:
    """Store bytes and insert the asset row in the caller's transaction (RLS applies)."""
    aid = uuid.uuid4()
    mime = mime or sniff(data[:8192], name)
    key = storage_key(workspace_id, aid, name)
    digest = await storage.put_bytes(key, data, mime)
    a = Asset(
        id=aid,
        workspace_id=workspace_id,
        created_by=created_by,
        kind=kind_of(mime),
        name=safe_name(name),
        mime=mime,
        size_bytes=len(data),
        sha256=digest,
        storage_key=key,
        source=source,
        provenance=provenance or {},
        meta=meta or {},
        parent_id=parent_id,
        job_id=job_id,
    )
    s.add(a)
    try:
        await s.flush()
    except Exception:
        # The row could not be written (for example its workspace was deleted at this moment): don't leave
        # the stored object behind without a row pointing at it.
        await _discard(key)
        raise
    emit_asset_created(s, a)
    return a


async def _discard(key: str) -> None:
    import contextlib

    with contextlib.suppress(Exception):
        await storage.delete(key)


def emit_asset_created(s, a: Asset) -> None:
    """Queue an `asset.created` event for when the caller's transaction commits."""
    from virelo.services.events import emit_on_commit

    emit_on_commit(
        s,
        a.workspace_id,
        "asset.created",
        {
            "asset_id": str(a.id),
            "name": a.name,
            "kind": a.kind,
            "mime": a.mime,
            "size_bytes": a.size_bytes,
            "sha256": a.sha256,
            "source": a.source,
            "job_id": str(a.job_id) if a.job_id else None,
            "parent_id": str(a.parent_id) if a.parent_id else None,
            "created_by": str(a.created_by) if a.created_by else None,
            "url": f"/api/assets/{a.id}/content",
        },
    )


# Chunked uploads started this recently count against the storage allowance while they are open, so many
# uploads started at once cannot together exceed it. Older abandoned ones stop counting; completing any upload
# checks the allowance again.
UPLOAD_RESERVATION = timedelta(hours=24)


async def storage_used_bytes(s, user_id: uuid.UUID, *, include_uploads: bool = False) -> int:
    used = int(
        await s.scalar(
            select(func.coalesce(func.sum(Asset.size_bytes), 0)).where(Asset.created_by == user_id)
        )
        or 0
    )
    if include_uploads:
        used += int(
            await s.scalar(
                select(func.coalesce(func.sum(Upload.size_bytes), 0)).where(
                    Upload.created_by == user_id,
                    Upload.created_at > func.now() - UPLOAD_RESERVATION,
                )
            )
            or 0
        )
    return used


def asset_out(a: Asset) -> dict[str, Any]:
    return {
        "id": str(a.id),
        "workspace_id": str(a.workspace_id),
        "kind": a.kind,
        "name": a.name,
        "mime": a.mime,
        "size_bytes": a.size_bytes,
        "sha256": a.sha256,
        "source": a.source,
        "provenance": a.provenance,
        "meta": a.meta,
        "parent_id": str(a.parent_id) if a.parent_id else None,
        "job_id": str(a.job_id) if a.job_id else None,
        "created_by": str(a.created_by) if a.created_by else None,
        "created_at": a.created_at.isoformat() if a.created_at else None,
        "url": f"/api/assets/{a.id}/content",
    }


async def record_usage(
    s,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID | None,
    kind: str,
    quantity: float,
    unit: str,
    gpu_seconds: float = 0.0,
    model: str = "",
    job_id: uuid.UUID | None = None,
    run_id: uuid.UUID | None = None,
) -> None:
    """Must run in an admin-context session (usage rows are system-written)."""
    s.add(
        UsageEvent(
            workspace_id=workspace_id,
            user_id=user_id,
            kind=kind,
            quantity=quantity,
            unit=unit,
            gpu_seconds=gpu_seconds,
            model=model,
            job_id=job_id,
            run_id=run_id,
        )
    )
