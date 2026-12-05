# SPDX-License-Identifier: AGPL-3.0-or-later
"""Installation administration. Every route requires a superadmin with MFA; every change is audited."""

from __future__ import annotations

import asyncio
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, EmailStr, Field, StringConstraints
from sqlalchemy import delete, func, or_, select, update

from virelo.api.deps import Principal, client_ip, superadmin, valkey
from virelo.api.routers.auth import (
    issue_email_token,
    link,
    notify_after_commit,
    send_email,
    user_public,
)
from virelo.collab import notifications
from virelo.config import get_settings
from virelo.db import db_session
from virelo.db.models import (
    ApiKey,
    AuditLog,
    Conversation,
    EmailOutbox,
    Passkey,
    Run,
    RunStatus,
    Session,
    TokenPurpose,
    User,
    UserStatus,
    Workspace,
)
from virelo.services import email as email_service
from virelo.services.audit import audit
from virelo.services.quotas import QuotaValues
from virelo.services.settings_store import get_setting, put_setting
from virelo.temporal_client import get_client

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(superadmin)])


# ---------------------------------------------------------------------------- users


@router.get("/users")
async def list_users(
    status: UserStatus | None = None,
    q: str = Query(default="", max_length=320),
    limit: int = Query(default=200, ge=1),
) -> list[dict]:
    async with db_session(is_admin=True) as s:
        stmt = select(User).order_by(User.created_at.desc()).limit(min(limit, 1000))
        if status:
            stmt = stmt.where(User.status == status)
        if q:
            stmt = stmt.where(or_(User.email.ilike(f"%{q}%"), User.name.ilike(f"%{q}%")))
        users = (await s.scalars(stmt)).all()
    return [
        {
            **user_public(u),
            "signup_note": u.signup_note,
            "quotas": u.quotas,
            "email_verified": u.email_verified_at is not None,
            "last_login_at": u.last_login_at.isoformat() if u.last_login_at else None,
        }
        for u in users
    ]


Action = Literal["approve", "reject", "suspend", "reactivate", "make-admin", "revoke-admin", "reset-mfa"]


@router.post("/users/{user_id}/{action}")
async def user_action(
    user_id: uuid.UUID, action: Action, request: Request, p: Principal = Depends(superadmin)
) -> dict:
    outbox: list[str] = []
    async with db_session(is_admin=True) as s:
        u = await s.get(User, user_id, with_for_update=True)
        if not u:
            raise HTTPException(404, "User not found")
        if u.id == p.user.id and action in ("suspend", "revoke-admin", "reject", "reset-mfa"):
            raise HTTPException(400, "You can't do that to your own account.")
        url = get_settings().public_url.rstrip("/")
        if action == "approve":
            if u.status not in (
                UserStatus.pending_approval,
                UserStatus.pending_verification,
                UserStatus.rejected,
            ):
                raise HTTPException(400, f"User is {u.status.value}.")
            u.status, u.approved_at, u.approved_by = UserStatus.active, datetime.now(UTC), p.user.id
            outbox.append(
                await send_email(
                    s,
                    u.email,
                    "Your Virelo account is approved",
                    f"Your account on {url} is approved. Sign in: {url}/login\n",
                )
            )
        elif action in ("reject", "suspend"):
            u.status = UserStatus.rejected if action == "reject" else UserStatus.suspended
            # End every way in at once, so reactivating (or approving) later doesn't bring back sessions and
            # API keys from before.
            await s.execute(delete(Session).where(Session.user_id == u.id))
            await s.execute(
                update(ApiKey)
                .where(ApiKey.user_id == u.id, ApiKey.revoked_at.is_(None))
                .values(revoked_at=func.now())
            )
        elif action == "reactivate":
            if u.status != UserStatus.suspended:
                raise HTTPException(400, "Only suspended users can be reactivated.")
            u.status = UserStatus.active
        elif action == "make-admin":
            u.is_superadmin = True
        elif action == "revoke-admin":
            u.is_superadmin = False
        elif action == "reset-mfa":
            u.totp_enabled, u.totp_secret_enc = False, None
            await s.execute(delete(Passkey).where(Passkey.user_id == u.id))
            await s.execute(delete(Session).where(Session.user_id == u.id))
        await audit(
            s,
            f"admin.user_{action.replace('-', '_')}",
            actor=p.user.id,
            target_type="user",
            target_id=u.id,
            ip=client_ip(request),
        )
        out = user_public(u)
    await notify_after_commit(outbox)
    if action == "approve":
        await notifications.account_approved(user_id, p.user.id)
    return out


@router.put("/users/{user_id}/quotas")
async def set_quotas(
    user_id: uuid.UUID, body: QuotaValues, request: Request, p: Principal = Depends(superadmin)
) -> dict:
    """Replace a user's own quota overrides. Omitted or null fields fall back to the installation defaults."""
    async with db_session(is_admin=True) as s:
        u = await s.get(User, user_id)
        if not u:
            raise HTTPException(404, "User not found")
        u.quotas = {k: v for k, v in body.model_dump().items() if v is not None}
        await audit(
            s,
            "admin.user_quotas",
            actor=p.user.id,
            target_type="user",
            target_id=u.id,
            ip=client_ip(request),
            quotas=u.quotas,
        )
    return {"quotas": u.quotas}


class InviteIn(BaseModel):
    email: EmailStr
    name: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] = ""
    superadmin: bool = False


@router.post("/users", status_code=201)
async def invite_user(body: InviteIn, request: Request, p: Principal = Depends(superadmin)) -> dict:
    outbox: list[str] = []
    async with db_session(is_admin=True) as s:
        if await s.scalar(select(User.id).where(func.lower(User.email) == body.email.lower())):
            raise HTTPException(409, "An account with this email already exists.")
        u = User(
            email=body.email.lower(),
            name=body.name,
            status=UserStatus.active,
            is_superadmin=body.superadmin,
            approved_at=datetime.now(UTC),
            approved_by=p.user.id,
        )
        s.add(u)
        await s.flush()
        token = await issue_email_token(s, u, TokenPurpose.setup_account)
        setup = link("/reset-password", token)
        outbox.append(
            await send_email(
                s,
                u.email,
                "You're invited to Virelo",
                f"An administrator created a Virelo account for you.\n\nSet your password:\n\n{setup}\n\n"
                "The link is valid for 7 days.\n",
            )
        )
        await audit(
            s, "admin.user_invite", actor=p.user.id, target_type="user", target_id=u.id, ip=client_ip(request)
        )
        cfg, _ = await email_service.load_config(s)
        # The link sets the account's password. It is shown only while the installation can't email it;
        # otherwise only the invitee receives it.
        out = {
            **user_public(u),
            "setup_link": None if email_service.provider_configured(cfg) else setup,
            "emailed": email_service.provider_configured(cfg),
        }
    await notify_after_commit(outbox)
    return out


# ---------------------------------------------------------------------------- settings


class EmailSettingsIn(BaseModel):
    provider: Literal["", "smtp", "ses_smtp", "resend", "brevo"]
    from_address: EmailStr | None = None
    from_name: str = "Virelo"
    host: str = ""
    port: int = 587
    security: Literal["starttls", "ssl", "none"] = "starttls"
    username: str = ""
    password: str | None = None  # None = keep existing
    api_key: str | None = None  # None = keep existing


@router.get("/settings/email")
async def get_email_settings() -> dict:
    async with db_session(is_admin=True) as s:
        cfg, secret = await get_setting(s, email_service.SETTING_KEY)
    return {**cfg, "password_set": bool(secret.get("password")), "api_key_set": bool(secret.get("api_key"))}


@router.put("/settings/email")
async def put_email_settings(
    body: EmailSettingsIn, request: Request, p: Principal = Depends(superadmin)
) -> dict:
    async with db_session(is_admin=True) as s:
        _, secret = await get_setting(s, email_service.SETTING_KEY)
        if body.password is not None:
            secret["password"] = body.password
        if body.api_key is not None:
            secret["api_key"] = body.api_key
        cfg = body.model_dump(exclude={"password", "api_key"})
        cfg["from_address"] = str(body.from_address) if body.from_address else ""
        await put_setting(s, email_service.SETTING_KEY, cfg, secret, actor=p.user.id)
        await audit(s, "admin.settings_email", actor=p.user.id, ip=client_ip(request), provider=body.provider)
    return {"ok": True}


class TestEmailIn(BaseModel):
    to: EmailStr


@router.post("/settings/email/test")
async def test_email(body: TestEmailIn, p: Principal = Depends(superadmin)) -> dict:
    async with db_session(is_admin=True) as s:
        cfg, secret = await get_setting(s, email_service.SETTING_KEY)
    try:
        provider = await email_service.deliver(
            cfg,
            secret,
            str(body.to),
            "Virelo test email",
            "This is a test message from your Virelo installation.\n",
        )
    except Exception as e:
        raise HTTPException(400, f"Sending failed: {type(e).__name__}: {e}") from e
    return {"ok": True, "provider": provider}


class SignupSettingsIn(BaseModel):
    mode: Literal["approval", "open", "invite"]


@router.get("/settings/signup")
async def get_signup_settings() -> dict:
    async with db_session(is_admin=True) as s:
        value, _ = await get_setting(s, "signup")
    return {"mode": value.get("mode") or get_settings().signup_mode}


@router.put("/settings/signup")
async def put_signup_settings(
    body: SignupSettingsIn, request: Request, p: Principal = Depends(superadmin)
) -> dict:
    async with db_session(is_admin=True) as s:
        await put_setting(s, "signup", {"mode": body.mode}, None, actor=p.user.id)
        await audit(s, "admin.settings_signup", actor=p.user.id, ip=client_ip(request), mode=body.mode)
    return {"mode": body.mode}


class RetentionSettingsIn(BaseModel):
    # 0 keeps everything. At most ten years.
    history_days: int = Field(ge=0, le=3650, strict=True)  # strict: true or "90" is not a number of days


@router.get("/settings/retention")
async def get_retention_settings() -> dict:
    """How long run, approval and agent invocation history is kept (the nightly maintenance deletes older)."""
    from virelo.collab.maintenance import DEFAULT_HISTORY_DAYS, HISTORY_SETTING, history_days_of

    async with db_session(is_admin=True) as s:
        value, _ = await get_setting(s, HISTORY_SETTING)
    return {"history_days": history_days_of(value), "default_days": DEFAULT_HISTORY_DAYS}


@router.put("/settings/retention")
async def put_retention_settings(
    body: RetentionSettingsIn, request: Request, p: Principal = Depends(superadmin)
) -> dict:
    from virelo.collab.maintenance import DEFAULT_HISTORY_DAYS, HISTORY_SETTING

    async with db_session(is_admin=True) as s:
        value, _ = await get_setting(s, HISTORY_SETTING)
        await put_setting(
            s, HISTORY_SETTING, {**value, "history_days": body.history_days}, None, actor=p.user.id
        )
        await audit(
            s,
            "admin.settings_retention",
            actor=p.user.id,
            ip=client_ip(request),
            history_days=body.history_days,
        )
    return {"history_days": body.history_days, "default_days": DEFAULT_HISTORY_DAYS}


@router.get("/outbox")
async def outbox(limit: int = Query(default=100, ge=1)) -> list[dict]:
    """Recipient, subject and status always. Bodies hold sign-in, verification and reset links, so they are
    shown only while no email provider is configured (administrators then pass links on by hand); once
    one is, every body is hidden, also of messages queued before."""
    async with db_session(is_admin=True) as s:
        cfg, _ = await email_service.load_config(s)
        rows = (
            await s.scalars(
                select(EmailOutbox).order_by(EmailOutbox.created_at.desc()).limit(min(limit, 500))
            )
        ).all()
    hide = email_service.provider_configured(cfg)
    return [
        {
            "id": str(r.id),
            "to": r.to_address,
            "subject": r.subject,
            "body": None if hide else r.body_text,
            "body_hidden": hide,
            "status": r.status,
            "provider": r.provider,
            "error": r.error,
            "attempts": r.attempts,
            "created_at": r.created_at.isoformat(),
            "sent_at": r.sent_at.isoformat() if r.sent_at else None,
        }
        for r in rows
    ]


@router.post("/outbox/{outbox_id}/resend")
async def resend(outbox_id: uuid.UUID, p: Principal = Depends(superadmin)) -> dict:
    async with db_session(is_admin=True) as s:
        r = await s.get(EmailOutbox, outbox_id)
        if not r:
            raise HTTPException(404, "Not found")
        r.status = "queued"
    try:
        client = await get_client()
        await client.start_workflow(
            "SendEmail",
            str(outbox_id),
            id=f"email-{outbox_id}-{int(time.time())}",
            task_queue=get_settings().temporal_task_queue,
        )
    except Exception as e:
        raise HTTPException(503, f"Could not queue the email: {type(e).__name__}") from e
    return {"ok": True}


# ---------------------------------------------------------------------------- activity


@router.get("/runs")
async def recent_runs(limit: int = Query(default=100, ge=1), status: RunStatus | None = None) -> list[dict]:
    async with db_session(is_admin=True) as s:
        stmt = (
            select(Run, User.email)
            .join(User, User.id == Run.created_by, isouter=True)
            .order_by(Run.created_at.desc())
            .limit(min(limit, 500))
        )
        if status:
            stmt = stmt.where(Run.status == status)
        rows = (await s.execute(stmt)).all()
    out = []
    for r, email in rows:
        dur = (r.finished_at - r.started_at).total_seconds() if r.finished_at and r.started_at else None
        out.append(
            {
                "id": str(r.id),
                "kind": r.kind,
                "status": r.status.value,
                "user": email,
                "model": r.model,
                "usage": r.usage,
                "error": r.error[:500],
                "created_at": r.created_at.isoformat(),
                "duration_s": dur,
                "workflow_id": r.workflow_id,
            }
        )
    return out


@router.get("/audit")
async def audit_log(
    limit: int = Query(default=200, ge=1), action: str = Query(default="", max_length=100)
) -> list[dict]:
    async with db_session(is_admin=True) as s:
        stmt = (
            select(AuditLog, User.email)
            .join(User, User.id == AuditLog.actor_user_id, isouter=True)
            .order_by(AuditLog.id.desc())
            .limit(min(limit, 1000))
        )
        if action:
            stmt = stmt.where(AuditLog.action.like(f"{action}%"))
        rows = (await s.execute(stmt)).all()
    return [
        {
            "id": a.id,
            "at": a.at.isoformat(),
            "actor": email,
            "action": a.action,
            "target_type": a.target_type,
            "target_id": a.target_id,
            "ip": a.ip,
            "details": a.details,
        }
        for a, email in rows
    ]


# ---------------------------------------------------------------------------- system


async def _prom(c: httpx.AsyncClient, query: str) -> list[dict[str, Any]]:
    try:
        r = await c.get("http://prometheus:9090/api/v1/query", params={"query": query}, timeout=4)
        return r.json()["data"]["result"]
    except Exception:
        return []


@router.get("/gpus")
async def gpus() -> list[dict]:
    metrics = {
        "util": "DCGM_FI_DEV_GPU_UTIL",
        "mem_used_mib": "DCGM_FI_DEV_FB_USED",
        "mem_free_mib": "DCGM_FI_DEV_FB_FREE",
        "temp_c": "DCGM_FI_DEV_GPU_TEMP",
        "power_w": "DCGM_FI_DEV_POWER_USAGE",
    }
    async with httpx.AsyncClient() as c:
        results = await asyncio.gather(*[_prom(c, q) for q in metrics.values()])
    gpus: dict[str, dict] = {}
    for key, series in zip(metrics, results, strict=True):
        for sample in series:
            idx = sample["metric"].get("gpu", "?")
            g = gpus.setdefault(
                idx,
                {
                    "index": idx,
                    "name": sample["metric"].get("modelName", ""),
                    "uuid": sample["metric"].get("UUID", ""),
                },
            )
            g[key] = round(float(sample["value"][1]), 1)
    return [gpus[k] for k in sorted(gpus)]


async def _probe(name: str, coro) -> dict:
    start = time.perf_counter()
    try:
        detail = await asyncio.wait_for(coro, 5)
        return {
            "name": name,
            "ok": True,
            "latency_ms": round((time.perf_counter() - start) * 1000),
            "detail": detail,
        }
    except Exception as e:
        return {"name": name, "ok": False, "latency_ms": None, "detail": f"{type(e).__name__}: {e}"[:300]}


async def _http(url: str, expect: int = 200) -> str:
    async with httpx.AsyncClient() as c:
        r = await c.get(url, timeout=4)
    if r.status_code != expect:
        raise RuntimeError(f"HTTP {r.status_code}")
    return "ok"


async def _db() -> str:
    async with db_session() as s:
        v = await s.scalar(select(func.version()))
    return v.split(",")[0]


async def _valkey() -> str:
    info = await valkey().info("server")
    return f"valkey {info.get('valkey_version') or info.get('redis_version')}"


async def _temporal() -> str:
    c = await get_client()
    await c.workflow_service.get_system_info(
        __import__("temporalio.api.workflowservice.v1", fromlist=["x"]).GetSystemInfoRequest()
    )
    return "serving"


async def _llm() -> str:
    async with httpx.AsyncClient() as c:
        r = await c.get(get_settings().llm_base_url.rstrip("/") + "/models", timeout=4)
        r.raise_for_status()
        return ", ".join(m.get("root") or m["id"] for m in r.json().get("data", []))


@router.get("/services")
async def services() -> list[dict]:
    return list(
        await asyncio.gather(
            _probe("database", _db()),
            _probe("cache (valkey)", _valkey()),
            _probe("workflow engine (temporal)", _temporal()),
            _probe("language model", _llm()),
            _probe("object storage (seaweedfs)", _http("http://seaweedfs:9333/cluster/status")),
            _probe("metrics (prometheus)", _http("http://prometheus:9090/-/ready")),
            _probe("dashboards (grafana)", _http("http://grafana:3000/api/health")),
            _probe("logs (loki)", _http("http://loki:3100/ready")),
        )
    )


@router.get("/overview")
async def overview() -> dict:
    since = datetime.now(UTC) - timedelta(days=1)
    async with db_session(is_admin=True) as s:
        by_status = dict((await s.execute(select(User.status, func.count()).group_by(User.status))).all())
        workspaces = await s.scalar(select(func.count()).select_from(Workspace))
        conversations = await s.scalar(select(func.count()).select_from(Conversation))
        runs_24h = dict(
            (
                await s.execute(
                    select(Run.status, func.count()).where(Run.created_at > since).group_by(Run.status)
                )
            ).all()
        )
        tokens = (
            await s.execute(
                select(
                    func.coalesce(func.sum(Run.usage["input_tokens"].as_integer()), 0),
                    func.coalesce(func.sum(Run.usage["output_tokens"].as_integer()), 0),
                ).where(Run.created_at > since)
            )
        ).one()
        avg_s = await s.scalar(
            select(func.avg(func.extract("epoch", Run.finished_at - Run.started_at))).where(
                Run.created_at > since, Run.status == RunStatus.succeeded
            )
        )
        outbox_problems = await s.scalar(
            select(func.count())
            .select_from(EmailOutbox)
            .where(EmailOutbox.status.in_(["failed", "not_configured"]))
        )
    return {
        "users": {k.value: v for k, v in by_status.items()},
        "workspaces": workspaces,
        "conversations": conversations,
        "runs_24h": {k.value: v for k, v in runs_24h.items()},
        "tokens_24h": {"input": int(tokens[0]), "output": int(tokens[1])},
        "avg_run_seconds_24h": round(float(avg_s), 1) if avg_s else None,
        "email_problems": outbox_problems,
        "public_url": get_settings().public_url,
    }
