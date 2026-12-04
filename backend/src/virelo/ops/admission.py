# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pausing admission of new background jobs (decision D-11).

The ops monitor pauses admission when the data disk reaches VIRELO_OPS_DISK_PAUSE_PCT (90 %) and resumes it
below VIRELO_OPS_DISK_RESUME_PCT (85 %). Administrators can also pause and resume by hand (for maintenance);
the monitor never lifts a pause it did not set. The state lives in system_settings under ADMISSION_KEY.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from virelo.db.models import SystemSetting

ADMISSION_KEY = "ops.admission"


async def admission_state(session: AsyncSession) -> dict[str, Any]:
    row = await session.get(SystemSetting, ADMISSION_KEY)
    return dict(row.value) if row and row.value else {"paused": False}


def refusal_message(state: dict[str, Any]) -> str:
    if state.get("source") == "disk":
        return (
            "New jobs are paused because the server's data disk is almost full "
            f"({state.get('disk_pct', '?')}% used). Administrators have been alerted; "
            "try again once space has been freed."
        )
    reason = state.get("reason") or "maintenance"
    return f"New jobs are paused by an administrator ({reason}). Try again later."


async def check_admission(session: AsyncSession) -> None:
    """Raise 503 with a clear message while admission of new jobs is paused."""
    state = await admission_state(session)
    if state.get("paused"):
        raise HTTPException(503, refusal_message(state))


async def set_admission(
    session: AsyncSession,
    *,
    paused: bool,
    source: str,
    reason: str = "",
    actor: uuid.UUID | None = None,
    disk_pct: float | None = None,
) -> dict[str, Any]:
    row = await session.get(SystemSetting, ADMISSION_KEY, with_for_update=True)
    if row is None:
        row = SystemSetting(key=ADMISSION_KEY, value={})
        session.add(row)
    value: dict[str, Any] = {
        "paused": paused,
        "source": source,
        "reason": reason[:300],
        "since": datetime.now(UTC).isoformat(),
        "by": str(actor) if actor else None,
    }
    if disk_pct is not None:
        value["disk_pct"] = round(disk_pct, 1)
    row.value = value
    row.updated_by = actor
    row.updated_at = datetime.now(UTC)
    return value
