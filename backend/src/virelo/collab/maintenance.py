# SPDX-License-Identifier: AGPL-3.0-or-later
"""Data lifecycle: account deletion and purge, workspace retention, export expiry.

All of it runs from Temporal (scheduled workflows or a workflow started by an administrator), never inside
an API request, in an administrator database context, and every destructive step is audited.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select, text

from virelo.db import db_session, xact_lock
from virelo.db.models import (
    Asset,
    Conversation,
    Run,
    RunStatus,
    Upload,
    User,
    UserStatus,
    Workspace,
    WorkspaceMember,
    WorkspaceRole,
)
from virelo.db.models_coding import CodeSession
from virelo.db.models_collab import AccountDeletion, DataExport
from virelo.services.audit import audit

log = logging.getLogger("virelo.maintenance")

GRACE_DAYS = 7
EXPORT_TTL_DAYS = 7
RETENTION_BATCH = 2000


# ---------------------------------------------------------------------------- account deletion


async def cancel_deletion_on_login(s, user_id: uuid.UUID, ip: str = "") -> bool:
    """Signing in during the grace period cancels a pending deletion. Runs in the login transaction."""
    row = await s.get(AccountDeletion, user_id, with_for_update=True)
    if row is None or row.status != "pending":
        return False
    row.status = "cancelled"
    row.finished_at = datetime.now(UTC)
    await audit(s, "account.deletion_cancelled", actor=user_id, target_type="user", target_id=user_id, ip=ip)
    return True


def _role_rank(role: WorkspaceRole) -> int:
    return {WorkspaceRole.admin: 0, WorkspaceRole.member: 1, WorkspaceRole.viewer: 2}.get(role, 3)


async def purge_account(user_id: uuid.UUID, actor_id: uuid.UUID | None, reason: str) -> dict[str, Any]:
    """Delete a user and their personal data.

    - Workspaces where they are the only member are deleted with everything in them.
    - In shared workspaces their membership is removed; if they were the only owner, the longest-standing
      admin (else member, else viewer) becomes owner. Content they created there stays with the workspace.
    - Sessions, API keys, email tokens, notifications, preferences and exports go with the user row.
    - Object-storage files of deleted workspaces and of their exports are removed afterwards.
    """
    from virelo.services import storage, workspace_cleanup
    from virelo.services.email import enqueue

    keys: list[str] = []
    leftovers: list[Any] = []
    aborts: list[tuple[str, str]] = []
    stats: dict[str, Any] = {"workspaces_deleted": 0, "ownership_transferred": 0, "files": 0}
    outbox: str | None = None
    async with db_session(is_admin=True) as s:
        # One purge of an account at a time (the hourly sweep and an administrator's purge at once).
        await xact_lock(s, f"account-purge:{user_id}")
        # Locking the user row also makes the user's own requests that add rows pointing at them (a new
        # workspace membership, say) wait for this transaction, and then fail cleanly (409, see api/app.py).
        user = await s.get(User, user_id, with_for_update=True)
        req = await s.get(AccountDeletion, user_id, with_for_update=True)
        if user is None:
            if req is not None and req.status != "purged":
                req.status, req.finished_at = "purged", datetime.now(UTC)
            return {"already_gone": True}
        if user.is_superadmin and user.status == UserStatus.active:
            others = await s.scalar(
                select(func.count())
                .select_from(User)
                .where(User.is_superadmin, User.status == UserStatus.active, User.id != user_id)
            )
            if not others:
                raise PurgeRefused(
                    "This is the only active administrator; make someone else an administrator first."
                )
        memberships = (
            await s.scalars(select(WorkspaceMember).where(WorkspaceMember.user_id == user_id))
        ).all()
        # Lock their workspaces before deciding which go and listing their files: a member, file, upload or
        # job being added to one of them right now either committed first (and is seen below, so it is
        # counted and its object removed too) or waits for this transaction and then fails cleanly (409) if
        # its workspace is gone, instead of being left behind.
        if memberships:
            await s.execute(
                select(Workspace.id)
                .where(Workspace.id.in_([m.workspace_id for m in memberships]))
                .order_by(Workspace.id)
                .with_for_update()
            )
        doomed: list[uuid.UUID] = []
        for m in memberships:
            others = (
                await s.scalars(
                    select(WorkspaceMember)
                    .where(WorkspaceMember.workspace_id == m.workspace_id, WorkspaceMember.user_id != user_id)
                    .order_by(WorkspaceMember.created_at)
                )
            ).all()
            if not others:
                doomed.append(m.workspace_id)
                continue
            if m.role == WorkspaceRole.owner and not any(o.role == WorkspaceRole.owner for o in others):
                heir = min(others, key=lambda o: (_role_rank(o.role), o.created_at))
                heir.role = WorkspaceRole.owner
                stats["ownership_transferred"] += 1
                await audit(
                    s,
                    "workspace.owner_transferred",
                    actor=actor_id,
                    target_type="user",
                    target_id=heir.user_id,
                    workspace_id=m.workspace_id,
                    reason="previous owner's account was deleted",
                )
        if doomed:
            keys += list(
                (await s.scalars(select(Asset.storage_key).where(Asset.workspace_id.in_(doomed)))).all()
            )
            aborts += [
                (u.storage_key, u.s3_upload_id)
                for u in (await s.scalars(select(Upload).where(Upload.workspace_id.in_(doomed)))).all()
            ]
        owned_exports = DataExport.user_id == user_id
        if doomed:
            owned_exports = owned_exports | DataExport.workspace_id.in_(doomed)
        keys += [k for k in (await s.scalars(select(DataExport.storage_key).where(owned_exports))).all() if k]
        email = user.email
        # Outside the database too: code project sandboxes, Hub packages waiting for import, running jobs.
        leftovers = [await workspace_cleanup.collect(w) for w in doomed]
        if doomed:
            await s.execute(delete(Workspace).where(Workspace.id.in_(doomed)))
        await s.delete(user)
        stats["workspaces_deleted"] = len(doomed)
        stats["files"] = len(keys)
        if req is None:
            req = AccountDeletion(user_id=user_id, purge_after=datetime.now(UTC), requested_by=actor_id)
            s.add(req)
        req.status, req.finished_at, req.stats = "purged", datetime.now(UTC), stats
        await audit(
            s, "account.purged", actor=actor_id, target_type="user", target_id=user_id, reason=reason, **stats
        )
        outbox = str(
            await enqueue(
                s,
                email,
                "Your Virelo account was deleted",
                "Your account and your personal workspaces on this Virelo installation have been deleted.\n\n"
                "Conversations and files you added to workspaces shared with other people stay with those "
                "workspaces.\n",
            )
        )
    failed = 0
    for key in keys:
        try:
            await storage.delete(key)
        except Exception:
            failed += 1
            log.warning("could not delete object %s", key, exc_info=True)
    for key, upload_id in aborts:
        try:
            await storage.multipart_abort(key, upload_id)
        except Exception:
            log.info("multipart upload %s already gone", upload_id)
    stats["file_delete_failures"] = failed
    for left in leftovers:
        await workspace_cleanup.release(left)
    if outbox:
        from virelo.collab.notifications import _start_emails

        await _start_emails([outbox])
    return stats


class PurgeRefused(Exception):
    pass


async def due_deletions(now: datetime | None = None) -> list[uuid.UUID]:
    now = now or datetime.now(UTC)
    async with db_session(is_admin=True) as s:
        return list(
            (
                await s.scalars(
                    select(AccountDeletion.user_id)
                    .where(AccountDeletion.status == "pending", AccountDeletion.purge_after <= now)
                    .order_by(AccountDeletion.purge_after)
                    .limit(100)
                )
            ).all()
        )


# ---------------------------------------------------------------------------- retention


def retention_days(settings: dict[str, Any] | None) -> int | None:
    v = ((settings or {}).get("retention") or {}).get("conversation_days")
    return int(v) if isinstance(v, int) and not isinstance(v, bool) and v > 0 else None


async def apply_retention(now: datetime | None = None) -> dict[str, int]:
    """Delete conversations untouched for longer than each workspace's retention period."""
    now = now or datetime.now(UTC)
    total = 0
    touched = 0
    async with db_session(is_admin=True) as s:
        rows = (
            await s.execute(
                select(Workspace.id, Workspace.settings).where(
                    text("(settings -> 'retention' ->> 'conversation_days') IS NOT NULL")
                )
            )
        ).all()
    for ws_id, settings in rows:
        days = retention_days(settings)
        if not days:
            continue
        cutoff = now - timedelta(days=days)
        async with db_session(is_admin=True) as s:
            busy = select(Run.conversation_id).where(
                Run.workspace_id == ws_id, Run.status.in_([RunStatus.queued, RunStatus.running])
            )
            ids = (
                await s.scalars(
                    select(Conversation.id)
                    .where(
                        Conversation.workspace_id == ws_id,
                        Conversation.updated_at < cutoff,
                        Conversation.id.not_in(busy.where(Run.conversation_id.is_not(None))),
                        # A coding session's conversation goes with the session (its worktree and branch too);
                        # idle sessions are archived instead (services/coding_sessions.archive_idle).
                        Conversation.id.not_in(select(CodeSession.conversation_id)),
                    )
                    .limit(RETENTION_BATCH)
                )
            ).all()
            if not ids:
                continue
            await s.execute(delete(Conversation).where(Conversation.id.in_(ids)))
            await audit(
                s,
                "retention.conversations_deleted",
                actor=None,
                target_type="workspace",
                target_id=ws_id,
                workspace_id=ws_id,
                count=len(ids),
                older_than_days=days,
            )
            total += len(ids)
            touched += 1
    return {
        "workspaces": touched,
        "conversations_deleted": total,
        "gateway_requests_deleted": await prune_gateway_log(now),
    }


async def prune_gateway_log(now: datetime | None = None) -> int:
    """Delete model gateway request records older than VIRELO_GATEWAY_LOG_DAYS (at least 2: the daily token
    allowance counts the last 24 hours from this log). The records hold no prompts or outputs."""
    from virelo.config import get_settings
    from virelo.db.models_gateway import GatewayRequest

    days = max(2, get_settings().gateway_log_days)
    cutoff = (now or datetime.now(UTC)) - timedelta(days=days)
    async with db_session(is_admin=True) as s:
        res = await s.execute(delete(GatewayRequest).where(GatewayRequest.created_at < cutoff))
    return int(res.rowcount or 0)


# ---------------------------------------------------------------------------- exports


async def expire_exports(now: datetime | None = None) -> dict[str, int]:
    """Delete export archives past their expiry (and failed ones after a day)."""
    from virelo.services import storage

    now = now or datetime.now(UTC)
    async with db_session(is_admin=True) as s:
        rows = (
            await s.scalars(
                select(DataExport)
                .where(DataExport.status.in_(["ready", "failed"]))
                .where(
                    (DataExport.expires_at <= now)
                    | ((DataExport.status == "failed") & (DataExport.created_at <= now - timedelta(days=1)))
                )
                .limit(1000)
            )
        ).all()
        keys = [r.storage_key for r in rows if r.storage_key]
        for r in rows:
            r.status, r.storage_key, r.link_hash = "expired", "", ""
    n = 0
    for k in keys:
        try:
            await storage.delete(k)
            n += 1
        except Exception:
            log.warning("could not delete export %s", k, exc_info=True)
    return {"expired": len(rows), "objects_deleted": n}


# ---------------------------------------------------------------------------- history retention

HISTORY_SETTING = "retention"  # system_settings key: {"history_days": int}
DEFAULT_HISTORY_DAYS = 90
MAX_HISTORY_DAYS = 3650
HISTORY_BATCH = 1000
MAX_BATCHES = 200  # per table and night: at most 200k rows, the rest the next night


def history_days_of(value: dict[str, Any] | None) -> int:
    """The history period from the stored setting: 0 keeps everything, unset means the 90-day default."""
    v = (value or {}).get("history_days")
    if isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= MAX_HISTORY_DAYS:
        return v
    return DEFAULT_HISTORY_DAYS


async def history_days() -> int:
    from virelo.services.settings_store import get_setting

    async with db_session(is_admin=True) as s:
        value, _ = await get_setting(s, HISTORY_SETTING)
    return history_days_of(value)


async def _delete_batches(table, where, heartbeat=None) -> int:
    """Delete matching rows in batches of HISTORY_BATCH, each in its own short transaction."""
    total = 0
    for _ in range(MAX_BATCHES):
        async with db_session(is_admin=True) as s:
            ids = select(table.id).where(*where).limit(HISTORY_BATCH)
            n = (await s.execute(delete(table).where(table.id.in_(ids.scalar_subquery())))).rowcount or 0
        total += n
        if heartbeat:
            heartbeat(f"{table.__tablename__}: {total}")
        if n < HISTORY_BATCH:
            break
    return total


async def prune_history(now: datetime | None = None, heartbeat=None) -> dict[str, int]:
    """Delete automation runs (their steps and approvals go with them), approval records and agent invocation
    logs older than the installation's history period (system_settings "retention", default 90 days, 0 keeps
    everything). Never touches the audit log."""
    from virelo.db.models_agents import AgentInvocation, AgentToolApproval
    from virelo.db.models_automation import AutomationApproval, AutomationRun

    days = await history_days()
    if days <= 0:
        return {"days": 0}
    cutoff = (now or datetime.now(UTC)) - timedelta(days=days)
    finished = ("succeeded", "failed", "cancelled", "skipped")
    out = {
        "days": days,
        "automation_runs": await _delete_batches(
            AutomationRun, (AutomationRun.created_at < cutoff, AutomationRun.status.in_(finished)), heartbeat
        ),
        "automation_approvals": await _delete_batches(
            AutomationApproval,
            (AutomationApproval.created_at < cutoff, AutomationApproval.status != "pending"),
            heartbeat,
        ),
        "agent_tool_approvals": await _delete_batches(
            AgentToolApproval,
            (AgentToolApproval.created_at < cutoff, AgentToolApproval.status != "pending"),
            heartbeat,
        ),
        "agent_invocations": await _delete_batches(
            AgentInvocation, (AgentInvocation.created_at < cutoff,), heartbeat
        ),
    }
    return out


# ---------------------------------------------------------------------------- abandoned uploads

UPLOAD_TTL_HOURS = 24


async def clean_abandoned_uploads(now: datetime | None = None) -> dict[str, int]:
    """Chunked uploads left unfinished for more than a day: abort the multipart upload (its stored parts) and
    delete the row, which also releases the storage it reserved."""
    from virelo.services import storage

    cutoff = (now or datetime.now(UTC)) - timedelta(hours=UPLOAD_TTL_HOURS)
    async with db_session(is_admin=True) as s:
        rows = (
            await s.execute(
                select(Upload.id, Upload.storage_key, Upload.s3_upload_id)
                .where(Upload.created_at < cutoff)
                .limit(1000)
            )
        ).all()
    removed = failed = 0
    for upload_id, key, s3_id in rows:
        # Remove the row first, under a lock: a part or a "complete" still arriving now waits, then finds no
        # upload (404) instead of writing into an aborted one.
        async with db_session(is_admin=True) as s:
            u = await s.get(Upload, upload_id, with_for_update=True)
            if u is None:
                continue
            await s.delete(u)
        try:
            await storage.multipart_abort(key, s3_id)
        except Exception:
            failed += 1  # already completed or aborted by the store itself
        removed += 1
    return {"uploads_removed": removed, "abort_failures": failed}


# ---------------------------------------------------------------------------- file digests


async def fill_asset_digest(asset_id: uuid.UUID, heartbeat=None) -> str:
    """Compute the SHA-256 of an uploaded file in the background (chunked uploads finish without reading the
    whole file again) and record it. Checks the size again on the way."""
    import hashlib

    from virelo.services import storage

    async with db_session(is_admin=True) as s:
        a = await s.get(Asset, asset_id)
        if a is None or a.sha256:
            return a.sha256 if a else ""
        key, size = a.storage_key, a.size_bytes
    h, n = hashlib.sha256(), 0
    async for chunk in storage.stream(key):
        h.update(chunk)
        n += len(chunk)
        if heartbeat and n % (256 * 1024**2) < len(chunk):
            heartbeat(n)
    digest = h.hexdigest()
    async with db_session(is_admin=True) as s:
        a = await s.get(Asset, asset_id, with_for_update=True)
        if a is not None and not a.sha256:
            a.sha256 = digest
            if n != size:
                log.warning("asset %s: stored %d bytes, recorded %d", asset_id, n, size)
                a.meta = {**(a.meta or {}), "integrity": f"stored size {n} differs from recorded {size}"}
    return digest


async def fill_missing_digests(heartbeat=None, limit: int = 50) -> dict[str, int]:
    """Catch up on uploads whose background digest did not run (Temporal unavailable at the time)."""
    cutoff = datetime.now(UTC) - timedelta(hours=1)
    async with db_session(is_admin=True) as s:
        ids = (
            await s.scalars(
                select(Asset.id).where(Asset.sha256 == "", Asset.created_at < cutoff).limit(limit)
            )
        ).all()
    done = 0
    for aid in ids:
        try:
            await fill_asset_digest(aid, heartbeat)
            done += 1
        except Exception:
            log.warning("could not compute the digest of asset %s", aid, exc_info=True)
    return {"digests": done}


# ---------------------------------------------------------------------------- knowledge orphans


async def purge_knowledge_orphans() -> dict[str, int]:
    """Documents whose file was deleted before files took their documents with them (they kept an empty
    asset_id and no URL, and their chunks stayed searchable). One-off clean-up, harmless to repeat."""
    from virelo.db.models import KnowledgeDocument

    n = await _delete_batches(
        KnowledgeDocument, (KnowledgeDocument.asset_id.is_(None), KnowledgeDocument.source_url == "")
    )
    return {"documents_removed": n}
