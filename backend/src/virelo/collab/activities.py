# SPDX-License-Identifier: AGPL-3.0-or-later
"""Temporal activities for collaboration and data management."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from temporalio import activity
from temporalio.exceptions import ApplicationError

from virelo.collab import maintenance, notifications
from virelo.collab.portability import ArchiveError, Progress, personal_entries, store_archive
from virelo.db import db_session
from virelo.db.models_collab import DataExport


@dataclass
class PurgeInput:
    user_id: str
    actor_id: str | None
    reason: str


@dataclass
class ExportFailure:
    export_id: str
    error: str


def export_key(user_id: uuid.UUID, export_id: uuid.UUID) -> str:
    return f"exports/{user_id}/{export_id}.zip"


async def finish_export(
    export_id: uuid.UUID, key: str, sha: str, size: int, stats: dict[str, Any], progress: Progress
) -> uuid.UUID:
    """Mark an export ready and tell its owner. Returns the owner's id."""
    async with db_session(is_admin=True) as s:
        row = await s.get(DataExport, export_id)
        row.status, row.storage_key, row.sha256, row.size_bytes = "ready", key, sha, size
        row.stats = {**stats, **({"missing_files": progress.missing[:100]} if progress.missing else {})}
        row.finished_at = datetime.now(UTC)
        row.expires_at = datetime.now(UTC) + timedelta(days=maintenance.EXPORT_TTL_DAYS)
        row.error = ""
        user_id, kind, ws = row.user_id, row.kind, row.workspace_id
    what = "Your personal data export" if kind == "personal" else "Your workspace export"
    await notifications.notify(
        user_id,
        "export_ready",
        f"{what} is ready",
        body=f"Download it within {maintenance.EXPORT_TTL_DAYS} days, after which it is deleted.",
        link="/settings#data" if kind == "personal" else f"/w/{ws}/settings#data",
        workspace_id=ws,
        data={"export_id": str(export_id)},
        email_now=True,
    )
    return user_id


@activity.defn
async def run_personal_export(export_id: str) -> str:
    eid = uuid.UUID(export_id)
    async with db_session(is_admin=True) as s:
        row = await s.get(DataExport, eid)
        if row is None:
            raise ApplicationError("export not found", non_retryable=True)
        if row.status == "ready":
            return "ready"
        row.status = "running"
        user_id = row.user_id
    try:
        entries, stats = await personal_entries(user_id)
    except ArchiveError as e:
        raise ApplicationError(str(e), non_retryable=True) from e

    async def hb(p: Progress) -> None:
        activity.heartbeat({"progress": round(p.fraction, 3)})

    key = export_key(user_id, eid)
    sha, size, prog = await store_archive(key, entries, hb)
    await finish_export(eid, key, sha, size, stats, prog)
    return "ready"


@activity.defn
async def fail_export(f: ExportFailure) -> None:
    async with db_session(is_admin=True) as s:
        row = await s.get(DataExport, uuid.UUID(f.export_id))
        if row is not None and row.status in ("queued", "running"):
            row.status, row.error, row.finished_at = "failed", f.error[:2000], datetime.now(UTC)


@activity.defn
async def send_notification_digests() -> dict[str, int]:
    return await notifications.send_digests()


@activity.defn
async def apply_retention() -> dict[str, int]:
    return await maintenance.apply_retention()


@activity.defn
async def expire_exports() -> dict[str, int]:
    return await maintenance.expire_exports()


@activity.defn
async def prune_history() -> dict[str, int]:
    return await maintenance.prune_history(heartbeat=activity.heartbeat)


@activity.defn
async def clean_storage() -> dict[str, int]:
    """Abandoned chunked uploads, missing file digests and knowledge documents whose file is gone."""
    out = await maintenance.clean_abandoned_uploads()
    activity.heartbeat("uploads")
    out |= await maintenance.fill_missing_digests(heartbeat=activity.heartbeat)
    out |= await maintenance.purge_knowledge_orphans()
    return out


@activity.defn
async def fill_asset_digest(asset_id: str) -> str:
    return await maintenance.fill_asset_digest(uuid.UUID(asset_id), heartbeat=activity.heartbeat)


async def start_asset_digest(asset_id: uuid.UUID) -> bool:
    """Start the background SHA-256 of an uploaded file. Never raises (the nightly maintenance catches up)."""
    from virelo.config import get_settings
    from virelo.temporal_client import get_client
    from virelo.workflows.collab import AssetDigestWorkflow

    try:
        await (await get_client()).start_workflow(
            AssetDigestWorkflow.run,
            str(asset_id),
            id=f"asset-digest-{asset_id}",
            task_queue=get_settings().temporal_task_queue,
        )
        return True
    except Exception:
        return False


@activity.defn
async def purge_account(inp: PurgeInput) -> dict[str, Any]:
    try:
        return await maintenance.purge_account(
            uuid.UUID(inp.user_id), uuid.UUID(inp.actor_id) if inp.actor_id else None, inp.reason
        )
    except maintenance.PurgeRefused as e:
        raise ApplicationError(str(e), non_retryable=True) from e


@activity.defn
async def purge_due_accounts() -> dict[str, int]:
    done = refused = 0
    for uid in await maintenance.due_deletions():
        activity.heartbeat(str(uid))
        try:
            await maintenance.purge_account(uid, None, "grace period ended")
            done += 1
        except maintenance.PurgeRefused:
            refused += 1
    return {"purged": done, "refused": refused}


@activity.defn
async def archive_idle_sessions() -> dict[str, int]:
    """Coding sessions without activity for VIRELO_CODING_SESSION_IDLE_DAYS are archived."""
    from virelo.services.coding_sessions import archive_idle

    return await archive_idle(heartbeat=activity.heartbeat)


COLLAB_ACTIVITIES = [
    archive_idle_sessions,
    run_personal_export,
    fail_export,
    send_notification_digests,
    apply_retention,
    expire_exports,
    prune_history,
    clean_storage,
    fill_asset_digest,
    purge_account,
    purge_due_accounts,
]
