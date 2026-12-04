# SPDX-License-Identifier: AGPL-3.0-or-later
"""Comments with one-level threads on conversations (optionally a message), assets and knowledge documents.

Members read; owners, admins and members write; viewers are read-only. People edit and delete their own
comments; workspace owners and admins can remove anyone's (audited). Mentions notify workspace members only.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select

from virelo.api.deps import Principal, current_principal
from virelo.api.routers.workspaces import MANAGERS, WRITERS, my_role
from virelo.collab import mentions as mention_lib
from virelo.collab.notifications import Notice, notify_many
from virelo.db import db_session
from virelo.db.models import Asset, Conversation, KnowledgeDocument, Message, User, WorkspaceMember
from virelo.db.models_collab import Comment
from virelo.services.audit import audit

router = APIRouter(tags=["comments"])

TargetType = Literal["conversation", "asset", "knowledge_document"]
MAX_BODY = 10_000


class CommentIn(BaseModel):
    target_type: TargetType
    target_id: uuid.UUID
    message_id: uuid.UUID | None = None
    parent_id: uuid.UUID | None = None
    body: str = Field(min_length=1, max_length=MAX_BODY)


class CommentPatch(BaseModel):
    body: str = Field(min_length=1, max_length=MAX_BODY)


def _person(u: User | None) -> dict[str, Any] | None:
    if u is None:
        return None
    return {"id": str(u.id), "name": u.name, "email": u.email}


def comment_out(c: Comment, author: User | None) -> dict[str, Any]:
    deleted = c.deleted_at is not None
    return {
        "id": str(c.id),
        "workspace_id": str(c.workspace_id),
        "target_type": c.target_type,
        "target_id": str(c.target_id),
        "message_id": str(c.message_id) if c.message_id else None,
        "parent_id": str(c.parent_id) if c.parent_id else None,
        "author": None if deleted else _person(author),
        "body": "" if deleted else c.body,
        "mentions": [] if deleted else c.mentions,
        "created_at": c.created_at.isoformat() if c.created_at else None,
        "edited_at": c.edited_at.isoformat() if c.edited_at else None,
        "deleted": deleted,
    }


_TARGET_COL = {
    "conversation": Comment.conversation_id,
    "asset": Comment.asset_id,
    "knowledge_document": Comment.document_id,
}
_TARGET_MODEL = {"conversation": Conversation, "asset": Asset, "knowledge_document": KnowledgeDocument}


async def _target(s, target_type: str, target_id: uuid.UUID) -> tuple[Any, uuid.UUID]:
    """The target row and its workspace. RLS hides other workspaces' rows, so they look missing (404)."""
    obj = await s.get(_TARGET_MODEL[target_type], target_id)
    if obj is None:
        raise HTTPException(404, "Not found")
    return obj, obj.workspace_id


def _target_link(target_type: str, target: Any, comment_id: uuid.UUID) -> str:
    if target_type == "conversation":
        return f"/c/{target.id}?comment={comment_id}"
    if target_type == "asset":
        return f"/w/{target.workspace_id}/files?asset={target.id}&comment={comment_id}"
    return f"/w/{target.workspace_id}/knowledge?c={target.collection_id}&doc={target.id}&comment={comment_id}"


def _target_name(target_type: str, target: Any) -> str:
    if target_type == "conversation":
        return f"“{target.title}”"
    if target_type == "asset":
        return f"“{target.name}”"
    return f"“{target.title}”"


async def _members(s, ws_id: uuid.UUID, ids: list[uuid.UUID]) -> set[uuid.UUID]:
    if not ids:
        return set()
    return set(
        (
            await s.scalars(
                select(WorkspaceMember.user_id).where(
                    WorkspaceMember.workspace_id == ws_id, WorkspaceMember.user_id.in_(ids)
                )
            )
        ).all()
    )


async def _clean_body(s, ws_id: uuid.UUID, body: str) -> tuple[str, list[uuid.UUID]]:
    wanted = mention_lib.extract_mentions(body)
    ok = await _members(s, ws_id, wanted)
    body = mention_lib.keep_mentions(body.strip(), ok)
    return body, [u for u in wanted if u in ok]


async def _authors(s, comments: list[Comment]) -> dict[uuid.UUID, User]:
    ids = {c.author_id for c in comments if c.author_id}
    if not ids:
        return {}
    return {u.id: u for u in (await s.scalars(select(User).where(User.id.in_(ids)))).all()}


@router.get("/comments")
async def list_comments(
    target_type: TargetType,
    target_id: uuid.UUID,
    message_id: uuid.UUID | None = None,
    p: Principal = Depends(current_principal),
) -> dict:
    """Threads on a target, oldest first, each with its replies."""
    async with db_session(p.user.id) as s:
        _, ws_id = await _target(s, target_type, target_id)
        role = await my_role(s, ws_id, p.user.id)
        q = select(Comment).where(_TARGET_COL[target_type] == target_id)
        if message_id:
            roots = select(Comment.id).where(Comment.message_id == message_id, Comment.parent_id.is_(None))
            q = q.where(or_(Comment.message_id == message_id, Comment.parent_id.in_(roots)))
        rows = (await s.scalars(q.order_by(Comment.created_at).limit(2000))).all()
        people = await _authors(s, list(rows))
    replies: dict[uuid.UUID, list[dict]] = {}
    for c in rows:
        if c.parent_id:
            replies.setdefault(c.parent_id, []).append(comment_out(c, people.get(c.author_id)))
    threads = []
    for c in rows:
        if c.parent_id is None:
            r = replies.get(c.id, [])
            if c.deleted_at is not None and not r:
                continue  # a removed comment with no replies leaves nothing to show
            threads.append({**comment_out(c, people.get(c.author_id)), "replies": r})
    return {
        "threads": threads,
        "count": sum(1 for c in rows if c.deleted_at is None),
        "can_comment": role in WRITERS,
        "can_moderate": role in MANAGERS,
    }


@router.get("/comments/counts")
async def comment_counts(
    target_type: TargetType, target_id: uuid.UUID, p: Principal = Depends(current_principal)
) -> dict:
    """Number of comments on a target, and per message for a conversation."""
    async with db_session(p.user.id) as s:
        await _target(s, target_type, target_id)
        col = _TARGET_COL[target_type]
        total = await s.scalar(
            select(func.count()).select_from(Comment).where(col == target_id, Comment.deleted_at.is_(None))
        )
        per_message: dict[str, int] = {}
        if target_type == "conversation":
            root = Comment.__table__.alias("root")
            rows = (
                await s.execute(
                    select(func.coalesce(Comment.message_id, root.c.message_id), func.count())
                    .select_from(Comment)
                    .outerjoin(root, root.c.id == Comment.parent_id)
                    .where(Comment.conversation_id == target_id, Comment.deleted_at.is_(None))
                    .group_by(func.coalesce(Comment.message_id, root.c.message_id))
                )
            ).all()
            per_message = {str(m): n for m, n in rows if m is not None}
    return {"total": int(total or 0), "messages": per_message}


@router.post("/comments", status_code=201)
async def create_comment(body: CommentIn, p: Principal = Depends(current_principal)) -> dict:
    notices: list[Notice] = []
    async with db_session(p.user.id) as s:
        target, ws_id = await _target(s, body.target_type, body.target_id)
        if await my_role(s, ws_id, p.user.id) not in WRITERS:
            raise HTTPException(403, "Viewers can read comments but not write them.")
        if body.message_id is not None:
            if body.target_type != "conversation":
                raise HTTPException(422, "message_id is only for conversation comments.")
            m = await s.get(Message, body.message_id)
            if m is None or m.conversation_id != body.target_id:
                raise HTTPException(404, "Message not found in this conversation.")
        parent: Comment | None = None
        if body.parent_id is not None:
            parent = await s.get(Comment, body.parent_id)
            if parent is None or parent.target_id != body.target_id or parent.target_type != body.target_type:
                raise HTTPException(404, "Thread not found.")
            if parent.parent_id is not None:
                parent = await s.get(Comment, parent.parent_id)  # reply to a reply: same thread
        text, mentioned = await _clean_body(s, ws_id, body.body)
        if not text:
            raise HTTPException(422, "The comment is empty.")
        c = Comment(
            workspace_id=ws_id,
            conversation_id=body.target_id if body.target_type == "conversation" else None,
            asset_id=body.target_id if body.target_type == "asset" else None,
            document_id=body.target_id if body.target_type == "knowledge_document" else None,
            message_id=(parent.message_id if parent else body.message_id),
            parent_id=parent.id if parent else None,
            author_id=p.user.id,
            body=text,
            mentions=[str(u) for u in mentioned],
        )
        s.add(c)
        await s.flush()
        await s.refresh(c)
        who = p.user.name or p.user.email
        where = _target_name(body.target_type, target)
        link = _target_link(body.target_type, target, c.id)
        snippet = mention_lib.excerpt(text)
        for uid in mentioned:
            notices.append(
                Notice(uid, "mention", f"{who} mentioned you on {where}", snippet, link, ws_id, p.user.id)
            )
        if parent is not None:
            participants = {parent.author_id} | set(
                (
                    await s.scalars(
                        select(Comment.author_id).where(
                            Comment.parent_id == parent.id, Comment.deleted_at.is_(None)
                        )
                    )
                ).all()
            )
            for uid in participants - {None, p.user.id, *mentioned}:
                if uid in await _members(s, ws_id, [uid]):
                    notices.append(
                        Notice(
                            uid, "comment_reply", f"{who} replied on {where}", snippet, link, ws_id, p.user.id
                        )
                    )
        out = comment_out(c, p.user)
    await notify_many(notices)
    return out


async def _own_comment(s, comment_id: uuid.UUID, p: Principal) -> Comment:
    c = await s.get(Comment, comment_id)
    if c is None or c.deleted_at is not None:
        raise HTTPException(404, "Comment not found")
    return c


@router.patch("/comments/{comment_id}")
async def edit_comment(
    comment_id: uuid.UUID, body: CommentPatch, p: Principal = Depends(current_principal)
) -> dict:
    notices: list[Notice] = []
    async with db_session(p.user.id) as s:
        c = await _own_comment(s, comment_id, p)
        if c.author_id != p.user.id:
            raise HTTPException(403, "You can only edit your own comments.")
        if await my_role(s, c.workspace_id, p.user.id) not in WRITERS:
            raise HTTPException(403, "Viewers can't edit comments.")
        text, mentioned = await _clean_body(s, c.workspace_id, body.body)
        if not text:
            raise HTTPException(422, "The comment is empty.")
        before = {uuid.UUID(u) for u in (c.mentions or [])}
        c.body, c.mentions, c.edited_at = text, [str(u) for u in mentioned], datetime.now(UTC)
        target, _ = await _target(s, c.target_type, c.target_id)
        who = p.user.name or p.user.email
        for uid in mentioned:
            if uid not in before:
                notices.append(
                    Notice(
                        uid,
                        "mention",
                        f"{who} mentioned you on {_target_name(c.target_type, target)}",
                        mention_lib.excerpt(text),
                        _target_link(c.target_type, target, c.id),
                        c.workspace_id,
                        p.user.id,
                    )
                )
        await s.flush()
        out = comment_out(c, p.user)
    await notify_many(notices)
    return out


@router.delete("/comments/{comment_id}", status_code=204)
async def delete_comment(comment_id: uuid.UUID, p: Principal = Depends(current_principal)) -> None:
    async with db_session(p.user.id) as s:
        c = await _own_comment(s, comment_id, p)
        role = await my_role(s, c.workspace_id, p.user.id)
        mine = c.author_id == p.user.id and role in WRITERS
        if not mine and role not in MANAGERS:
            raise HTTPException(403, "You can only delete your own comments.")
        has_replies = c.parent_id is None and bool(
            await s.scalar(select(func.count()).select_from(Comment).where(Comment.parent_id == c.id))
        )
        if has_replies:
            # Keep the thread readable: the comment becomes "removed" but its replies stay.
            c.body, c.mentions, c.deleted_at = "", [], datetime.now(UTC)
        else:
            await s.delete(c)
        if not mine:
            await audit(
                s,
                "comment.moderated",
                actor=p.user.id,
                target_type="comment",
                target_id=comment_id,
                workspace_id=c.workspace_id,
                author=str(c.author_id) if c.author_id else "",
            )


@router.get("/workspaces/{ws_id}/mentionable")
async def mentionable(
    ws_id: uuid.UUID, q: str = Query(default="", max_length=100), p: Principal = Depends(current_principal)
) -> list[dict]:
    """Members who can be @mentioned in this workspace (for autocomplete)."""
    async with db_session(p.user.id) as s:
        await my_role(s, ws_id, p.user.id)
        stmt = (
            select(User)
            .join(WorkspaceMember, WorkspaceMember.user_id == User.id)
            .where(WorkspaceMember.workspace_id == ws_id)
        )
        if q.strip():
            like = f"%{q.strip().replace('%', '').replace('_', '')}%"
            stmt = stmt.where(or_(User.name.ilike(like), User.email.ilike(like)))
        users = (await s.scalars(stmt.order_by(User.name, User.email).limit(10))).all()
    return [{"id": str(u.id), "name": u.name, "email": u.email} for u in users]
