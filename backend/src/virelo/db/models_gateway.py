# SPDX-License-Identifier: AGPL-3.0-or-later
"""Model gateway tables (migration gateway_01): model aliases and the per-request log (metadata only)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, SmallInteger, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from virelo.db.models import Base, new_id

__all__ = ["GatewayRequest", "ModelAlias"]


class ModelAlias(Base):
    """A stable model name clients use (virelo-coder, ...) and the model that currently serves it."""

    __tablename__ = "model_aliases"
    alias: Mapped[str] = mapped_column(String(64), primary_key=True)
    upstream: Mapped[str] = mapped_column(String(20))  # llm | coder | embed | rerank
    served_model: Mapped[str] = mapped_column(String(200))  # the name the upstream server knows it by
    model_id: Mapped[str | None] = mapped_column(String(120), ForeignKey("ai_models.id", ondelete="SET NULL"))
    description: Mapped[str] = mapped_column(String(300), default="")
    # Request defaults applied when the client does not set them, e.g. {"reasoning_effort": "low"}.
    defaults: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default=text("'{}'::jsonb"))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    sort: Mapped[int] = mapped_column(Integer, default=100)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class GatewayRequest(Base):
    """One gateway request: who, which model, how long, how many tokens, the outcome. No content."""

    __tablename__ = "gateway_requests"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    key_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("api_keys.id", ondelete="SET NULL"))
    protocol: Mapped[str] = mapped_column(String(30))
    alias: Mapped[str] = mapped_column(String(64), default="")
    served_model: Mapped[str] = mapped_column(String(200), default="")
    priority: Mapped[int] = mapped_column(SmallInteger, default=1)
    stream: Mapped[bool] = mapped_column(Boolean, default=False)
    status_code: Mapped[int] = mapped_column(SmallInteger)
    error: Mapped[str] = mapped_column(String(500), default="")
    queue_ms: Mapped[int | None] = mapped_column(Integer)
    ttft_ms: Mapped[int | None] = mapped_column(Integer)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer)
    completion_tokens: Mapped[int | None] = mapped_column(Integer)
    tool_calls: Mapped[int | None] = mapped_column(SmallInteger)
    client: Mapped[str] = mapped_column(String(120), default="")
    trace_id: Mapped[str] = mapped_column(String(64), default="")
    session_id: Mapped[str] = mapped_column(String(80), default="")
