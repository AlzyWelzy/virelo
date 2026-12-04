# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from virelo.db.models import AuditLog


async def audit(
    session: AsyncSession,
    action: str,
    *,
    actor: uuid.UUID | None,
    target_type: str = "",
    target_id: str | uuid.UUID = "",
    workspace_id: uuid.UUID | None = None,
    ip: str = "",
    **details: Any,
) -> None:
    session.add(
        AuditLog(
            action=action,
            actor_user_id=actor,
            target_type=target_type,
            target_id=str(target_id),
            workspace_id=workspace_id,
            ip=ip,
            details=details,
        )
    )
