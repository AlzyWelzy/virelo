# SPDX-License-Identifier: AGPL-3.0-or-later
"""Workspaces and their members. Row-level security hides workspaces the user isn't a member of."""

from __future__ import annotations

import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, EmailStr
from sqlalchemy import func, select, text

from virelo.api.deps import Principal, current_principal
from virelo.api.routers.auth import Name
from virelo.collab import notifications
from virelo.db import db_session
from virelo.db.models import User, UserStatus, Workspace, WorkspaceMember, WorkspaceRole
from virelo.services import workspace_cleanup
from virelo.services.audit import audit
from virelo.services.quotas import effective_quotas

log = logging.getLogger("virelo.workspaces")
router = APIRouter(prefix="/workspaces", tags=["workspaces"])

MANAGERS = (WorkspaceRole.owner, WorkspaceRole.admin)
WRITERS = (WorkspaceRole.owner, WorkspaceRole.admin, WorkspaceRole.member)


async def lock_workspace_members(s, ws_id: uuid.UUID) -> None:
    """Serialize membership changes of one workspace until the transaction ends, so two owners demoting or
    removing each other at the same moment can't both pass the "at least one owner" check. An advisory lock
    needs no table privilege, so members leaving a workspace can take it too."""
    await s.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": f"workspace-members:{ws_id}"}
    )


async def my_role(s, ws_id: uuid.UUID, user_id: uuid.UUID) -> WorkspaceRole:
    role = await s.scalar(
        select(WorkspaceMember.role).where(
            WorkspaceMember.workspace_id == ws_id, WorkspaceMember.user_id == user_id
        )
    )
    if role is None:
        raise HTTPException(404, "Workspace not found")
    return role


def ws_out(ws: Workspace, role: WorkspaceRole | None = None, members: int | None = None) -> dict:
    return {
        "id": str(ws.id),
        "name": ws.name,
        "role": role.value if role else None,
        "created_at": ws.created_at.isoformat() if ws.created_at else None,
        "member_count": members,
    }


class WorkspaceIn(BaseModel):
    name: Name


@router.get("")
async def list_workspaces(p: Principal = Depends(current_principal)) -> list[dict]:
    async with db_session(p.user.id) as s:
        rows = (
            await s.execute(
                select(Workspace, WorkspaceMember.role)
                .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
                .where(WorkspaceMember.user_id == p.user.id)
                .order_by(Workspace.created_at)
            )
        ).all()
    return [ws_out(w, r) for w, r in rows]


@router.post("", status_code=201)
async def create_workspace(body: WorkspaceIn, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        count = await s.scalar(
            select(func.count())
            .select_from(WorkspaceMember)
            .where(WorkspaceMember.user_id == p.user.id, WorkspaceMember.role == WorkspaceRole.owner)
        )
        limit = int((await effective_quotas(s, p.user)).get("max_workspaces", 20))
        if count >= limit:
            raise HTTPException(403, f"You can own at most {limit} workspaces on this installation.")
        ws = Workspace(name=body.name, created_by=p.user.id)
        s.add(ws)
        await s.flush()
        s.add(WorkspaceMember(workspace_id=ws.id, user_id=p.user.id, role=WorkspaceRole.owner))
        await audit(
            s,
            "workspace.create",
            actor=p.user.id,
            target_type="workspace",
            target_id=ws.id,
            workspace_id=ws.id,
        )
    return ws_out(ws, WorkspaceRole.owner, 1)


@router.get("/{ws_id}")
async def get_workspace(ws_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        role = await my_role(s, ws_id, p.user.id)
        ws = await s.get(Workspace, ws_id)
        n = await s.scalar(
            select(func.count()).select_from(WorkspaceMember).where(WorkspaceMember.workspace_id == ws_id)
        )
    return ws_out(ws, role, n)


@router.patch("/{ws_id}")
async def rename_workspace(
    ws_id: uuid.UUID, body: WorkspaceIn, p: Principal = Depends(current_principal)
) -> dict:
    async with db_session(p.user.id) as s:
        role = await my_role(s, ws_id, p.user.id)
        if role not in MANAGERS:
            raise HTTPException(403, "Only workspace owners and admins can rename it.")
        ws = await s.get(Workspace, ws_id)
        ws.name = body.name
        await audit(
            s,
            "workspace.rename",
            actor=p.user.id,
            target_type="workspace",
            target_id=ws_id,
            workspace_id=ws_id,
        )
    return ws_out(ws, role)


@router.delete("/{ws_id}", status_code=204)
async def delete_workspace(ws_id: uuid.UUID, p: Principal = Depends(current_principal)) -> None:
    from virelo.db.models import Asset, Upload
    from virelo.db.models_collab import DataExport

    async with db_session(p.user.id) as s:
        if await my_role(s, ws_id, p.user.id) != WorkspaceRole.owner:
            raise HTTPException(403, "Only the owner can delete a workspace.")
    # The rows go with the workspace (foreign keys cascade); the objects they point to in object storage
    # don't, so collect them first (every member's exports of it too, hence the administrator context).
    async with db_session(is_admin=True) as s:
        keys = list((await s.scalars(select(Asset.storage_key).where(Asset.workspace_id == ws_id))).all())
        keys += [
            k
            for k in (
                await s.scalars(select(DataExport.storage_key).where(DataExport.workspace_id == ws_id))
            ).all()
            if k
        ]
        aborts = (
            await s.execute(
                select(Upload.storage_key, Upload.s3_upload_id).where(Upload.workspace_id == ws_id)
            )
        ).all()
    # Outside the database too: code project sandboxes, Hub packages waiting for import, running jobs.
    left = await workspace_cleanup.collect(ws_id)
    async with db_session(p.user.id) as s:
        if await my_role(s, ws_id, p.user.id) != WorkspaceRole.owner:
            raise HTTPException(403, "Only the owner can delete a workspace.")
        await s.delete(await s.get(Workspace, ws_id))
        await audit(
            s,
            "workspace.delete",
            actor=p.user.id,
            target_type="workspace",
            target_id=ws_id,
            files=len(keys),
        )
    await _delete_objects(keys, [(k, u) for k, u in aborts])
    await workspace_cleanup.release(left)


async def _delete_objects(keys: list[str], aborts: list[tuple[str, str]]) -> None:
    """Best effort, after the database commit (as account purges do): a failure leaves an object behind
    but never a row pointing at a missing object."""
    from virelo.services import storage

    for key in keys:
        try:
            await storage.delete(key)
        except Exception:
            log.warning("could not delete object %s of a deleted workspace", key, exc_info=True)
    for key, upload_id in aborts:
        try:
            await storage.multipart_abort(key, upload_id)
        except Exception:
            log.info("multipart upload %s already gone", upload_id)


# ---------------------------------------------------------------------------- members


@router.get("/{ws_id}/members")
async def list_members(ws_id: uuid.UUID, p: Principal = Depends(current_principal)) -> list[dict]:
    async with db_session(p.user.id) as s:
        await my_role(s, ws_id, p.user.id)
        rows = (
            await s.scalars(
                select(WorkspaceMember)
                .where(WorkspaceMember.workspace_id == ws_id)
                .order_by(WorkspaceMember.created_at)
            )
        ).all()
    return [
        {"user_id": str(m.user_id), "email": m.user.email, "name": m.user.name, "role": m.role.value}
        for m in rows
    ]


class MemberIn(BaseModel):
    email: EmailStr
    role: WorkspaceRole = WorkspaceRole.member


@router.post("/{ws_id}/members", status_code=201)
async def add_member(ws_id: uuid.UUID, body: MemberIn, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        role = await my_role(s, ws_id, p.user.id)
        if role not in MANAGERS:
            raise HTTPException(403, "Only workspace owners and admins can add members.")
        if body.role == WorkspaceRole.owner and role != WorkspaceRole.owner:
            raise HTTPException(403, "Only an owner can add another owner.")
        user = await s.scalar(
            select(User).where(func.lower(User.email) == body.email.lower(), User.status == UserStatus.active)
        )
        if not user:
            raise HTTPException(
                404, "No active account with that email on this Virelo. Ask them to sign up first."
            )
        if await s.get(WorkspaceMember, (ws_id, user.id)):
            raise HTTPException(409, "Already a member.")
        s.add(WorkspaceMember(workspace_id=ws_id, user_id=user.id, role=body.role))
        await audit(
            s,
            "workspace.member_add",
            actor=p.user.id,
            target_type="user",
            target_id=user.id,
            workspace_id=ws_id,
            role=body.role.value,
        )
        ws_name = (await s.get(Workspace, ws_id)).name
    await notifications.workspace_invite(user.id, ws_id, ws_name, p.user.id, body.role.value)
    return {"user_id": str(user.id), "email": user.email, "name": user.name, "role": body.role.value}


class RoleIn(BaseModel):
    role: WorkspaceRole


@router.patch("/{ws_id}/members/{user_id}")
async def change_role(
    ws_id: uuid.UUID, user_id: uuid.UUID, body: RoleIn, p: Principal = Depends(current_principal)
) -> dict:
    async with db_session(p.user.id) as s:
        await lock_workspace_members(s, ws_id)
        role = await my_role(s, ws_id, p.user.id)
        if role not in MANAGERS or (WorkspaceRole.owner in (body.role,) and role != WorkspaceRole.owner):
            raise HTTPException(403, "Not allowed.")
        m = await s.get(WorkspaceMember, (ws_id, user_id))
        if not m:
            raise HTTPException(404, "Not a member.")
        if m.role == WorkspaceRole.owner and role != WorkspaceRole.owner:
            raise HTTPException(403, "Only an owner can change another owner's role.")
        if m.role == WorkspaceRole.owner and body.role != WorkspaceRole.owner:
            owners = await s.scalar(
                select(func.count())
                .select_from(WorkspaceMember)
                .where(WorkspaceMember.workspace_id == ws_id, WorkspaceMember.role == WorkspaceRole.owner)
            )
            if owners <= 1:
                raise HTTPException(400, "A workspace needs at least one owner.")
        m.role = body.role
        await audit(
            s,
            "workspace.member_role",
            actor=p.user.id,
            target_type="user",
            target_id=user_id,
            workspace_id=ws_id,
            role=body.role.value,
        )
    return {"user_id": str(user_id), "role": body.role.value}


@router.delete("/{ws_id}/members/{user_id}", status_code=204)
async def remove_member(
    ws_id: uuid.UUID, user_id: uuid.UUID, p: Principal = Depends(current_principal)
) -> None:
    async with db_session(p.user.id) as s:
        await lock_workspace_members(s, ws_id)
        role = await my_role(s, ws_id, p.user.id)
        if user_id != p.user.id and role not in MANAGERS:
            raise HTTPException(403, "Not allowed.")
        m = await s.get(WorkspaceMember, (ws_id, user_id))
        if not m:
            raise HTTPException(404, "Not a member.")
        if m.role == WorkspaceRole.owner and user_id != p.user.id and role != WorkspaceRole.owner:
            raise HTTPException(403, "Only an owner can remove another owner.")
        if m.role == WorkspaceRole.owner:
            owners = await s.scalar(
                select(func.count())
                .select_from(WorkspaceMember)
                .where(WorkspaceMember.workspace_id == ws_id, WorkspaceMember.role == WorkspaceRole.owner)
            )
            if owners <= 1:
                raise HTTPException(400, "A workspace needs at least one owner.")
        await s.delete(m)
        await audit(
            s,
            "workspace.member_remove",
            actor=p.user.id,
            target_type="user",
            target_id=user_id,
            workspace_id=ws_id,
        )
