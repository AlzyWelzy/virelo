# SPDX-License-Identifier: AGPL-3.0-or-later
"""Bring-your-own-key external AI providers (docs/EXTERNAL_PROVIDERS.md). Off by default.

A workspace owner or admin stores a provider (kind, optional base URL, an API key that is only ever kept
encrypted) and picks the provider's models the workspace may use. Members choose one of them per
conversation, as the workspace default, for a custom agent or for an evaluation. Nothing here is used unless
an administrator has switched external providers on (system setting `external_ai`).

Every table is protected by row-level security (migration byok_01). References between them are composite
foreign keys that include `workspace_id`, so a row can never point at another workspace's provider or model,
even if an API check were missing.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from virelo.db.models import Base, new_id

PROVIDER_KINDS = ("openai_compatible", "openai", "anthropic", "google", "mistral", "openrouter")


class ExternalAIProvider(Base):
    __tablename__ = "ext_ai_providers"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(30))
    name: Mapped[str] = mapped_column(String(100))
    # Only for openai_compatible; empty for the fixed providers (their SDK knows its endpoint).
    base_url: Mapped[str] = mapped_column(String(500), default="")
    # AES-GCM ciphertext (virelo.security.crypto, purpose "ext-ai-key:<workspace>:<provider>"). Never returned.
    key_enc: Mapped[bytes | None] = mapped_column(LargeBinary)
    key_hint: Mapped[str] = mapped_column(String(12), default="")  # "…abcd", or "" when no key is set
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(String(20), default="untested")  # untested | testing | ok | failed
    last_error: Mapped[str] = mapped_column(Text, default="")
    last_tested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Model names the provider listed during the last test (capped), to help pick models.
    available_models: Mapped[list[Any]] = mapped_column(default=list, server_default=text("'[]'::jsonb"))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("workspace_id", "name", name="ext_ai_providers_ws_name_key"),
        UniqueConstraint("id", "workspace_id", name="ext_ai_providers_id_ws_key"),
    )


class ExternalAIModel(Base):
    """A model of a provider that the workspace chose to offer (by the provider's own model name)."""

    __tablename__ = "ext_ai_models"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    provider_id: Mapped[uuid.UUID] = mapped_column()
    model: Mapped[str] = mapped_column(String(200))
    label: Mapped[str] = mapped_column(String(200), default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        ForeignKeyConstraint(
            ["provider_id", "workspace_id"],
            ["ext_ai_providers.id", "ext_ai_providers.workspace_id"],
            ondelete="CASCADE",
            name="ext_ai_models_provider_fkey",
        ),
        UniqueConstraint("provider_id", "model", name="ext_ai_models_provider_model_key"),
        UniqueConstraint("id", "workspace_id", name="ext_ai_models_id_ws_key"),
    )


class ExternalAIWorkspaceSettings(Base):
    """The workspace's default chat model. No row (or a NULL model) means the installation's local model."""

    __tablename__ = "ext_ai_workspace_settings"
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    default_model_id: Mapped[uuid.UUID | None] = mapped_column()
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # FK (default_model_id, workspace_id) -> ext_ai_models(id, workspace_id) ON DELETE SET NULL
    # (default_model_id) is created in the migration (SQLAlchemy cannot express the column list).


class ExternalAIConversationModel(Base):
    """A conversation's explicit model choice. `model_id` NULL: explicitly the local model."""

    __tablename__ = "ext_ai_conversation_models"
    conversation_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    model_id: Mapped[uuid.UUID | None] = mapped_column()
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        ForeignKeyConstraint(
            ["conversation_id", "workspace_id"],
            ["conversations.id", "conversations.workspace_id"],
            ondelete="CASCADE",
            name="ext_ai_conv_models_conversation_fkey",
        ),
    )
    # FK (model_id, workspace_id) -> ext_ai_models(id, workspace_id) ON DELETE SET NULL (model_id): in the
    # migration, like the workspace default.


class ExternalAIAcknowledgement(Base):
    """A user's one-time acknowledgement that messages sent to an external model leave this server."""

    __tablename__ = "ext_ai_acknowledgements"
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    acknowledged_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
