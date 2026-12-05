# SPDX-License-Identifier: AGPL-3.0-or-later
"""Data management: personal and workspace exports, workspace import, retention, asset lineage, account
deletion (self-service with a 7-day grace period) and immediate purge by an administrator."""

from __future__ import annotations

import hmac
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, update

from virelo.api.deps import (
    COOKIE,
    Principal,
    client_ip,
    current_principal,
    load_principal,
    rate_limit,
    superadmin,
)
from virelo.api.routers.auth import totp_ok
from virelo.api.routers.passkeys import check_reauth
from virelo.api.routers.sso import fresh_sso
from virelo.api.routers.workspaces import MANAGERS, my_role
from virelo.collab.maintenance import GRACE_DAYS, retention_days
from virelo.config import get_settings
from virelo.db import db_session, xact_lock
from virelo.db.models import (
    ApiKey,
    Asset,
    Job,
    KnowledgeDocument,
    Session,
    User,
    UserStatus,
    Workspace,
)
from virelo.db.models_collab import AccountDeletion, DataExport
from virelo.security.passwords import verify_password
from virelo.security.tokens import new_token, token_hash
from virelo.services import storage
from virelo.services.assets import asset_out
from virelo.services.audit import audit
from virelo.services.email import enqueue

router = APIRouter(tags=["data"])
admin_router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(superadmin)])

LINK_TTL = timedelta(minutes=15)
ACTIVE_EXPORT = ("queued", "running")
EXPORTS_PER_DAY = 5


def export_out(e: DataExport) -> dict[str, Any]:
    return {
        "id": str(e.id),
        "kind": e.kind,
        "workspace_id": str(e.workspace_id) if e.workspace_id else None,
        "status": e.status,
        "job_id": str(e.job_id) if e.job_id else None,
        "size_bytes": e.size_bytes,
        "sha256": e.sha256,
        "error": e.error,
        "stats": e.stats,
        "created_at": e.created_at.isoformat() if e.created_at else None,
        "finished_at": e.finished_at.isoformat() if e.finished_at else None,
        "expires_at": e.expires_at.isoformat() if e.expires_at else None,
        # Downloads need a short-lived link from POST /api/exports/{id}/link, used while signed in as the owner.
        "downloadable": e.status == "ready" and bool(e.storage_key),
    }


async def _export_admission(s, user_id: uuid.UUID, kind: str) -> None:
    active = await s.scalar(
        select(func.count())
        .select_from(DataExport)
        .where(DataExport.user_id == user_id, DataExport.kind == kind, DataExport.status.in_(ACTIVE_EXPORT))
    )
    if active:
        raise HTTPException(409, "An export is already being prepared. Wait for it to finish.")
    recent = await s.scalar(
        select(func.count())
        .select_from(DataExport)
        .where(DataExport.user_id == user_id, DataExport.created_at > datetime.now(UTC) - timedelta(days=1))
    )
    if recent >= EXPORTS_PER_DAY:
        raise HTTPException(429, f"You can ask for at most {EXPORTS_PER_DAY} exports a day.")


# ---------------------------------------------------------------------------- personal export


@router.post("/account/export", status_code=202)
async def start_personal_export(request: Request, p: Principal = Depends(current_principal)) -> dict:
    from virelo.temporal_client import get_client
    from virelo.workflows.collab import PersonalExportWorkflow

    async with db_session(p.user.id) as s:
        await _export_admission(s, p.user.id, "personal")
        e = DataExport(user_id=p.user.id, kind="personal", status="queued", storage_key="", size_bytes=0,
                       sha256="", error="", stats={}, link_hash="")  # fmt: skip
        s.add(e)
        await s.flush()
        await s.refresh(e)
        await audit(s, "data.export_requested", actor=p.user.id, target_type="export", target_id=e.id,
                    ip=client_ip(request), kind="personal")  # fmt: skip
    try:
        await (await get_client()).start_workflow(
            PersonalExportWorkflow.run,
            str(e.id),
            id=f"export-{e.id}",
            task_queue=get_settings().temporal_task_queue,
        )
    except Exception as err:
        async with db_session(p.user.id) as s:
            row = await s.get(DataExport, e.id)
            row.status, row.error = "failed", "Could not start the export."
        raise HTTPException(503, "The job system is unavailable right now; try again shortly.") from err
    return export_out(e)


@router.get("/account/exports")
async def list_personal_exports(p: Principal = Depends(current_principal)) -> list[dict]:
    async with db_session(p.user.id) as s:
        rows = (
            await s.scalars(
                select(DataExport)
                .where(DataExport.user_id == p.user.id, DataExport.kind == "personal")
                .order_by(DataExport.created_at.desc())
                .limit(20)
            )
        ).all()
        return [export_out(e) for e in rows]


async def _my_export(s, export_id: uuid.UUID, p: Principal) -> DataExport:
    e = await s.get(DataExport, export_id)
    if e is None or e.user_id != p.user.id:
        raise HTTPException(404, "Not found")
    return e


@router.get("/exports/{export_id}")
async def get_export(export_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        return export_out(await _my_export(s, export_id, p))


@router.delete("/exports/{export_id}", status_code=204)
async def delete_export(export_id: uuid.UUID, p: Principal = Depends(current_principal)) -> None:
    async with db_session(p.user.id) as s:
        e = await _my_export(s, export_id, p)
        if e.status in ACTIVE_EXPORT:
            raise HTTPException(409, "The export is still being prepared.")
        key = e.storage_key
        await s.delete(e)
    if key:
        await storage.delete(key)


@router.post("/exports/{export_id}/link")
async def export_link(export_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    """A download link valid for 15 minutes. It only works for the export's owner, signed in (cookie or API
    key): a leaked link alone downloads nothing. Only its hash is stored; asking again replaces it."""
    token = new_token()
    async with db_session(p.user.id) as s:
        e = await _my_export(s, export_id, p)
        await _still_allowed(s, e, p)
        if e.status != "ready" or not e.storage_key:
            raise HTTPException(409, "The export is not ready.")
        e.link_hash = token_hash(token)
        e.link_expires_at = datetime.now(UTC) + LINK_TTL
        expires = e.link_expires_at
    return {"url": f"/api/exports/{export_id}/download?token={token}", "expires_at": expires.isoformat()}


async def _still_allowed(s, e: DataExport, p: Principal) -> None:
    """A workspace archive is only for people who still manage that workspace."""
    if e.kind == "workspace" and e.workspace_id is not None:
        try:
            role = await my_role(s, e.workspace_id, p.user.id)
        except HTTPException:
            raise HTTPException(404, "Not found") from None
        if role not in MANAGERS:
            raise HTTPException(404, "Not found")


@router.get("/exports/{export_id}/download")
async def download_export(
    export_id: uuid.UUID, request: Request, token: str = Query(default="", max_length=200)
) -> Response:
    """Stream an export archive: the owner, signed in, with an unexpired link token."""
    now = datetime.now(UTC)
    p = await load_principal(request)
    if p is None or not p.mfa_ok:
        raise HTTPException(401, "Sign in required")
    await rate_limit(f"export-download:{p.user.id}", 30, 600)
    async with db_session(p.user.id) as s:
        e = await _my_export(s, export_id, p)
        await _still_allowed(s, e, p)
        valid = (
            bool(token)
            and bool(e.link_hash)
            and hmac.compare_digest(e.link_hash, token_hash(token))
            and e.link_expires_at is not None
            and e.link_expires_at > now
        )
        if not valid:
            raise HTTPException(403, "This download link has expired. Start the download again.")
    if e.status != "ready" or not e.storage_key or (e.expires_at and e.expires_at < now):
        raise HTTPException(410, "This export has expired. Ask for a new one.")
    stamp = (e.finished_at or now).strftime("%Y%m%d-%H%M")
    name = f"virelo-{e.kind}-export-{stamp}.zip"
    return StreamingResponse(
        storage.stream(e.storage_key),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "Content-Length": str(e.size_bytes),
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
            "Referrer-Policy": "no-referrer",
        },
    )


# ---------------------------------------------------------------------------- workspace export / import


async def _manager(s, ws_id: uuid.UUID, p: Principal) -> None:
    if await my_role(s, ws_id, p.user.id) not in MANAGERS:
        raise HTTPException(403, "Only workspace owners and admins can export or import the workspace.")


@router.post("/workspaces/{ws_id}/export", status_code=202)
async def start_workspace_export(
    ws_id: uuid.UUID, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    from virelo.jobs.service import create_job

    async with db_session(p.user.id) as s:
        await _manager(s, ws_id, p)
        await _export_admission(s, p.user.id, "workspace")
        e = DataExport(user_id=p.user.id, kind="workspace", workspace_id=ws_id, status="queued", storage_key="",
                       size_bytes=0, sha256="", error="", stats={}, link_hash="")  # fmt: skip
        s.add(e)
        await s.flush()
        await s.refresh(e)
        await audit(s, "data.export_requested", actor=p.user.id, target_type="export", target_id=e.id,
                    workspace_id=ws_id, ip=client_ip(request), kind="workspace")  # fmt: skip
    try:
        job = await create_job(p.user, ws_id, "workspace.export", {"export_id": str(e.id)})
    except HTTPException:
        async with db_session(p.user.id) as s:
            row = await s.get(DataExport, e.id)
            row.status, row.error = "failed", "Could not start the export."
        raise
    async with db_session(p.user.id) as s:
        row = await s.get(DataExport, e.id)
        row.job_id = job.id
        return export_out(row)


@router.get("/workspaces/{ws_id}/exports")
async def list_workspace_exports(ws_id: uuid.UUID, p: Principal = Depends(current_principal)) -> list[dict]:
    async with db_session(p.user.id) as s:
        await my_role(s, ws_id, p.user.id)
        rows = (
            await s.scalars(
                select(DataExport)
                .where(DataExport.user_id == p.user.id, DataExport.workspace_id == ws_id)
                .order_by(DataExport.created_at.desc())
                .limit(20)
            )
        ).all()
        return [export_out(e) for e in rows]


class ImportIn(BaseModel):
    asset_id: uuid.UUID
    delete_archive: bool = True


@router.post("/workspaces/{ws_id}/import", status_code=202)
async def start_import(
    ws_id: uuid.UUID, body: ImportIn, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    from virelo.jobs.service import create_job, job_out

    async with db_session(p.user.id) as s:
        await _manager(s, ws_id, p)
        a = await s.get(Asset, body.asset_id)
        if a is None or a.workspace_id != ws_id:
            raise HTTPException(404, "Upload the archive to this workspace first.")
        if a.mime != "application/zip":
            raise HTTPException(422, "That file is not a ZIP archive.")
        await audit(s, "data.import_requested", actor=p.user.id, target_type="asset", target_id=a.id,
                    workspace_id=ws_id, ip=client_ip(request))  # fmt: skip
    job = await create_job(p.user, ws_id, "workspace.import", body.model_dump(mode="json"))
    return job_out(job)


# ---------------------------------------------------------------------------- retention


class RetentionIn(BaseModel):
    conversation_days: int | None = Field(default=None, ge=1, le=36500)


@router.get("/workspaces/{ws_id}/retention")
async def get_retention(ws_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        role = await my_role(s, ws_id, p.user.id)
        ws = await s.get(Workspace, ws_id)
        return {"conversation_days": retention_days(ws.settings), "can_edit": role in MANAGERS}


@router.put("/workspaces/{ws_id}/retention")
async def put_retention(
    ws_id: uuid.UUID, body: RetentionIn, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    async with db_session(p.user.id) as s:
        if await my_role(s, ws_id, p.user.id) not in MANAGERS:
            raise HTTPException(403, "Only workspace owners and admins can change retention.")
        ws = await s.get(Workspace, ws_id)
        settings = dict(ws.settings or {})
        before = retention_days(settings)
        if body.conversation_days is None:
            settings.pop("retention", None)
        else:
            settings["retention"] = {"conversation_days": body.conversation_days}
        ws.settings = settings
        await audit(s, "workspace.retention", actor=p.user.id, target_type="workspace", target_id=ws_id,
                    workspace_id=ws_id, ip=client_ip(request), before=before,
                    after=body.conversation_days)  # fmt: skip
    return {"conversation_days": body.conversation_days, "can_edit": True}


# ---------------------------------------------------------------------------- provenance and lineage

MAX_DEPTH = 10
MAX_NODES = 500


@router.get("/assets/{asset_id}/lineage")
async def lineage(asset_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    """Where a file came from (its chain of parents) and what was made from it (a tree of descendants).

    Read with row-level security: lineage never crosses into a workspace you are not a member of."""
    async with db_session(p.user.id) as s:
        a = await s.get(Asset, asset_id)
        if a is None:
            raise HTTPException(404, "Not found")
        ancestors: list[dict] = []
        seen = {a.id}
        cur = a
        while cur.parent_id and len(ancestors) < 50:
            parent = await s.get(Asset, cur.parent_id)
            if parent is None or parent.id in seen:
                break
            seen.add(parent.id)
            ancestors.append(asset_out(parent))
            cur = parent
        nodes: dict[uuid.UUID, dict] = {}
        level = [a.id]
        truncated = False
        for _ in range(MAX_DEPTH):
            if not level:
                break
            children = (
                await s.scalars(
                    select(Asset)
                    .where(Asset.parent_id.in_(level))
                    .order_by(Asset.created_at)
                    .limit(MAX_NODES + 1)
                )
            ).all()
            level = []
            for c in children:
                if c.id in seen:
                    continue
                if len(nodes) >= MAX_NODES:
                    truncated = True
                    break
                seen.add(c.id)
                nodes[c.id] = {**asset_out(c), "children": []}
                level.append(c.id)
        else:
            truncated = truncated or bool(level)
        roots: list[dict] = []
        for c in nodes.values():
            parent = uuid.UUID(c["parent_id"]) if c["parent_id"] else None
            (nodes[parent]["children"] if parent in nodes else roots).append(c)
        job = await s.get(Job, a.job_id) if a.job_id else None
        creator = await s.get(User, a.created_by) if a.created_by else None
        used_in = (
            await s.scalars(select(KnowledgeDocument).where(KnowledgeDocument.asset_id == a.id).limit(50))
        ).all()
    return {
        "asset": {
            **asset_out(a),
            "created_by_user": {"id": str(creator.id), "name": creator.name, "email": creator.email}
            if creator
            else None,
        },
        "ancestors": ancestors,
        "descendants": roots,
        "truncated": truncated,
        "job": {
            "id": str(job.id),
            "kind": job.kind,
            "status": job.status.value,
            "created_at": job.created_at.isoformat() if job.created_at else None,
            "finished_at": job.finished_at.isoformat() if job.finished_at else None,
        }
        if job
        else None,
        "knowledge_documents": [
            {"id": str(d.id), "title": d.title, "collection_id": str(d.collection_id), "status": d.status}
            for d in used_in
        ],
    }


# ---------------------------------------------------------------------------- account deletion


def deletion_out(d: AccountDeletion | None) -> dict:
    if d is None:
        return {"status": "none"}
    return {
        "status": d.status,
        "requested_at": d.requested_at.isoformat() if d.requested_at else None,
        "purge_after": d.purge_after.isoformat() if d.purge_after else None,
        "finished_at": d.finished_at.isoformat() if d.finished_at else None,
    }


class DeleteAccountIn(BaseModel):
    """Confirm who you are in one of three ways: `password` (plus `code` when the authenticator app is on),
    `passkey` (the answer to POST /auth/passkeys/reauth/options), or neither, within five minutes of
    signing in to this session with single sign-on (plus `code` when the authenticator app is on)."""

    password: str | None = Field(default=None, max_length=1000)
    passkey: dict[str, Any] | None = None
    code: str | None = Field(default=None, max_length=12)
    confirm: str = Field(description="Your email address, typed again", max_length=320)


_TOTP_NEEDED = "Enter a valid code from your authenticator app."


async def _reauth_problem(s, user: User, body: DeleteAccountIn, p: Principal) -> tuple[str | None, str]:
    """Re-authentication for account deletion. Returns (problem or None, method used).

    - password: the password, plus a TOTP code when the authenticator app is on (each code works once);
    - passkey: an assertion with user verification, which is itself two factors;
    - sso: a sign-in with single sign-on in the last five minutes recorded on this very session, plus a
      TOTP code when the authenticator app is on (the provider counts as one factor, as at sign-in)."""
    if body.passkey is not None:
        if await check_reauth(s, p, body.passkey):
            return None, "passkey"
        return "The passkey could not be verified. Ask for a new passkey prompt and try again.", "passkey"
    if body.password:
        if not verify_password(user.password_hash, body.password):
            return "Your password is incorrect.", "password"
        if user.totp_enabled and not (body.code and await totp_ok(user, body.code)):
            return _TOTP_NEEDED, "password"
        return None, "password"
    if p.session is not None and await fresh_sso(p.session.id):
        if user.totp_enabled and not (body.code and await totp_ok(user, body.code)):
            return _TOTP_NEEDED, "sso"
        return None, "sso"
    return (
        "Confirm it's you: enter your password, use a passkey, or sign in again with your connected account.",
        "none",
    )


@router.get("/account/deletion")
async def get_deletion(p: Principal = Depends(current_principal)) -> dict:
    """The deletion status, and which ways of confirming who you are this session can use."""
    async with db_session(p.user.id) as s:
        out = deletion_out(await s.get(AccountDeletion, p.user.id))
    out["reauth"] = {
        "password": bool(p.user.password_hash),
        "passkey": p.has_passkey,
        "totp": p.user.totp_enabled,
        "sso_fresh": bool(p.session and await fresh_sso(p.session.id)),
    }
    return out


@router.post("/account/deletion", status_code=202)
async def request_deletion(
    body: DeleteAccountIn, request: Request, response: Response, p: Principal = Depends(current_principal)
) -> dict:
    """Schedule deletion of your account after a 7-day grace period. Re-authentication is required; every
    session and API key is revoked at once. Signing in again before the date cancels the deletion."""
    if p.via_api_key or p.session is None:
        raise HTTPException(403, "Delete your account from the web app, not with an API key.")
    ip = client_ip(request)
    await rate_limit(f"delete-account:{p.user.id}", 5, 3600)
    if body.confirm.strip().lower() != p.user.email.lower():
        raise HTTPException(400, "Type your email address exactly to confirm.")
    outbox: str
    async with db_session(p.user.id) as s:
        user = await s.get(User, p.user.id)
        problem, method = await _reauth_problem(s, user, body, p)
    if problem:
        async with db_session(p.user.id) as s:  # recorded even though the request fails
            await audit(s, "account.deletion_reauth_failed", actor=p.user.id, target_type="user",
                        target_id=p.user.id, ip=ip, method=method)  # fmt: skip
        raise HTTPException(400, problem)
    async with db_session(p.user.id) as s:
        # Two requests at once (a double click) must not both insert the deletion row (a 500).
        await xact_lock(s, f"account-deletion:{p.user.id}")
        user = await s.get(User, p.user.id)
        if user is None:
            raise HTTPException(409, "This account was already deleted.")
        if user.is_superadmin:
            others = await s.scalar(
                select(func.count())
                .select_from(User)
                .where(User.is_superadmin, User.status == UserStatus.active, User.id != user.id)
            )
            if not others:
                raise HTTPException(
                    409, "You are the only administrator. Make someone else an administrator first."
                )
        purge_after = datetime.now(UTC) + timedelta(days=GRACE_DAYS)
        d = await s.get(AccountDeletion, user.id)
        if d is None:
            d = AccountDeletion(
                user_id=user.id, status="pending", purge_after=purge_after, requested_by=user.id
            )
            s.add(d)
        elif d.status == "pending":
            raise HTTPException(409, "Your account is already scheduled for deletion.")
        else:
            d.status, d.purge_after, d.requested_at, d.finished_at = (
                "pending",
                purge_after,
                datetime.now(UTC),
                None,
            )
        await s.execute(delete(Session).where(Session.user_id == user.id))
        await s.execute(
            update(ApiKey)
            .where(ApiKey.user_id == user.id, ApiKey.revoked_at.is_(None))
            .values(revoked_at=func.now())
        )
        await audit(s, "account.deletion_requested", actor=user.id, target_type="user", target_id=user.id, ip=ip,
                    purge_after=purge_after.isoformat(), reauth=method)  # fmt: skip
        url = get_settings().public_url.rstrip("/")
        outbox = str(
            await enqueue(
                s,
                user.email,
                "Your Virelo account will be deleted",
                f"You asked to delete your account on {url}.\n\n"
                f"It will be deleted on {purge_after:%Y-%m-%d %H:%M} UTC, with your personal workspaces and files. "
                f"You have been signed out everywhere and your API keys were revoked.\n\n"
                f"Changed your mind? Sign in before then and the deletion is cancelled: {url}/login\n\n"
                "If this wasn't you, sign in now and change your password.\n",
            )
        )
        out = deletion_out(d)
    from virelo.collab.notifications import _start_emails

    await _start_emails([outbox])
    response.delete_cookie(COOKIE, path="/")
    return out


# ---------------------------------------------------------------------------- administrators


@admin_router.get("/account-deletions")
async def admin_list_deletions(status: str | None = None) -> list[dict]:
    async with db_session(is_admin=True) as s:
        q = select(AccountDeletion, User.email, User.name).outerjoin(User, User.id == AccountDeletion.user_id)
        if status:
            q = q.where(AccountDeletion.status == status)
        rows = (await s.execute(q.order_by(AccountDeletion.requested_at.desc()).limit(200))).all()
    return [
        {"user_id": str(d.user_id), "email": email, "name": name, "stats": d.stats, **deletion_out(d)}
        for d, email, name in rows
    ]


class PurgeIn(BaseModel):
    confirm_email: str = Field(max_length=320)


@admin_router.post("/account-deletions/{user_id}/purge", status_code=202)
async def admin_purge(
    user_id: uuid.UUID, body: PurgeIn, request: Request, p: Principal = Depends(superadmin)
) -> dict:
    """Delete an account now, without the grace period. The email must be typed to confirm."""
    from virelo.collab.activities import PurgeInput
    from virelo.temporal_client import get_client
    from virelo.workflows.collab import AccountPurgeWorkflow

    if user_id == p.user.id:
        raise HTTPException(400, "You can't purge your own account here; use Settings → Delete account.")
    async with db_session(is_admin=True) as s:
        u = await s.get(User, user_id)
        if u is None:
            raise HTTPException(404, "User not found")
        if body.confirm_email.strip().lower() != u.email.lower():
            raise HTTPException(400, "Type the user's email address exactly to confirm.")
        await audit(s, "admin.user_purge", actor=p.user.id, target_type="user", target_id=user_id,
                    ip=client_ip(request), email=u.email)  # fmt: skip
    from temporalio.exceptions import WorkflowAlreadyStartedError

    try:
        await (await get_client()).start_workflow(
            AccountPurgeWorkflow.run,
            PurgeInput(str(user_id), str(p.user.id), "purged by an administrator"),
            id=f"account-purge-{user_id}",
            task_queue=get_settings().temporal_task_queue,
        )
    except WorkflowAlreadyStartedError:
        pass  # a second click (or another administrator) while the purge is running: it is already purging
    except Exception as e:
        raise HTTPException(503, f"Could not start the purge: {type(e).__name__}") from e
    return {"status": "purging", "user_id": str(user_id)}
