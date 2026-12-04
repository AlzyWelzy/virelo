# SPDX-License-Identifier: AGPL-3.0-or-later
"""Creative pipeline tables: brand kits, video timeline templates and video projects.

All three are workspace data under row-level security (migration `creative_01`): members of the workspace
read them, owners/admins/members write them, viewers only read. A trigger checks that every asset a row
refers to (file columns, and every `asset_id` inside its JSON) belongs to the row's own workspace, and that a
project's brand kit and template do too, so no row can point into another workspace even through a bug in
the API.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, Text, func, text
from sqlalchemy.orm import Mapped, mapped_column

from virelo.db.models import Base, new_id


class BrandKit(Base):
    __tablename__ = "brand_kits"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(120))
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    # Palette, tone of voice, visual style, guidelines, caption style and watermark (creative.brand.BrandStyle).
    style: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default=text("'{}'::jsonb"))
    # Uploaded fonts: [{asset_id, family, role, format}] (creative.brand.FontRef).
    fonts: Mapped[list[Any]] = mapped_column(default=list, server_default=text("'[]'::jsonb"))
    logo_light_asset_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("assets.id", ondelete="SET NULL")
    )
    logo_dark_asset_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("assets.id", ondelete="SET NULL"))
    intro_asset_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("assets.id", ondelete="SET NULL"))
    outro_asset_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("assets.id", ondelete="SET NULL"))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        Index("brand_kits_ws_idx", "workspace_id", "name"),
        Index("brand_kits_one_default", "workspace_id", unique=True, postgresql_where=text("is_default")),
    )


class VideoTemplate(Base):
    __tablename__ = "video_templates"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default="")
    preset: Mapped[str] = mapped_column(String(40), default="landscape")
    timeline: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default=text("'{}'::jsonb"))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (Index("video_templates_ws_idx", "workspace_id", "name"),)


class VideoProject(Base):
    __tablename__ = "video_projects"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(200))
    timeline: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default=text("'{}'::jsonb"))
    preset: Mapped[str] = mapped_column(String(40), default="landscape")
    brand_kit_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("brand_kits.id", ondelete="SET NULL"))
    # "builtin:<key>" or a workspace template id, for reference only.
    template_ref: Mapped[str] = mapped_column(String(80), default="")
    # Optimistic concurrency: every save increments it; a save based on an older revision is refused.
    revision: Mapped[int] = mapped_column(Integer, default=1)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (Index("video_projects_ws_idx", "workspace_id", "updated_at"),)
