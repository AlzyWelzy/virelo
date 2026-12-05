# SPDX-License-Identifier: AGPL-3.0-or-later
"""workspace.export and workspace.import: portable workspace archives."""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from datetime import UTC, datetime

from pydantic import BaseModel
from sqlalchemy import func, select

from virelo.collab.activities import export_key, finish_export
from virelo.collab.portability import (
    ArchiveError,
    Progress,
    import_archive,
    open_zip_from_storage,
    store_archive,
    workspace_entries,
)
from virelo.config import get_settings
from virelo.db import db_session
from virelo.db.models import Asset, Job, KnowledgeDocument, RunStatus, User, WorkspaceMember, WorkspaceRole
from virelo.db.models_collab import DataExport
from virelo.jobs.base import JobContext, JobFailed, job_kind, owned_by_ending_job
from virelo.services.assets import storage_used_bytes

MANAGERS = (WorkspaceRole.owner, WorkspaceRole.admin)


class ExportIn(BaseModel):
    export_id: uuid.UUID


class ImportIn(BaseModel):
    asset_id: uuid.UUID
    delete_archive: bool = True


async def _require_manager(workspace_id: uuid.UUID, user_id: uuid.UUID | None) -> uuid.UUID:
    if user_id is None:
        raise JobFailed("The person who started this job no longer exists.")
    async with db_session(user_id) as s:
        role = await s.scalar(
            select(WorkspaceMember.role).where(
                WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.user_id == user_id
            )
        )
    if role not in MANAGERS:
        raise JobFailed("Only workspace owners and admins can export or import a workspace.")
    return user_id


async def _export_failed(inp: ExportIn, status: str, error: str) -> None:
    async with db_session(is_admin=True) as s:
        row = await s.get(DataExport, inp.export_id)
        if row is not None and row.status in ("queued", "running") and owned_by_ending_job(row.workspace_id):
            row.status = "failed"
            row.error = "Cancelled." if status == "cancelled" else (error or "Export failed.")[:2000]
            row.finished_at = datetime.now(UTC)


@job_kind(
    "workspace.export",
    queue="cpu-default",
    input_model=ExportIn,
    timeout_s=6 * 3600,
    max_attempts=2,
    about="Export a workspace as a portable archive",
    on_unsuccessful=_export_failed,
    direct=False,  # started by POST /workspaces/{id}/export (owners and admins), which creates the export row
)
async def export_workspace(ctx: JobContext, inp: ExportIn) -> dict:
    user_id = await _require_manager(ctx.workspace_id, ctx.user_id)
    async with db_session(is_admin=True) as s:
        row = await s.get(DataExport, inp.export_id)
        if row is None or row.workspace_id != ctx.workspace_id or row.user_id != user_id:
            raise JobFailed("Export not found.")
        if row.status == "ready":
            return {"export_id": str(row.id), "size_bytes": row.size_bytes}
        row.status = "running"
    await ctx.progress(0.02, "collecting")
    try:
        entries, stats = await workspace_entries(ctx.workspace_id, user_id)
    except ArchiveError as e:
        raise JobFailed(str(e)) from e

    async def hb(p: Progress) -> None:
        await ctx.progress(0.05 + 0.9 * p.fraction, "writing archive")

    key = export_key(user_id, inp.export_id)
    sha, size, prog = await store_archive(key, entries, hb)
    await finish_export(inp.export_id, key, sha, size, stats, prog)
    return {"export_id": str(inp.export_id), "size_bytes": size, **stats}


@job_kind(
    "workspace.import",
    queue="cpu-default",
    input_model=ImportIn,
    timeout_s=6 * 3600,
    max_attempts=2,
    about="Import a workspace archive (from this or another Virelo installation) into this workspace",
    direct=False,  # started by POST /workspaces/{id}/import (owners and admins), which checks the archive
)
async def import_workspace(ctx: JobContext, inp: ImportIn) -> dict:
    user_id = await _require_manager(ctx.workspace_id, ctx.user_id)
    async with db_session(user_id) as s:
        job = await s.get(Job, ctx.job_id)
        if job is not None and "imported" in (job.output or {}):
            return {"imported": job.output["imported"]}  # a retried attempt after the import committed
        archive = await s.get(Asset, inp.asset_id)
        if archive is None or archive.workspace_id != ctx.workspace_id:
            raise JobFailed("The archive is not a file in this workspace.")
        key, archive_size = archive.storage_key, archive.size_bytes
        user = await s.get(User, user_id)
        allowance = int(float((user.quotas or {}).get("max_storage_gb", 50)) * 1024**3)
        used = await storage_used_bytes(s, user_id)
    st = get_settings()
    await ctx.progress(0.01, "reading archive")
    try:
        zf, tmp = await asyncio.to_thread(open_zip_from_storage, key, st.max_upload_bytes)
    except ArchiveError as e:
        raise JobFailed(str(e)) from e
    try:
        result = await import_archive(
            zf,
            workspace_id=ctx.workspace_id,
            user_id=user_id,
            job_id=ctx.job_id,
            max_file_bytes=st.max_upload_bytes,
            storage_allowance=max(0, allowance - used + archive_size * int(inp.delete_archive)),
            progress=ctx.progress,
        )
    except ArchiveError as e:
        raise JobFailed(str(e)) from e
    finally:
        zf.close()
        tmp.close()
    await ctx.progress(0.92, "starting re-indexing")
    started = await start_ingest_jobs(user_id, ctx.workspace_id, result.document_ids)
    if inp.delete_archive:
        await _delete_archive(user_id, inp.asset_id)
    return {"imported": result.stats, "indexing_jobs": started}


async def start_ingest_jobs(user_id: uuid.UUID, workspace_id: uuid.UUID, doc_ids: list[uuid.UUID]) -> int:
    """Queue `knowledge.ingest` for imported documents.

    These are system-started follow-ups of one import, so they skip the per-user concurrency admission that
    would otherwise refuse all but a few of them; the cpu-default queue's concurrency still bounds the load.
    """
    from virelo.jobs.runtime import JobWorkflow
    from virelo.temporal_client import get_client

    if not doc_ids:
        return 0
    client = await get_client()
    n = 0
    for doc_id in doc_ids:
        async with db_session(user_id) as s:
            job = Job(
                workspace_id=workspace_id,
                created_by=user_id,
                kind="knowledge.ingest",
                status=RunStatus.queued,
                priority=4,
                queue="cpu-default",
                input={"document_id": str(doc_id)},
                output={},
                progress=0.0,
                error="",
                usage={},
            )
            s.add(job)
            await s.flush()
            job.workflow_id = f"job-{job.id}"
            doc = await s.get(KnowledgeDocument, doc_id)
            if doc is not None:
                doc.meta = {**(doc.meta or {}), "job_id": str(job.id)}
            jid, wf = job.id, job.workflow_id
        try:
            await client.start_workflow(
                JobWorkflow.run, str(jid), id=wf, task_queue=get_settings().temporal_task_queue
            )
            n += 1
        except Exception as e:
            async with db_session(is_admin=True) as s:
                j = await s.get(Job, jid)
                j.status, j.error, j.finished_at = RunStatus.failed, f"Could not start: {e}", func.now()
    return n


async def _delete_archive(user_id: uuid.UUID, asset_id: uuid.UUID) -> None:
    from virelo.services import storage

    async with db_session(user_id) as s:
        a = await s.get(Asset, asset_id)
        if a is None:
            return
        key = a.storage_key
        await s.delete(a)
    with contextlib.suppress(Exception):
        await storage.delete(key)
