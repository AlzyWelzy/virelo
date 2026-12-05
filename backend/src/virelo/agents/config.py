# SPDX-License-Identifier: AGPL-3.0-or-later
"""The versioned configuration of a custom agent, its validation, and conversion into a runnable AgentSpec."""

from __future__ import annotations

import re
import uuid
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

from virelo.agents import registry
from virelo.agents.spec import BUILTIN_KEYS, AgentSpec
from virelo.config import get_settings

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,59}\Z")
MAX_COLLECTIONS = 50


class AgentConfig(BaseModel):
    """What an agent does. Every change is stored as a new version."""

    description: str = Field(default="", max_length=2000)
    instructions: str = Field(default="", max_length=20_000)
    tools: list[str] = Field(default_factory=list, max_length=len(registry.TOOLS))
    approval_tools: list[str] = Field(default_factory=list, max_length=len(registry.TOOLS))
    # None: every knowledge collection of the workspace. A list: only these (empty = none).
    knowledge_collection_ids: list[uuid.UUID] | None = None
    temperature: float = Field(default=0.4, ge=0.0, le=1.5)
    max_tokens: int = Field(default=2048, ge=64, le=16_384)
    # One of the workspace's external models (ext_ai_models.id), or None for the installation's local model.
    model_id: uuid.UUID | None = None

    @field_validator("tools", "approval_tools")
    @classmethod
    def _known(cls, v: list[str]) -> list[str]:
        unknown = sorted({t for t in v if t not in registry.BY_NAME})
        if unknown:
            raise ValueError(f"unknown tool(s): {', '.join(unknown)}")
        return registry.known(v)

    @field_validator("knowledge_collection_ids")
    @classmethod
    def _dedupe(cls, v: list[uuid.UUID] | None) -> list[uuid.UUID] | None:
        if v is None:
            return None
        if len(set(v)) > MAX_COLLECTIONS:
            raise ValueError(f"at most {MAX_COLLECTIONS} knowledge collections")
        return list(dict.fromkeys(v))

    @model_validator(mode="after")
    def _approval_subset(self) -> AgentConfig:
        if "approval_tools" not in self.model_fields_set:
            # Not stated: high-risk tools wait for a person's approval (safe default for API clients).
            self.approval_tools = [t for t in self.tools if registry.BY_NAME[t].default_requires_approval]
        extra = [t for t in self.approval_tools if t not in self.tools]
        if extra:
            raise ValueError(f"approval_tools must be a subset of tools (not granted: {', '.join(extra)})")
        return self


def slugify(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:60] or "agent"
    if not s[0].isalnum():
        s = "a" + s[:59]
    return s


def check_slug(slug: str) -> str | None:
    """An error message, or None when the slug is acceptable for a custom agent or department."""
    if not SLUG_RE.match(slug):
        return "Use 1-60 lower-case letters, digits, '-' or '_', starting with a letter or digit."
    if slug in BUILTIN_KEYS:
        return f"'{slug}' is reserved for a built-in agent."
    return None


def to_spec(
    *,
    agent_id: uuid.UUID | str,
    key: str,
    name: str,
    version: int,
    config: dict[str, Any],
) -> AgentSpec:
    """Build the runnable description from a stored config. Unknown tools (removed since) are dropped."""
    cfg = config or {}
    tools = registry.known(list(cfg.get("tools") or []))
    approvals = [t for t in registry.known(list(cfg.get("approval_tools") or [])) if t in tools]
    kids = cfg.get("knowledge_collection_ids")
    max_out = get_settings().agent_max_output_tokens
    return AgentSpec(
        id=str(agent_id),
        key=key,
        name=name,
        version=int(version),
        description=str(cfg.get("description") or ""),
        instructions=str(cfg.get("instructions") or ""),
        tools=tools,
        approval_tools=approvals,
        knowledge_ids=None if kids is None else [str(k) for k in kids],
        temperature=float(cfg.get("temperature", 0.4)),
        max_tokens=max(64, min(int(cfg.get("max_tokens") or max_out), max_out)),
    )
