# SPDX-License-Identifier: AGPL-3.0-or-later
"""The installation switch for external providers (admin console), stored in system_settings.

Default: off, and no setting row at all. While off, no external provider can be configured, tested or called,
and keys stored earlier stay in the database untouched but inert.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from virelo.byok.catalog import ALL_KINDS
from virelo.services.settings_store import get_setting, put_setting

SETTING_KEY = "external_ai"


@dataclass(frozen=True)
class ExternalAIPolicy:
    enabled: bool = False
    # Provider kinds workspaces may use while enabled.
    allowed_kinds: tuple[str, ...] = ALL_KINDS
    # Exact host names or host:port pairs that OpenAI-compatible base URLs may use although they resolve to a
    # private address (a model server on the local network). Empty: only public addresses.
    private_hosts: frozenset[str] = field(default_factory=frozenset)

    def allows(self, kind: str) -> bool:
        return self.enabled and kind in self.allowed_kinds

    def as_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "allowed_kinds": list(self.allowed_kinds),
            "private_hosts": sorted(self.private_hosts),
        }


def from_value(value: dict[str, Any] | None) -> ExternalAIPolicy:
    v = value or {}
    kinds = v.get("allowed_kinds")
    allowed = tuple(k for k in ALL_KINDS if k in kinds) if isinstance(kinds, list) else ALL_KINDS
    hosts = v.get("private_hosts") if isinstance(v.get("private_hosts"), list) else []
    return ExternalAIPolicy(
        enabled=v.get("enabled") is True,
        allowed_kinds=allowed,
        private_hosts=frozenset(str(h).lower() for h in hosts if isinstance(h, str) and h),
    )


async def load_policy(s: AsyncSession) -> ExternalAIPolicy:
    """Read the switch. Call with an administrator-context session (system settings are installation data)."""
    value, _ = await get_setting(s, SETTING_KEY)
    return from_value(value)


async def save_policy(s: AsyncSession, policy: ExternalAIPolicy, actor: uuid.UUID | None) -> None:
    await put_setting(s, SETTING_KEY, policy.as_dict(), None, actor=actor)


async def current_policy() -> ExternalAIPolicy:
    from virelo.db import db_session

    async with db_session(is_admin=True) as s:
        return await load_policy(s)
