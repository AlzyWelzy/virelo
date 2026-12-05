# SPDX-License-Identifier: AGPL-3.0-or-later
"""Temporal activities for scheduling and publishing social posts, refreshing tokens and reading engagement.

They run in the administrator database context (the system) and re-check everything they act on: the post's
status and version, the workspace kill switch, the account's state and its rate limits. Every publish attempt
is audited and ends in a `social.post.published` or `social.post.failed` event.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from temporalio import activity

from virelo.db import db_session
from virelo.db.models import Asset
from virelo.db.models_social import SocialAccount, SocialCredential, SocialPost, SocialPostTarget
from virelo.security import crypto
from virelo.services import storage
from virelo.services.audit import audit
from virelo.services.events import emit_on_commit
from virelo.social import config, links, platforms, service
from virelo.social import http as social_http
from virelo.social.media import MediaError, prepare_image
from virelo.social.platforms.base import LinkCard, MediaItem, PlatformError, PublishRequest

log = logging.getLogger("virelo.social.activities")

MAX_WAIT_S = 24 * 3600
PAUSE_RECHECK_S = 3600
REFRESH_AHEAD = timedelta(minutes=5)
IMAGE_READ_MAX = 60 * 1024 * 1024


def cred_purpose(account_id: uuid.UUID | str) -> str:
    return f"social-account:{account_id}"


def encrypt_creds(account_id: uuid.UUID, creds: dict[str, Any]) -> bytes:
    return crypto.encrypt(json.dumps(creds), cred_purpose(account_id))


def decrypt_creds(account_id: uuid.UUID, blob: bytes) -> dict[str, Any]:
    return json.loads(crypto.decrypt_str(blob, cred_purpose(account_id)))


# ---------------------------------------------------------------------------- credentials


class NeedsReauth(Exception):
    pass


async def fresh_creds(account_id: uuid.UUID, http) -> tuple[dict[str, Any], dict[str, Any]]:
    """Decrypted credentials, refreshed first when they expire soon. Returns (creds, app extras).

    The credential row stays locked while refreshing, so two workers never use the same rotating refresh token.
    """
    async with db_session(is_admin=True) as s:
        acc = await s.get(SocialAccount, account_id)
        cred = await s.get(SocialCredential, account_id, with_for_update=True)
        if acc is None or cred is None:
            raise NeedsReauth("The account's credentials are missing; reconnect it.")
        creds = decrypt_creds(account_id, cred.secret_enc)
        app = (
            await config.app_config(s, acc.platform)
            if platforms.PLATFORMS[acc.platform].needs_admin_app
            else None
        )
        if cred.expires_at is None or cred.expires_at > datetime.now(UTC) + REFRESH_AHEAD:
            return creds, (app.extra if app else {})
        p = platforms.PLATFORMS[acc.platform]
        try:
            refreshed = await p.refresh(http, creds, app)
        except PlatformError as e:
            if e.auth or e.permanent:
                raise NeedsReauth(f"The token could not be refreshed: {e.message}") from e
            raise
        if refreshed is None:
            if cred.expires_at < datetime.now(UTC):
                raise NeedsReauth(
                    "The token has expired and this platform cannot refresh it; reconnect the account."
                )
            return creds, (app.extra if app else {})
        creds, exp = refreshed
        cred.secret_enc, cred.expires_at, cred.refreshed_at, cred.updated_at = (
            encrypt_creds(account_id, creds),
            exp,
            func.now(),
            func.now(),
        )
        return creds, (app.extra if app else {})


async def mark_reauth(account_id: uuid.UUID, reason: str) -> None:
    from virelo.collab import notifications

    async with db_session(is_admin=True) as s:
        acc = await s.get(SocialAccount, account_id, with_for_update=True)
        if acc is None or acc.status == "needs_reauth":
            return
        acc.status, acc.last_error, acc.updated_at = "needs_reauth", reason[:1000], func.now()
        await audit(s, "social.account_needs_reauth", actor=None, target_type="social_account", target_id=acc.id,
                    workspace_id=acc.workspace_id, platform=acc.platform)  # fmt: skip
        who = await service.managers(s, acc.workspace_id)
        ws, label = acc.workspace_id, f"{platforms.PLATFORMS[acc.platform].label} {acc.handle}"
    await notifications.notify_many(
        [
            notifications.Notice(
                user_id=u,
                type="social_failed",
                title=f"Reconnect {label}",
                body=reason[:300],
                link=f"/w/{ws}/social?tab=accounts",
                workspace_id=ws,
                data={"account_id": str(account_id)},
            )
            for u in who
        ]
    )


async def private_hosts() -> frozenset[str]:
    async with db_session(is_admin=True) as s:
        return await config.private_hosts(s)


# ---------------------------------------------------------------------------- scheduling


@dataclass
class Plan:
    action: str  # wait | publish | stop
    wait_s: float = 0.0
    reason: str = ""


@activity.defn
async def social_plan(post_id: str) -> Plan:
    async with db_session(is_admin=True) as s:
        post = await s.get(SocialPost, uuid.UUID(post_id))
        if post is None:
            return Plan("stop", reason="deleted")
        if post.status == "publishing":
            return Plan("publish", reason="resume")
        if post.status != "scheduled":
            return Plan("stop", reason=post.status)
        st = await service.settings_of(s, post.workspace_id)
        if st.paused:
            return Plan("wait", PAUSE_RECHECK_S, "paused")
        due = ((post.scheduled_at or datetime.now(UTC)) - datetime.now(UTC)).total_seconds()
        if due > 1:
            return Plan("wait", min(due, MAX_WAIT_S), "scheduled")
        return Plan("publish")


@dataclass
class Begin:
    targets: list[str] = field(default_factory=list)
    reason: str = ""


@activity.defn
async def social_begin(post_id: str) -> Begin:
    async with db_session(is_admin=True) as s:
        post = await s.get(SocialPost, uuid.UUID(post_id), with_for_update=True)
        if post is None:
            return Begin(reason="deleted")
        if post.status == "scheduled":
            st = await service.settings_of(s, post.workspace_id)
            if st.paused:
                return Begin(reason="paused")
            if post.scheduled_at and post.scheduled_at > datetime.now(UTC) + timedelta(seconds=5):
                return Begin(reason="not due")  # rescheduled while the timer fired
            post.status, post.updated_at, post.error = "publishing", func.now(), ""
        elif post.status != "publishing":
            return Begin(reason=post.status)
        ids = (
            await s.scalars(
                select(SocialPostTarget.id).where(
                    SocialPostTarget.post_id == post.id,
                    SocialPostTarget.status.in_(("pending", "publishing")),
                )
            )
        ).all()
        return Begin(targets=[str(i) for i in ids])


# ---------------------------------------------------------------------------- publishing one target


@dataclass
class TargetIn:
    target_id: str
    attempt: int


@dataclass
class TargetOut:
    status: str  # published | failed | retry | rate_limited | paused | stopped
    wait_s: float = 0.0
    error: str = ""


@dataclass
class _Job:
    target_id: uuid.UUID
    post_id: uuid.UUID
    workspace_id: uuid.UUID
    account_id: uuid.UUID
    platform: str
    dry_run: bool
    text: str
    media: list[dict[str, Any]]
    link_url: str
    meta: dict[str, Any]
    stable_time: datetime | None
    actor: uuid.UUID | None


async def _claim(inp: TargetIn) -> _Job | TargetOut:
    async with db_session(is_admin=True) as s:
        t = await s.get(SocialPostTarget, uuid.UUID(inp.target_id), with_for_update=True)
        if t is None:
            return TargetOut("stopped", error="deleted")
        if t.status in ("published", "failed", "skipped"):
            return TargetOut(t.status, error=t.error)
        post = await s.get(SocialPost, t.post_id)
        acc = await s.get(SocialAccount, t.account_id)
        if post is None or acc is None:
            return TargetOut("stopped", error="deleted")
        if post.status != "publishing":
            return TargetOut("stopped", error=post.status)
        st = await service.settings_of(s, post.workspace_id)
        if st.paused:
            return TargetOut("paused", PAUSE_RECHECK_S)
        p = platforms.PLATFORMS[acc.platform]

        def fail(msg: str) -> TargetOut:
            t.status, t.error = "failed", msg[:2000]
            _record(s, post, t, acc, ok=False)
            return TargetOut("failed", error=msg)

        if acc.status != "active":
            return fail(
                "The account needs to be reconnected."
                if acc.status == "needs_reauth"
                else "The account is disabled."
            )
        if not post.dry_run:
            state = await config.platform_state(s, acc.platform)
            if not state.usable:
                return fail(f"{p.label} is switched off by the administrator.")
            wait = await service.rate_wait(s, acc)
            if wait > 0:
                return TargetOut("rate_limited", wait)
            if t.status == "publishing" and not p.idempotent:
                return fail(
                    "An earlier attempt was interrupted after it may have reached the platform. Check the account "
                    "before publishing this again (duplicate it as a new post)."
                )
        t.status, t.attempts = "publishing", t.attempts + 1
        return _Job(
            target_id=t.id,
            post_id=post.id,
            workspace_id=post.workspace_id,
            account_id=acc.id,
            platform=acc.platform,
            dry_run=post.dry_run,
            text=service.target_text(post, t, acc),
            media=list(post.media or []),
            link_url=post.link_url or "",
            meta={**(acc.meta or {}), **service.policy_of(acc)},
            stable_time=post.scheduled_at,
            actor=post.submitted_by or post.created_by,
        )


def _record(s, post: SocialPost, t: SocialPostTarget, acc: SocialAccount, *, ok: bool) -> None:
    """Audit the outcome and emit its event once the transaction commits."""
    data = {
        "post_id": str(post.id),
        "target_id": str(t.id),
        "account_id": str(acc.id),
        "platform": acc.platform,
        "handle": acc.handle,
        "dry_run": post.dry_run,
        "url": t.url or None,
        "external_id": t.external_id or None,
        "error": None if ok else (t.error or None),
    }
    s.add(
        _audit_row(
            "social.publish" if ok else "social.publish_failed",
            actor=post.submitted_by or post.created_by,
            workspace_id=post.workspace_id,
            target_id=str(t.id),
            details=data,
        )
    )
    emit_on_commit(s, post.workspace_id, "social.post.published" if ok else "social.post.failed", data)


def _audit_row(action: str, *, actor, workspace_id, target_id: str, details: dict[str, Any]):
    from virelo.db.models import AuditLog

    return AuditLog(
        action=action,
        actor_user_id=actor,
        target_type="social_post_target",
        target_id=target_id,
        workspace_id=workspace_id,
        details=details,
    )


async def _read_range(key: str, start: int, end: int) -> bytes:
    if end <= start:
        return b""
    out = bytearray()
    async for chunk in storage.stream(key, byte_range=f"bytes={start}-{end - 1}"):
        out += chunk
    return bytes(out)


async def _media(job: _Job, p: platforms.Platform) -> list[MediaItem]:
    """Load attachments, converting images to what the platform accepts (stored as derived assets when the
    platform fetches them by URL)."""
    if not job.media:
        return []
    alts = {str(m["asset_id"]): str(m.get("alt") or "") for m in job.media}
    async with db_session(is_admin=True) as s:
        rows = {
            a.id: a
            for a in (
                await s.scalars(
                    select(Asset).where(Asset.id.in_([uuid.UUID(str(m["asset_id"])) for m in job.media]))
                )
            ).all()
        }
    items: list[MediaItem] = []
    for m in job.media:
        a = rows.get(uuid.UUID(str(m["asset_id"])))
        if a is None or a.workspace_id != job.workspace_id:
            raise PlatformError("An attached file was deleted.", permanent=True)
        alt = alts.get(str(a.id), "")
        if a.kind == "image":
            if a.size_bytes > IMAGE_READ_MAX:
                raise PlatformError(f"{a.name} is too large to publish.", permanent=True)
            raw = await storage.get_bytes(a.storage_key)
            try:
                prep = await asyncio.to_thread(prepare_image, raw, a.mime, p.caps)
            except MediaError as e:
                raise PlatformError(f"{a.name}: {e}", permanent=True) from e
            asset_id, name = a.id, a.name
            if prep.changed and p.key == "instagram" and not job.dry_run:
                asset_id, name = await _derived(job, a, prep.data, prep.mime)
            item = MediaItem(
                str(asset_id),
                name,
                prep.mime,
                "image",
                len(prep.data),
                alt,
                prep.width,
                prep.height,
                prep.data,
            )
        elif a.kind == "video":
            key = a.storage_key
            item = MediaItem(str(a.id), a.name, a.mime, "video", a.size_bytes, alt,
                             read_range=lambda st, en, k=key: _read_range(k, st, en))  # fmt: skip
            asset_id, name = a.id, a.name
        else:
            raise PlatformError(f"{a.name} is not an image or a video.", permanent=True)
        if p.key == "instagram":
            item.public_url = links.media_url(asset_id, job.workspace_id, name)
        items.append(item)
    return items


async def _derived(job: _Job, parent: Asset, data: bytes, mime: str) -> tuple[uuid.UUID, str]:
    from virelo.services.assets import create_asset

    stem = parent.name.rsplit(".", 1)[0]
    name = f"{stem}-{job.platform}.{'png' if mime == 'image/png' else 'jpg'}"
    async with db_session(is_admin=True) as s:
        a = await create_asset(
            s,
            workspace_id=job.workspace_id,
            created_by=parent.created_by,
            data=data,
            name=name,
            source="generated",
            mime=mime,
            parent_id=parent.id,
            provenance={"tool": "social.media", "platform": job.platform, "from": str(parent.id)},
        )
        return a.id, a.name


async def _link(job: _Job, p: platforms.Platform) -> LinkCard | None:
    if not job.link_url or not p.caps.link_card:
        return None
    if p.builds_own_card:
        return LinkCard(url=job.link_url)
    try:
        prev = await links.fetch_preview(job.link_url)
    except Exception:  # a preview is decoration: never fail or retry the post because of it
        return LinkCard(url=job.link_url)
    return LinkCard(
        url=job.link_url, title=prev["title"], description=prev["description"], image_url=prev["image_url"]
    )


async def _finish_target(job: _Job, *, ok: bool, url: str = "", external_id: str = "", error: str = "",
                         result: dict[str, Any] | None = None, back_to_pending: bool = False) -> None:  # fmt: skip
    async with db_session(is_admin=True) as s:
        t = await s.get(SocialPostTarget, job.target_id, with_for_update=True)
        post = await s.get(SocialPost, job.post_id)
        acc = await s.get(SocialAccount, job.account_id)
        if t is None or post is None or acc is None:
            return
        if back_to_pending:
            t.status, t.error = "pending", error[:2000]
            return
        t.result = result or {}
        if ok:
            t.status, t.url, t.external_id, t.error = "published", url, external_id, ""
            t.published_at = func.now()
        else:
            t.status, t.error = "failed", error[:2000]
        _record(s, post, t, acc, ok=ok)


@activity.defn
async def social_publish_target(inp: TargetIn) -> TargetOut:
    claimed = await _claim(inp)
    if isinstance(claimed, TargetOut):
        return claimed
    job = claimed
    p = platforms.PLATFORMS[job.platform]
    hosts = await private_hosts()
    try:
        media = await _media(job, p)
        req = PublishRequest(
            text=job.text,
            media=media,
            link=await _link(job, p),
            idempotency_key=f"virelo-{job.target_id}",
            stable_time=job.stable_time,
            meta=job.meta,
        )
        problems = p.problems(req.text, req.media, job.meta)
        if problems:
            raise PlatformError(" ".join(problems), permanent=True)
        if job.dry_run:
            await _finish_target(job, ok=True, result={"dry_run": True, "request": p.describe(req)})
            return TargetOut("published")
        async with social_http.client(hosts) as http:
            creds, extra = await fresh_creds(job.account_id, http)
            activity.heartbeat("publishing")
            res = await p.publish(http, {**creds, **extra}, req)
        await _finish_target(
            job,
            ok=True,
            url=res.url,
            external_id=res.external_id,
            result={"request": p.describe(req), **res.extra},
        )
        return TargetOut("published")
    except NeedsReauth as e:
        await mark_reauth(job.account_id, str(e))
        await _finish_target(job, ok=False, error=str(e))
        return TargetOut("failed", error=str(e))
    except PlatformError as e:
        if e.auth:
            await mark_reauth(job.account_id, e.message)
        if e.maybe_sent and not p.idempotent:
            msg = f"{e.message}. The post may or may not have been published; check the account before trying again."
            await _finish_target(job, ok=False, error=msg)
            return TargetOut("failed", error=msg)
        if e.retry_after is not None and not e.permanent:
            await _finish_target(job, ok=False, error=e.message, back_to_pending=True)
            return TargetOut("rate_limited", max(30.0, e.retry_after), e.message)
        if e.permanent:
            await _finish_target(job, ok=False, error=e.message)
            return TargetOut("failed", error=e.message)
        await _finish_target(job, ok=False, error=e.message, back_to_pending=True)
        return TargetOut("retry", error=e.message)
    except Exception as e:  # storage or database trouble: let the workflow retry
        log.warning("publishing target %s failed unexpectedly: %s", job.target_id, type(e).__name__)
        await _finish_target(job, ok=False, error=f"Internal error: {type(e).__name__}", back_to_pending=True)
        return TargetOut("retry", error=type(e).__name__)


@activity.defn
async def social_fail_target(inp: TargetIn) -> None:
    """Give up on a target after its last retry."""
    async with db_session(is_admin=True) as s:
        t = await s.get(SocialPostTarget, uuid.UUID(inp.target_id), with_for_update=True)
        if t is None or t.status in ("published", "failed", "skipped"):
            return
        post = await s.get(SocialPost, t.post_id)
        acc = await s.get(SocialAccount, t.account_id)
        t.status = "failed"
        t.error = f"Gave up after {t.attempts} attempts: {t.error or 'unknown error'}"[:2000]
        if post is not None and acc is not None:
            _record(s, post, t, acc, ok=False)


@activity.defn
async def social_finish(post_id: str) -> str:
    from virelo.collab import notifications

    async with db_session(is_admin=True) as s:
        post = await s.get(SocialPost, uuid.UUID(post_id), with_for_update=True)
        if post is None:
            return "deleted"
        if post.status != "publishing":
            return post.status
        targets = await service.targets_of(s, post.id)
        if not targets:  # every account was removed while it waited
            post.status, post.error, post.updated_at = "draft", "Its accounts were removed.", func.now()
            post.version += 1
            return "draft"
        if any(t.status in ("pending", "publishing") for t in targets):
            return "publishing"
        failed = [t for t in targets if t.status == "failed"]
        if failed:
            accounts = await service.accounts_by_id(s, [t.account_id for t in failed])
            post.status = "failed"
            post.error = "; ".join(
                f"{accounts[t.account_id].handle if t.account_id in accounts else 'account'}: {t.error}"
                for t in failed
            )[:4000]
        else:
            post.status, post.error = "published", ""
        post.published_at = (
            max((t.published_at for t in targets if t.published_at), default=None) or func.now()
        )
        post.updated_at = func.now()
        status, ws, who, link = (
            post.status,
            post.workspace_id,
            post.submitted_by or post.created_by,
            service.post_link(post),
        )
        n_failed, n_total, dry = len(failed), len(targets), post.dry_run
    if status == "failed" and who:
        await notifications.notify(
            who,
            "social_failed",
            f"A social post failed on {n_failed} of {n_total} account{'s' if n_total != 1 else ''}",
            body="Open the queue to see why and try again.",
            link=link,
            workspace_id=ws,
            data={"post_id": post_id, "dry_run": dry},
        )
    return status


# ---------------------------------------------------------------------------- tokens and engagement


@activity.defn
async def social_refresh_tokens() -> dict[str, int]:
    """Refresh every token that expires within the next hour."""
    soon = datetime.now(UTC) + timedelta(hours=1)
    async with db_session(is_admin=True) as s:
        rows = (
            await s.execute(
                select(SocialCredential.account_id)
                .join(SocialAccount, SocialAccount.id == SocialCredential.account_id)
                .where(
                    SocialCredential.expires_at.is_not(None),
                    SocialCredential.expires_at < soon,
                    SocialAccount.status == "active",
                )
            )
        ).all()
    hosts = await private_hosts()
    out = {"checked": len(rows), "refreshed": 0, "needs_reauth": 0, "errors": 0}
    for (account_id,) in rows:
        activity.heartbeat(str(account_id))
        try:
            async with social_http.client(hosts) as http:
                # REFRESH_AHEAD is 5 minutes; refresh anything inside the hour by asking for it explicitly.
                await _force_refresh(account_id, http)
            out["refreshed"] += 1
        except NeedsReauth as e:
            await mark_reauth(account_id, str(e))
            out["needs_reauth"] += 1
        except Exception as e:
            log.warning("token refresh of social account %s failed: %s", account_id, type(e).__name__)
            out["errors"] += 1
    return out


async def _force_refresh(account_id: uuid.UUID, http) -> None:
    async with db_session(is_admin=True) as s:
        acc = await s.get(SocialAccount, account_id)
        cred = await s.get(SocialCredential, account_id, with_for_update=True)
        if acc is None or cred is None:
            return
        p = platforms.PLATFORMS[acc.platform]
        app = await config.app_config(s, acc.platform) if p.needs_admin_app else None
        creds = decrypt_creds(account_id, cred.secret_enc)
        try:
            refreshed = await p.refresh(http, creds, app)
        except PlatformError as e:
            if e.auth or e.permanent:
                raise NeedsReauth(f"The token could not be refreshed: {e.message}") from e
            raise
        if refreshed is None:
            if cred.expires_at and cred.expires_at < datetime.now(UTC):
                raise NeedsReauth(
                    "The token has expired and this platform cannot refresh it; reconnect the account."
                )
            return
        new, exp = refreshed
        cred.secret_enc, cred.expires_at = encrypt_creds(account_id, new), exp
        cred.refreshed_at = cred.updated_at = func.now()


@dataclass
class MetricsIn:
    post_id: str = ""
    workspace_id: str = ""
    days: int = 30


@activity.defn
async def social_collect_metrics(inp: MetricsIn) -> dict[str, int]:
    """Fetch likes, reposts and replies for recently published targets (one post, or all of the last N days)."""
    since = datetime.now(UTC) - timedelta(days=max(1, min(inp.days, 90)))
    async with db_session(is_admin=True) as s:
        q = (
            select(SocialPostTarget.id, SocialPostTarget.account_id, SocialPostTarget.external_id)
            .join(SocialPost, SocialPost.id == SocialPostTarget.post_id)
            .join(SocialAccount, SocialAccount.id == SocialPostTarget.account_id)
            .where(
                SocialPostTarget.status == "published",
                SocialPostTarget.external_id != "",
                SocialPost.dry_run.is_(False),
                SocialAccount.status == "active",
            )
        )
        if inp.post_id:
            q = q.where(SocialPostTarget.post_id == uuid.UUID(inp.post_id))
        else:
            q = q.where(SocialPostTarget.published_at > since)
        if inp.workspace_id:
            q = q.where(SocialPost.workspace_id == uuid.UUID(inp.workspace_id))
        rows = (await s.execute(q.limit(5000))).all()
        accounts = await service.accounts_by_id(s, list({r[1] for r in rows}))
    hosts = await private_hosts()
    out = {"targets": len(rows), "updated": 0, "errors": 0}
    by_account: dict[uuid.UUID, list[tuple[uuid.UUID, str]]] = {}
    for tid, aid, ext in rows:
        by_account.setdefault(aid, []).append((tid, ext))
    for aid, items in by_account.items():
        acc = accounts.get(aid)
        if acc is None or not platforms.PLATFORMS[acc.platform].caps.metrics:
            continue
        p = platforms.PLATFORMS[acc.platform]
        try:
            async with social_http.client(hosts) as http:
                creds, extra = await fresh_creds(aid, http)
                for tid, ext in items:
                    activity.heartbeat(str(tid))
                    try:
                        m = await p.metrics(http, {**creds, **extra}, ext, acc.meta or {})
                    except PlatformError as e:
                        if e.auth:
                            raise
                        out["errors"] += 1
                        continue
                    async with db_session(is_admin=True) as s:
                        t = await s.get(SocialPostTarget, tid)
                        if t is not None:
                            t.metrics, t.metrics_at = m, func.now()
                    out["updated"] += 1
        except NeedsReauth as e:
            await mark_reauth(aid, str(e))
            out["errors"] += len(items)
        except PlatformError as e:
            if e.auth:
                await mark_reauth(aid, e.message)
            out["errors"] += len(items)
    return out


SOCIAL_ACTIVITIES = [
    social_plan,
    social_begin,
    social_publish_target,
    social_fail_target,
    social_finish,
    social_refresh_tokens,
    social_collect_metrics,
]
