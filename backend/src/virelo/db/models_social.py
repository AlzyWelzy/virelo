# SPDX-License-Identifier: AGPL-3.0-or-later
"""Social media tables: connected accounts, their encrypted credentials, posts, per-account targets and the
per-workspace publishing settings (approvals, kill switch, brand voice).

Row-level security (migration social_01):
- accounts: members read; owners/admins connect, change and disconnect; the system updates status.
- credentials: only the system (administrator database context) can read or write them. Tokens never
  reach a user's database session, and they are encrypted (virelo.security.crypto) on top of that.
- posts and targets: members read; owners/admins/members write, but only into the states a person may set
  (draft, pending approval, scheduled). Publishing results are written by the system alone, and a member
  cannot schedule a post themselves while the workspace requires approval.
- settings: members read; owners/admins change them.
Children reference their parent through composite (id, workspace_id) foreign keys, so no row can point into
another workspace.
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
)
from sqlalchemy import text as sql_text
from sqlalchemy.orm import Mapped, mapped_column

from virelo.db.models import Base, Timestamped, new_id

POST_STATUSES = ("draft", "pending_approval", "scheduled", "publishing", "published", "failed")
# What a person (not the system) may put a post into.
USER_POST_STATUSES = ("draft", "pending_approval", "scheduled")
TARGET_STATUSES = ("pending", "publishing", "published", "failed", "skipped")
ACCOUNT_STATUSES = ("active", "needs_reauth", "disabled")


class SocialAccount(Timestamped, Base):
    """A social media account (or a Facebook Page / Instagram business account) connected to a workspace."""

    __tablename__ = "social_accounts"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    platform: Mapped[str] = mapped_column(String(20))
    # Mastodon instance or Bluesky PDS base URL; "" for single-host platforms.
    instance_url: Mapped[str] = mapped_column(String(300), default="")
    external_id: Mapped[str] = mapped_column(String(200))
    handle: Mapped[str] = mapped_column(String(300), default="")
    display_name: Mapped[str] = mapped_column(String(300), default="")
    avatar_url: Mapped[str] = mapped_column(Text, default="")
    profile_url: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="active")
    last_error: Mapped[str] = mapped_column(Text, default="")
    # Account-level publishing policy: max_per_day, min_gap_minutes, autonomous (see social/service.py).
    policy: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default=sql_text("'{}'::jsonb"))
    # Platform details that are not secret (character limit of the instance, page id, author URN, ...).
    meta: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default=sql_text("'{}'::jsonb"))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint(
            "workspace_id", "platform", "instance_url", "external_id", name="social_accounts_identity_uniq"
        ),
        UniqueConstraint("id", "workspace_id", name="social_accounts_id_ws_uniq"),
        Index("social_accounts_ws_idx", "workspace_id"),
    )


class SocialCredential(Base):
    """Encrypted tokens of one account (purpose `social-account:<id>`). System access only."""

    __tablename__ = "social_credentials"
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("social_accounts.id", ondelete="CASCADE"), primary_key=True
    )
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    secret_enc: Mapped[bytes] = mapped_column(LargeBinary)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    refreshed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        ForeignKeyConstraint(
            ["account_id", "workspace_id"],
            ["social_accounts.id", "social_accounts.workspace_id"],
            ondelete="CASCADE",
            name="social_credentials_account_ws_fk",
        ),
        Index("social_credentials_expiry_idx", "expires_at"),
    )


class SocialPost(Base):
    __tablename__ = "social_posts"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    body: Mapped[str] = mapped_column(Text, default="")
    hashtags: Mapped[list[Any]] = mapped_column(default=list, server_default=sql_text("'[]'::jsonb"))
    link_url: Mapped[str] = mapped_column(Text, default="")
    # [{asset_id, alt}] in order; assets are checked to belong to the workspace when attached.
    media: Mapped[list[Any]] = mapped_column(default=list, server_default=sql_text("'[]'::jsonb"))
    status: Mapped[str] = mapped_column(String(20), default="draft")
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dry_run: Mapped[bool] = mapped_column(Boolean, default=False)
    # Bumped on every change that the scheduler must notice (time, status).
    version: Mapped[int] = mapped_column(Integer, default=1)
    workflow_id: Mapped[str] = mapped_column(String(200), default="")
    # True when it came from an API key (automations, agents, scripts) rather than a person in the web app.
    via_api: Mapped[bool] = mapped_column(Boolean, default=False)
    submitted_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_comment: Mapped[str] = mapped_column(Text, default="")
    error: Mapped[str] = mapped_column(Text, default="")
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("id", "workspace_id", name="social_posts_id_ws_uniq"),
        Index("social_posts_ws_sched_idx", "workspace_id", "scheduled_at"),
        Index("social_posts_ws_status_idx", "workspace_id", "status"),
    )


class SocialPostTarget(Base):
    """One account a post goes to: its own text (optional), outcome, published URL and engagement."""

    __tablename__ = "social_post_targets"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    post_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("social_posts.id", ondelete="CASCADE"))
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("social_accounts.id", ondelete="CASCADE"))
    # Per-platform variant; "" = use the post body.
    text: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    external_id: Mapped[str] = mapped_column(String(300), default="")
    url: Mapped[str] = mapped_column(Text, default="")
    error: Mapped[str] = mapped_column(Text, default="")
    # What a dry run would have sent (or what was sent), without media bytes.
    result: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default=sql_text("'{}'::jsonb"))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    metrics: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default=sql_text("'{}'::jsonb"))
    metrics_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint("post_id", "account_id", name="social_post_targets_uniq"),
        ForeignKeyConstraint(
            ["post_id", "workspace_id"],
            ["social_posts.id", "social_posts.workspace_id"],
            ondelete="CASCADE",
            name="social_targets_post_ws_fk",
        ),
        ForeignKeyConstraint(
            ["account_id", "workspace_id"],
            ["social_accounts.id", "social_accounts.workspace_id"],
            ondelete="CASCADE",
            name="social_targets_account_ws_fk",
        ),
        Index("social_targets_account_pub_idx", "account_id", "published_at"),
    )


class SocialSettings(Base):
    __tablename__ = "social_settings"
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    require_approval: Mapped[bool] = mapped_column(Boolean, default=False)
    # Kill switch: while paused nothing is published from this workspace.
    paused: Mapped[bool] = mapped_column(Boolean, default=False)
    paused_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    paused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    default_dry_run: Mapped[bool] = mapped_column(Boolean, default=False)
    brand_voice: Mapped[str] = mapped_column(Text, default="")
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


SOCIAL_TABLES = (
    "social_accounts",
    "social_credentials",
    "social_posts",
    "social_post_targets",
    "social_settings",
)
