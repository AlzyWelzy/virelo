# SPDX-License-Identifier: AGPL-3.0-or-later
"""The installation's import policy, set by superadmins in the admin console (system setting `hub.policy`).

Defaults are permissive about *where* a package comes from (signatures are shown, not required) and strict
about *what* it may do: high-risk agent tools always need the importer's explicit confirmation, imported
automations always arrive disabled, and nothing in a package can carry secrets.
"""

from __future__ import annotations

import fnmatch
from typing import Any

from pydantic import BaseModel, Field, field_validator

from virelo.hub.manifest import NAME_RE

SETTING_KEY = "hub.policy"


class HubPolicy(BaseModel):
    allow_imports: bool = True  # off: nobody can import packages (export still works)
    require_signature: bool = False  # unsigned packages are refused
    trusted_only: bool = False  # only packages signed by this installation or an administrator-trusted key
    allow_sensitive_tools: bool = True  # off: high-risk tools are always removed from imported agents
    allow_index_installs: bool = True  # off: packages can only be imported from files
    # Package names that can never be installed; shell-style patterns (e.g. "crypto-*").
    deny_packages: list[str] = Field(default_factory=list, max_length=200)

    @field_validator("deny_packages")
    @classmethod
    def _patterns(cls, v: list[str]) -> list[str]:
        out = []
        for p in v:
            p = p.strip().lower()
            if not p:
                continue
            if len(p) > 64 or not NAME_RE.match(p.replace("*", "a").replace("?", "a")):
                raise ValueError(f"invalid package name pattern {p!r}")
            out.append(p)
        return list(dict.fromkeys(out))

    def denied(self, name: str) -> bool:
        return any(fnmatch.fnmatchcase(name, p) for p in self.deny_packages)


async def load_policy(s) -> HubPolicy:
    """Administrative session (system settings are not readable by ordinary users)."""
    from virelo.db.models import SystemSetting

    row = await s.get(SystemSetting, SETTING_KEY)
    try:
        return HubPolicy.model_validate(dict(row.value or {}) if row else {})
    except ValueError:
        return HubPolicy()


async def get_policy() -> HubPolicy:
    from virelo.db import db_session

    async with db_session(is_admin=True) as s:
        return await load_policy(s)


def policy_problems(policy: HubPolicy, *, name: str, signature_status: str, trust: str | None) -> list[str]:
    """Why the policy refuses this package (empty: allowed)."""
    out: list[str] = []
    if not policy.allow_imports:
        out.append("An administrator has turned off package imports on this installation.")
    if policy.denied(name):
        out.append(f"An administrator has blocked the package '{name}'.")
    if signature_status == "invalid":
        out.append("The package's signature is invalid: it was changed after it was signed.")
    if trust == "blocked":
        out.append("The package is signed by a publisher an administrator has blocked.")
    if policy.require_signature and signature_status != "valid":
        out.append("This installation only accepts signed packages.")
    if policy.trusted_only and trust not in ("own", "trusted"):
        out.append("This installation only accepts packages from publishers an administrator trusts.")
    return out


def public(policy: HubPolicy) -> dict[str, Any]:
    return policy.model_dump()
