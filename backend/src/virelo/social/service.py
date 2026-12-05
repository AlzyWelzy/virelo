# SPDX-License-Identifier: AGPL-3.0-or-later
"""Social domain logic shared by the API and the worker.

Post lifecycle::

    draft ──submit──► scheduled ──(time comes)──► publishing ──► published
      ▲   └─(approval needed)─► pending_approval ──approve──► scheduled          └──► failed
      └──────────── reject / unschedule ◄───────────────┘

Approval is needed when the workspace requires it and the person scheduling is not an owner or admin, or when a
post was created through an API key (automations, agents, scripts) for an account whose policy does not allow
autonomous publishing. Approvals are always made by a person in the web app, never with an API key.

Account policy: `max_per_day` (rolling 24 hours), `min_gap_minutes` between two posts, `autonomous`, and for
some platforms `visibility` / `privacy`.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select

from virelo.config import get_settings
from virelo.db.models import Asset, WorkspaceMember, WorkspaceRole
from virelo.db.models_social import SocialAccount, SocialPost, SocialPostTarget, SocialSettings
from virelo.social import platforms
from virelo.social.platforms.base import MediaItem

log = logging.getLogger("virelo.social")

MANAGER_ROLES = (WorkspaceRole.owner, WorkspaceRole.admin)
DEFAULT_POLICY: dict[str, Any] = {"max_per_day": 25, "min_gap_minutes": 0, "autonomous": False}
PLATFORM_POLICY: dict[str, dict[str, Any]] = {"x": {"max_per_day": 15}}
POLICY_CHOICES: dict[str, dict[str, tuple[str, ...]]] = {
    "mastodon": {"visibility": ("public", "unlisted", "private")},
    "youtube": {"privacy": ("public", "unlisted", "private")},
    "tiktok": {
        "privacy": ("PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR", "SELF_ONLY")
    },
}
MAX_MEDIA = 10
EDITABLE = ("draft", "pending_approval", "scheduled")
# How late a post may start when its time passed during an outage before we still publish it automatically.
LATE_GRACE = timedelta(minutes=5)


def now() -> datetime:
    return datetime.now(UTC)


def iso(d: datetime | None) -> str | None:
    return d.isoformat() if d else None


# ---------------------------------------------------------------------------- policy


def default_policy(platform: str) -> dict[str, Any]:
    out = {**DEFAULT_POLICY, **PLATFORM_POLICY.get(platform, {})}
    for k, choices in POLICY_CHOICES.get(platform, {}).items():
        out[k] = choices[0]
    return out


def clean_policy(platform: str, raw: dict[str, Any], current: dict[str, Any] | None = None) -> dict[str, Any]:
    out = {**default_policy(platform), **(current or {})}
    if "max_per_day" in raw and raw["max_per_day"] is not None:
        n = int(raw["max_per_day"])
        if not 1 <= n <= 500:
            raise HTTPException(422, "Posts per day must be between 1 and 500.")
        out["max_per_day"] = n
    if "min_gap_minutes" in raw and raw["min_gap_minutes"] is not None:
        n = int(raw["min_gap_minutes"])
        if not 0 <= n <= 24 * 60:
            raise HTTPException(422, "The minimum gap must be between 0 and 1440 minutes.")
        out["min_gap_minutes"] = n
    if "autonomous" in raw and raw["autonomous"] is not None:
        out["autonomous"] = bool(raw["autonomous"])
    for k, choices in POLICY_CHOICES.get(platform, {}).items():
        if raw.get(k) is not None:
            if raw[k] not in choices:
                raise HTTPException(422, f"{k} must be one of: {', '.join(choices)}.")
            out[k] = raw[k]
    return out


def policy_of(a: SocialAccount) -> dict[str, Any]:
    return {**default_policy(a.platform), **(a.policy or {})}


async def rate_wait(
    s, account: SocialAccount, at: datetime | None = None, *, inflight: list[datetime] | None = None
) -> float:
    """Seconds until this account may publish again under its policy (0 = now).

    `inflight`: when the account's other posts that are being published right now started. They count as
    published at that moment, so posts publishing in parallel cannot together exceed the policy.
    """
    at = at or now()
    pol = policy_of(account)
    base = (
        select(SocialPostTarget.published_at)
        .join(SocialPost, SocialPost.id == SocialPostTarget.post_id)
        .where(
            SocialPostTarget.account_id == account.id,
            SocialPostTarget.status == "published",
            SocialPost.dry_run.is_(False),
            SocialPostTarget.published_at.is_not(None),
        )
    )
    busy = sorted(inflight or [], reverse=True)
    wait = 0.0
    gap = int(pol.get("min_gap_minutes") or 0)
    if gap:
        last = await s.scalar(base.order_by(SocialPostTarget.published_at.desc()).limit(1))
        times = [x for x in (last, *busy) if x is not None]
        if times:
            wait = max(wait, (max(times) + timedelta(minutes=gap) - at).total_seconds())
    limit = int(pol.get("max_per_day") or DEFAULT_POLICY["max_per_day"])
    day = list(
        (
            await s.scalars(
                base.where(SocialPostTarget.published_at > at - timedelta(days=1))
                .order_by(SocialPostTarget.published_at.desc())
                .limit(limit)
            )
        ).all()
    )
    day = sorted([*day, *(b for b in busy if b > at - timedelta(days=1))], reverse=True)[:limit]
    if len(day) >= limit:
        oldest = min(day)
        wait = max(wait, (oldest + timedelta(days=1) - at).total_seconds())
    return max(0.0, wait)


# ---------------------------------------------------------------------------- settings


async def settings_of(s, ws_id: uuid.UUID) -> SocialSettings:
    row = await s.get(SocialSettings, ws_id)
    return row or SocialSettings(
        workspace_id=ws_id, require_approval=False, paused=False, default_dry_run=False, brand_voice=""
    )


def settings_out(st: SocialSettings) -> dict[str, Any]:
    return {
        "require_approval": bool(st.require_approval),
        "paused": bool(st.paused),
        "paused_at": iso(st.paused_at),
        "paused_by": str(st.paused_by) if st.paused_by else None,
        "default_dry_run": bool(st.default_dry_run),
        "brand_voice": st.brand_voice or "",
    }


# ---------------------------------------------------------------------------- shapes


def account_out(a: SocialAccount) -> dict[str, Any]:
    p = platforms.PLATFORMS[a.platform]
    return {
        "id": str(a.id),
        "workspace_id": str(a.workspace_id),
        "platform": a.platform,
        "platform_label": p.label,
        "instance_url": a.instance_url or None,
        "handle": a.handle,
        "display_name": a.display_name,
        "avatar_url": a.avatar_url or None,
        "profile_url": a.profile_url or None,
        "status": a.status,
        "last_error": a.last_error or None,
        "policy": policy_of(a),
        "char_limit": p.char_limit(a.meta),
        "created_at": iso(a.created_at),
        "updated_at": iso(a.updated_at),
    }


def target_out(t: SocialPostTarget) -> dict[str, Any]:
    return {
        "id": str(t.id),
        "account_id": str(t.account_id),
        "text": t.text,
        "status": t.status,
        "attempts": t.attempts,
        "external_id": t.external_id or None,
        "url": t.url or None,
        "error": t.error or None,
        "result": t.result or {},
        "published_at": iso(t.published_at),
        "metrics": t.metrics or {},
        "metrics_at": iso(t.metrics_at),
    }


def post_out(p: SocialPost, targets: list[SocialPostTarget]) -> dict[str, Any]:
    return {
        "id": str(p.id),
        "workspace_id": str(p.workspace_id),
        "body": p.body,
        "hashtags": list(p.hashtags or []),
        "link_url": p.link_url or None,
        "media": list(p.media or []),
        "status": p.status,
        "version": p.version,
        "scheduled_at": iso(p.scheduled_at),
        "dry_run": p.dry_run,
        "via_api": p.via_api,
        "submitted_by": str(p.submitted_by) if p.submitted_by else None,
        "submitted_at": iso(p.submitted_at),
        "reviewed_by": str(p.reviewed_by) if p.reviewed_by else None,
        "reviewed_at": iso(p.reviewed_at),
        "review_comment": p.review_comment or None,
        "error": p.error or None,
        "published_at": iso(p.published_at),
        "created_by": str(p.created_by) if p.created_by else None,
        "created_at": iso(p.created_at),
        "updated_at": iso(p.updated_at),
        "targets": [target_out(t) for t in targets],
    }


# ---------------------------------------------------------------------------- composing


async def media_assets(s, ws_id: uuid.UUID, media: list[dict[str, Any]]) -> list[Asset]:
    """The assets of a post's media list, in order. 422 if one is missing from this workspace."""
    if len(media) > MAX_MEDIA:
        raise HTTPException(422, f"Attach at most {MAX_MEDIA} files.")
    ids = [uuid.UUID(str(m["asset_id"])) for m in media]
    if len(set(ids)) != len(ids):
        raise HTTPException(422, "The same file is attached twice.")
    rows = {a.id: a for a in (await s.scalars(select(Asset).where(Asset.id.in_(ids)))).all()} if ids else {}
    out = []
    for i in ids:
        a = rows.get(i)
        if a is None or a.workspace_id != ws_id:
            raise HTTPException(422, "An attached file does not exist in this workspace.")
        if a.kind not in ("image", "video"):
            raise HTTPException(422, f"{a.name} is not an image or a video.")
        out.append(a)
    return out


def media_items(assets: list[Asset], media: list[dict[str, Any]]) -> list[MediaItem]:
    """Descriptions without bytes, for checks and previews."""
    alts = {str(m["asset_id"]): str(m.get("alt") or "") for m in media}
    out = []
    for a in assets:
        meta = a.meta or {}
        out.append(
            MediaItem(
                asset_id=str(a.id),
                name=a.name,
                mime=a.mime,
                kind=a.kind,
                size=a.size_bytes,
                alt=alts.get(str(a.id), ""),
                width=meta.get("width"),
                height=meta.get("height"),
            )
        )
    return out


def target_text(post: SocialPost, t: SocialPostTarget, account: SocialAccount) -> str:
    p = platforms.PLATFORMS[account.platform]
    return p.render(t.text or post.body, list(post.hashtags or []), post.link_url or "")


def check_target(
    post: SocialPost, t: SocialPostTarget, account: SocialAccount, items: list[MediaItem]
) -> dict[str, Any]:
    p = platforms.PLATFORMS[account.platform]
    text = target_text(post, t, account)
    problems = p.problems(text, items, account.meta)
    if account.status != "active":
        problems.insert(
            0,
            "This account needs to be reconnected."
            if account.status == "needs_reauth"
            else "This account is disabled.",
        )
    return {
        "account_id": str(account.id),
        "platform": account.platform,
        "text": text,
        "characters": p.count(text),
        "limit": p.char_limit(account.meta),
        "problems": problems,
    }


async def targets_of(s, post_id: uuid.UUID) -> list[SocialPostTarget]:
    return list(
        (
            await s.scalars(
                select(SocialPostTarget)
                .where(SocialPostTarget.post_id == post_id)
                .order_by(SocialPostTarget.id)
            )
        ).all()
    )


async def accounts_by_id(s, ids: list[uuid.UUID]) -> dict[uuid.UUID, SocialAccount]:
    if not ids:
        return {}
    return {a.id: a for a in (await s.scalars(select(SocialAccount).where(SocialAccount.id.in_(ids)))).all()}


async def full_check(s, post: SocialPost, targets: list[SocialPostTarget]) -> list[dict[str, Any]]:
    assets = await media_assets(s, post.workspace_id, list(post.media or []))
    items = media_items(assets, list(post.media or []))
    accounts = await accounts_by_id(s, [t.account_id for t in targets])
    return [check_target(post, t, accounts[t.account_id], items) for t in targets if t.account_id in accounts]


# ---------------------------------------------------------------------------- approvals and scheduling


def needs_approval(
    st: SocialSettings,
    role: WorkspaceRole,
    post: SocialPost,
    accounts: list[SocialAccount],
    *,
    via_api: bool = False,
) -> bool:
    """`via_api`: this request uses an API key. A post a person drafted that an API key then schedules or
    edits is treated like a post created with an API key."""
    if st.require_approval and role not in MANAGER_ROLES:
        return True
    return bool((post.via_api or via_api) and any(not policy_of(a).get("autonomous") for a in accounts))


async def managers(s, ws_id: uuid.UUID) -> list[uuid.UUID]:
    return list(
        (
            await s.scalars(
                select(WorkspaceMember.user_id).where(
                    WorkspaceMember.workspace_id == ws_id, WorkspaceMember.role.in_(MANAGER_ROLES)
                )
            )
        ).all()
    )


def post_link(post: SocialPost, tab: str = "queue") -> str:
    return f"/w/{post.workspace_id}/social?tab={tab}&post={post.id}"


def workflow_id(post_id: uuid.UUID | str) -> str:
    return f"social-post-{post_id}"


async def wake(post_id: uuid.UUID | str) -> bool:
    """Start the post's scheduler workflow, or tell the running one that something changed. Never raises."""
    from virelo.social.workflow import SocialPostWorkflow
    from virelo.temporal_client import get_client

    try:
        client = await get_client()
        await client.start_workflow(
            SocialPostWorkflow.run,
            str(post_id),
            id=workflow_id(post_id),
            task_queue=get_settings().temporal_task_queue,
            start_signal="changed",
        )
        return True
    except Exception as e:
        log.warning(
            "could not start or signal the scheduler of social post %s: %s", post_id, type(e).__name__
        )
        return False


async def wake_workspace(s, ws_id: uuid.UUID) -> list[uuid.UUID]:
    """Ids of posts whose schedulers must re-check (after pausing or resuming)."""
    return list(
        (
            await s.scalars(
                select(SocialPost.id).where(
                    SocialPost.workspace_id == ws_id, SocialPost.status.in_(("scheduled", "publishing"))
                )
            )
        ).all()
    )


async def overdue(s, ws_id: uuid.UUID, at: datetime | None = None) -> list[SocialPost]:
    at = at or now()
    return list(
        (
            await s.scalars(
                select(SocialPost).where(
                    SocialPost.workspace_id == ws_id,
                    SocialPost.status == "scheduled",
                    SocialPost.scheduled_at < at - LATE_GRACE,
                )
            )
        ).all()
    )


async def count_by_status(s, ws_id: uuid.UUID) -> dict[str, int]:
    rows = (
        await s.execute(
            select(SocialPost.status, func.count())
            .where(SocialPost.workspace_id == ws_id)
            .group_by(SocialPost.status)
        )
    ).all()
    return {k: int(v) for k, v in rows}
