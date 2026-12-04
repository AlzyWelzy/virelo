# SPDX-License-Identifier: AGPL-3.0-or-later
"""Installation settings kept in the database (editable from the admin console)."""

from __future__ import annotations

import json
import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from virelo.db.models import SystemSetting
from virelo.security import crypto


async def get_setting(session: AsyncSession, key: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Returns (public value, decrypted secret value)."""
    row = await session.get(SystemSetting, key)
    if not row:
        return {}, {}
    secret = json.loads(crypto.decrypt_str(row.secret_enc, f"setting:{key}")) if row.secret_enc else {}
    return dict(row.value or {}), secret


async def put_setting(
    session: AsyncSession,
    key: str,
    value: dict[str, Any],
    secret: dict[str, Any] | None,
    *,
    actor: uuid.UUID | None,
) -> None:
    row = await session.get(SystemSetting, key)
    if not row:
        row = SystemSetting(key=key)
        session.add(row)
    row.value = value
    if secret is not None:
        row.secret_enc = crypto.encrypt(json.dumps(secret), f"setting:{key}") if secret else None
    row.updated_by = actor
    row.updated_at = func.now()


async def list_settings(session: AsyncSession) -> list[SystemSetting]:
    return list((await session.scalars(select(SystemSetting))).all())
