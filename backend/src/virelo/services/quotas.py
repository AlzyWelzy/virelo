# SPDX-License-Identifier: AGPL-3.0-or-later
"""Local resource quotas: built-in defaults < installation-wide defaults (admin console) < per-user values.

Quotas exist only to share one server fairly. They are never billing: nothing is bought, sold or settled.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from virelo.services.settings_store import get_setting

SETTING_KEY = "quotas.defaults"


class QuotaValues(BaseModel):
    """Every local quota. `None` means "not set here": fall through to the next level."""

    max_concurrent_runs: int | None = Field(default=None, ge=0, le=100)
    daily_tokens: int | None = Field(default=None, ge=0)
    max_workspaces: int | None = Field(default=None, ge=0, le=1000)
    max_storage_gb: float | None = Field(default=None, ge=0, le=1_000_000)
    max_concurrent_jobs: int | None = Field(default=None, ge=0, le=100)
    images_per_day: int | None = Field(default=None, ge=0)
    video_seconds_per_day: int | None = Field(default=None, ge=0)
    speech_seconds_per_day: int | None = Field(default=None, ge=0)
    documents_per_day: int | None = Field(default=None, ge=0)
    renders_per_day: int | None = Field(default=None, ge=0)


QUOTA_KEYS = tuple(QuotaValues.model_fields)

# Built-in defaults. `daily_tokens` None = unlimited.
BUILTIN: dict[str, float | None] = {
    "max_concurrent_runs": 3,
    "daily_tokens": None,
    "max_workspaces": 20,
    "max_storage_gb": 50,
}


def builtin_defaults() -> dict[str, float | None]:
    # Job allowances live next to the job admission code; imported lazily to avoid an import cycle.
    from virelo.jobs.service import DEFAULT_QUOTAS

    return {**BUILTIN, **DEFAULT_QUOTAS}


def clean(values: dict[str, Any] | None) -> dict[str, Any]:
    """Keep only known keys with a value."""
    return {k: v for k, v in (values or {}).items() if k in QUOTA_KEYS and v is not None}


def merge(installation: dict[str, Any] | None, user: dict[str, Any] | None) -> dict[str, Any]:
    """Effective quotas from the three levels. Pure function (unit-tested)."""
    out: dict[str, Any] = dict(builtin_defaults())
    out.update(clean(installation))
    out.update(clean(user))
    return out


async def installation_defaults(s: AsyncSession) -> dict[str, Any]:
    """The administrator's installation-wide overrides (only the keys that were set)."""
    value, _ = await get_setting(s, SETTING_KEY)
    return clean(value)


async def effective_quotas(s: AsyncSession, user: Any) -> dict[str, Any]:
    return merge(await installation_defaults(s), getattr(user, "quotas", None))


async def tokens_used_24h(user_id: Any, *, jobs_only: bool = False) -> int:
    """Language-model tokens a user consumed in the last 24 hours, from usage records (chat answers, evaluations,
    benchmarks) and the model gateway's request log, in every workspace (also ones they have since left, which their own row-level security would
    hide). `jobs_only` leaves out chat answers (records with a run id), which chat admission counts itself."""
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import func, select

    from virelo.db import db_session
    from virelo.db.models import UsageEvent
    from virelo.db.models_gateway import GatewayRequest

    since = datetime.now(UTC) - timedelta(days=1)
    async with db_session(is_admin=True) as s:
        used = await s.scalar(
            select(func.coalesce(func.sum(UsageEvent.quantity), 0)).where(
                UsageEvent.user_id == user_id,
                UsageEvent.kind == "llm_tokens",
                UsageEvent.at > since,
                *([UsageEvent.run_id.is_(None)] if jobs_only else []),
            )
        )
        # Requests through the model gateway (IDEs, coding agents, API clients) count against the same allowance.
        gateway = await s.scalar(
            select(
                func.coalesce(
                    func.sum(
                        func.coalesce(GatewayRequest.prompt_tokens, 0)
                        + func.coalesce(GatewayRequest.completion_tokens, 0)
                    ),
                    0,
                )
            ).where(GatewayRequest.user_id == user_id, GatewayRequest.created_at > since)
        )
    return int(used or 0) + int(gateway or 0)


async def daily_tokens_left(s: AsyncSession, user: Any) -> int | None:
    """Tokens left in the user's daily allowance, or None when the allowance is unlimited."""
    limit = (await effective_quotas(s, user)).get("daily_tokens")
    if not limit:
        return None
    return max(0, int(limit) - await tokens_used_24h(user.id))
