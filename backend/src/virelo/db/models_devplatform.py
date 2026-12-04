# SPDX-License-Identifier: AGPL-3.0-or-later
"""Developer platform: the workspace event log, outbound webhooks and their delivery log.

All three tables are workspace-scoped and protected by row-level security (migration devplatform_01):
events are readable by every member and written only by the system; webhooks and deliveries are visible
to and managed by workspace owners and admins only, because a webhook URL and its traffic can reveal
everything that happens in a workspace.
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
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from virelo.db.models import Base, Timestamped, new_id

__all__ = ["DEVPLATFORM_TABLES", "Webhook", "WebhookDelivery", "WorkspaceEvent"]


class WorkspaceEvent(Base):
    """One thing that happened in a workspace (run finished, job finished, asset created, ...).

    The id is stable across webhook retries and redeliveries, so receivers can use it to de-duplicate.
    """

    __tablename__ = "workspace_events"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    type: Mapped[str] = mapped_column(String(100))
    data: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (Index("wevents_ws_created_idx", "workspace_id", "created_at"),)


class Webhook(Timestamped, Base):
    __tablename__ = "webhooks"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(200), default="")
    url: Mapped[str] = mapped_column(Text)
    # Event type filters: exact types ("job.succeeded"), prefixes ("job.*") or "*".
    events: Mapped[list[Any]] = mapped_column(default=list, server_default=text("'[]'::jsonb"))
    # The signing secret, encrypted with purpose "webhook:<id>". Never returned after it is set.
    secret_enc: Mapped[bytes] = mapped_column(LargeBinary)
    secret_hint: Mapped[str] = mapped_column(String(16), default="")  # e.g. "whsec_Ab12…" for display
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    disabled_reason: Mapped[str] = mapped_column(Text, default="")
    # Consecutive deliveries that failed after every retry; reaching the limit disables the webhook.
    failure_count: Mapped[int] = mapped_column(Integer, default=0)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_failure_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("id", "workspace_id", name="webhooks_id_ws_key"),
        Index("webhooks_ws_idx", "workspace_id"),
    )


class WebhookDelivery(Base):
    """One event sent to one webhook: every attempt updates this row (the delivery log)."""

    __tablename__ = "webhook_deliveries"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    webhook_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    # Informational links (no foreign key: events are pruned, and the payload below is self-contained).
    event_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    event_type: Mapped[str] = mapped_column(String(100))
    # The exact JSON envelope that is signed and sent (kept so a redelivery sends the same body).
    payload: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default=text("'{}'::jsonb"))
    status: Mapped[str] = mapped_column(
        String(20), default="pending"
    )  # pending|retrying|succeeded|failed|cancelled
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=1)
    response_status: Mapped[int | None] = mapped_column(Integer)
    response_body: Mapped[str] = mapped_column(Text, default="")
    error: Mapped[str] = mapped_column(Text, default="")
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    redelivery_of: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        # A delivery always belongs to a webhook of the same workspace: the composite key makes it impossible
        # (even for a workspace owner writing rows directly) to point a delivery at another workspace's hook.
        ForeignKeyConstraint(
            ["webhook_id", "workspace_id"], ["webhooks.id", "webhooks.workspace_id"], ondelete="CASCADE"
        ),
        Index("wdeliveries_hook_created_idx", "webhook_id", "created_at"),
    )


DEVPLATFORM_TABLES = ("workspace_events", "webhooks", "webhook_deliveries")
