# SPDX-License-Identifier: AGPL-3.0-or-later
"""Notifications: in-app list, per-user preferences and batched email through the outbox.

Only this module creates notifications, in an administrator database context (row-level security refuses
inserts from user sessions). Each type has a default for in-app and email delivery that every user can
change. Emails are not sent one by one: pending notifications are gathered into one digest per user by a
Temporal schedule (every 15 minutes), except for a few time-sensitive types (`email_now`).

Notifying is best effort: it never raises into the action that caused it.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, update

from virelo.config import get_settings
from virelo.db import db_session
from virelo.db.models import User, UserStatus
from virelo.db.models_collab import Notification, NotificationPrefs

log = logging.getLogger("virelo.notifications")


@dataclass(frozen=True)
class NotificationType:
    key: str
    label: str
    description: str
    in_app: bool
    email: bool


TYPES: dict[str, NotificationType] = {
    t.key: t
    for t in (
        NotificationType("mention", "Mentions", "Someone mentions you in a comment.", True, True),
        NotificationType(
            "comment_reply", "Replies", "Someone replies in a comment thread you took part in.", True, True
        ),
        NotificationType(
            "workspace_invite", "Workspace invitations", "Someone adds you to a workspace.", True, True
        ),
        NotificationType(
            "job_finished",
            "Finished jobs",
            "A background job you started (indexing, exports, media) finishes. Off unless you turn it on.",
            False,
            False,
        ),
        NotificationType(
            "export_ready", "Data exports", "An export you asked for is ready to download.", True, True
        ),
        NotificationType(
            "account_approved",
            "Account approval",
            "An administrator approves your account. The approval email is always sent.",
            True,
            False,
        ),
    )
}


def default_prefs() -> dict[str, dict[str, bool]]:
    return {k: {"in_app": t.in_app, "email": t.email} for k, t in TYPES.items()}


def merge_prefs(stored: dict[str, Any] | None) -> dict[str, dict[str, bool]]:
    out = default_prefs()
    for k, v in (stored or {}).items():
        if k in out and isinstance(v, dict):
            for ch in ("in_app", "email"):
                if isinstance(v.get(ch), bool):
                    out[k][ch] = v[ch]
    return out


async def get_prefs(s, user_id: uuid.UUID) -> dict[str, dict[str, bool]]:
    row = await s.get(NotificationPrefs, user_id)
    return merge_prefs(row.prefs if row else None)


@dataclass
class Notice:
    """One notification to create. `link` is a path inside the web app."""

    user_id: uuid.UUID
    type: str
    title: str
    body: str = ""
    link: str = ""
    workspace_id: uuid.UUID | None = None
    actor_id: uuid.UUID | None = None
    data: dict[str, Any] | None = None
    email_now: bool = False


async def notify_many(notices: list[Notice]) -> list[uuid.UUID]:
    """Create notifications according to each recipient's preferences. Never raises."""
    if not notices:
        return []
    created: list[uuid.UUID] = []
    send_now: list[str] = []
    try:
        async with db_session(is_admin=True) as s:
            for n in notices:
                if n.type not in TYPES:
                    log.warning("skipping notification of unknown type %s", n.type)
                    continue
                if n.actor_id is not None and n.actor_id == n.user_id:
                    continue  # never notify people about their own actions
                user = await s.get(User, n.user_id)
                if user is None or user.status != UserStatus.active:
                    continue
                prefs = (await get_prefs(s, n.user_id))[n.type]
                if not prefs["in_app"] and not prefs["email"]:
                    continue
                data = dict(n.data or {})
                if not prefs["in_app"]:
                    data["hidden"] = True  # kept only so the email digest can include it
                row = Notification(
                    user_id=n.user_id,
                    workspace_id=n.workspace_id,
                    type=n.type,
                    title=n.title[:300],
                    body=n.body[:4000],
                    link=n.link[:500],
                    actor_id=n.actor_id,
                    data=data,
                    email_state="pending" if prefs["email"] else "none",
                    read_at=None if prefs["in_app"] else datetime.now(UTC),
                )
                s.add(row)
                await s.flush()
                created.append(row.id)
                if prefs["email"] and n.email_now:
                    from virelo.services.email import enqueue

                    subject, body = single_email(row, get_settings().public_url)
                    send_now.append(str(await enqueue(s, user.email, subject, body)))
                    row.email_state = "sent"
    except Exception:
        log.warning("could not create notifications", exc_info=True)
        return created
    await _start_emails(send_now)
    return created


async def notify(user_id: uuid.UUID, type: str, title: str, **kw: Any) -> None:
    await notify_many([Notice(user_id=user_id, type=type, title=title, **kw)])


async def _start_emails(outbox_ids: list[str]) -> None:
    if not outbox_ids:
        return
    from virelo.temporal_client import start_email

    for oid in outbox_ids:
        try:
            await start_email(oid)
        except Exception:  # the outbox row remains; administrators can resend it
            log.warning("could not queue email %s", oid, exc_info=True)


def _abs(link: str, public_url: str) -> str:
    if not link:
        return public_url.rstrip("/") + "/notifications"
    return public_url.rstrip("/") + link if link.startswith("/") else link


def single_email(n: Notification, public_url: str) -> tuple[str, str]:
    body = n.title + "\n"
    if n.body:
        body += "\n" + n.body + "\n"
    body += f"\nOpen: {_abs(n.link, public_url)}\n"
    body += f"\nChange which emails you get: {public_url.rstrip('/')}/settings#notifications\n"
    return f"Virelo: {n.title}"[:300], body


def digest_email(items: list[Notification], public_url: str, limit: int = 25) -> tuple[str, str]:
    """One email for several notifications, newest first."""
    items = sorted(items, key=lambda n: n.created_at or datetime.now(UTC), reverse=True)
    if len(items) == 1:
        return single_email(items[0], public_url)
    lines = [f"You have {len(items)} new notifications on Virelo.", ""]
    for n in items[:limit]:
        lines.append(f"• {n.title}")
        if n.body:
            lines.append(f"  {n.body}")
        lines.append(f"  {_abs(n.link, public_url)}")
        lines.append("")
    if len(items) > limit:
        lines.append(f"…and {len(items) - limit} more: {public_url.rstrip('/')}/notifications")
        lines.append("")
    lines.append(f"Change which emails you get: {public_url.rstrip('/')}/settings#notifications")
    return f"Virelo: {len(items)} new notifications", "\n".join(lines) + "\n"


async def send_digests(max_users: int = 500) -> dict[str, int]:
    """Gather pending email notifications into one message per user and put them in the outbox."""
    from virelo.services.email import enqueue

    outbox: list[str] = []
    users = 0
    count = 0
    async with db_session(is_admin=True) as s:
        rows = (
            await s.scalars(
                select(Notification)
                .where(Notification.email_state == "pending")
                .order_by(Notification.user_id, Notification.created_at)
                .limit(10000)
                .with_for_update(skip_locked=True)
            )
        ).all()
        by_user: dict[uuid.UUID, list[Notification]] = {}
        for n in rows:
            by_user.setdefault(n.user_id, []).append(n)
        for uid, items in list(by_user.items())[:max_users]:
            user = await s.get(User, uid)
            if user is not None and user.status == UserStatus.active:
                subject, body = digest_email(items, get_settings().public_url)
                outbox.append(str(await enqueue(s, user.email, subject, body)))
                users += 1
                count += len(items)
            await s.execute(
                update(Notification)
                .where(Notification.id.in_([n.id for n in items]))
                .values(email_state="sent")
            )
    await _start_emails(outbox)
    return {"users": users, "notifications": count}


async def unread_count(s, user_id: uuid.UUID) -> int:
    return int(
        await s.scalar(
            select(func.count())
            .select_from(Notification)
            .where(Notification.user_id == user_id, Notification.read_at.is_(None))
        )
        or 0
    )


def notification_out(n: Notification, actor: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "id": str(n.id),
        "type": n.type,
        "title": n.title,
        "body": n.body,
        "link": n.link,
        "workspace_id": str(n.workspace_id) if n.workspace_id else None,
        "actor": actor,
        "data": {k: v for k, v in (n.data or {}).items() if k != "hidden"},
        "read": n.read_at is not None,
        "read_at": n.read_at.isoformat() if n.read_at else None,
        "created_at": n.created_at.isoformat() if n.created_at else None,
    }


# ---------------------------------------------------------------------------- hooks used by other modules

JOB_LABELS = {
    "knowledge.ingest": "Indexing",
    "workspace.export": "Workspace export",
    "workspace.import": "Workspace import",
    "models.install": "Model install",
    "models.benchmark": "Model benchmark",
    "eval.run": "Evaluation",
}


def job_link(kind: str, workspace_id: uuid.UUID) -> str:
    if kind.startswith("knowledge."):
        return f"/w/{workspace_id}/knowledge"
    if kind.startswith("workspace."):
        return f"/w/{workspace_id}/settings#data"
    if kind.startswith("eval."):
        return f"/w/{workspace_id}/evals"
    return f"/w/{workspace_id}/files"


async def job_finished(job_id: uuid.UUID) -> None:
    """Called when a job ends. Opt-in: only users who turned on `job_finished` get anything."""
    try:
        from virelo.db.models import Job

        async with db_session(is_admin=True) as s:
            job = await s.get(Job, job_id)
            if job is None or job.created_by is None:
                return
            uid, kind, status, ws = job.created_by, job.kind, job.status.value, job.workspace_id
            error = job.error
            # Most people never opt in; skip the rest for them.
            wanted = (await get_prefs(s, uid))["job_finished"]
            if not wanted["in_app"] and not wanted["email"]:
                return
        label = JOB_LABELS.get(kind, kind)
        verb = {"succeeded": "finished", "failed": "failed", "cancelled": "was cancelled"}.get(status, status)
        await notify(
            uid,
            "job_finished",
            f"{label} {verb}",
            body=error[:300] if status == "failed" else "",
            link=job_link(kind, ws),
            workspace_id=ws,
            data={"job_id": str(job_id), "kind": kind, "status": status},
        )
    except Exception:
        log.warning("job notification failed for %s", job_id, exc_info=True)


async def workspace_invite(
    user_id: uuid.UUID, workspace_id: uuid.UUID, workspace_name: str, actor_id: uuid.UUID, role: str
) -> None:
    try:
        async with db_session(is_admin=True) as s:
            actor = await s.get(User, actor_id)
            who = (actor.name or actor.email) if actor else "Someone"
    except Exception:
        log.warning("could not look up the inviter %s", actor_id, exc_info=True)
        who = "Someone"
    await notify(
        user_id,
        "workspace_invite",
        f"{who} added you to {workspace_name}",
        body=f"Your role: {role}.",
        link=f"/w/{workspace_id}/files",
        workspace_id=workspace_id,
        actor_id=actor_id,
        data={"role": role},
    )


async def account_approved(user_id: uuid.UUID, actor_id: uuid.UUID) -> None:
    await notify(
        user_id,
        "account_approved",
        "Your account was approved",
        body="Welcome to Virelo. You can now use every feature of this installation.",
        link="/",
        actor_id=actor_id,
    )
