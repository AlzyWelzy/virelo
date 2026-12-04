# SPDX-License-Identifier: AGPL-3.0-or-later
"""Social media: connected accounts, encrypted credentials, posts, per-account targets, workspace settings.

Revision ID: social_01
Revises: creative_01
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "social_01"
down_revision = "creative_01"
branch_labels = None
depends_on = None

UUID = pg.UUID(as_uuid=True)
JSONB = pg.JSONB


def _ws_fk() -> sa.Column:
    return sa.Column("workspace_id", UUID, sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False)


def _user_fk(name: str = "created_by") -> sa.Column:
    return sa.Column(name, UUID, sa.ForeignKey("users.id", ondelete="SET NULL"))


def _now(name: str = "created_at") -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def _json(name: str, default: str = "'{}'::jsonb") -> sa.Column:
    return sa.Column(name, JSONB, server_default=sa.text(default), nullable=False)


def _str(name: str, n: int, default: str = "") -> sa.Column:
    return sa.Column(name, sa.String(n), nullable=False, server_default=default)


def _text(name: str) -> sa.Column:
    return sa.Column(name, sa.Text, nullable=False, server_default="")


def _parent_fk(name: str, column: str, parent: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        [column, "workspace_id"], [f"{parent}.id", f"{parent}.workspace_id"], name=name, ondelete="CASCADE"
    )


def upgrade() -> None:
    op.create_table(
        "social_accounts",
        sa.Column("id", UUID, primary_key=True),
        _ws_fk(),
        sa.Column("platform", sa.String(20), nullable=False),
        _str("instance_url", 300),
        sa.Column("external_id", sa.String(200), nullable=False),
        _str("handle", 300),
        _str("display_name", 300),
        _text("avatar_url"),
        _text("profile_url"),
        _str("status", 20, "active"),
        _text("last_error"),
        _json("policy"),
        _json("meta"),
        _user_fk(),
        _now(),
        _now("updated_at"),
        sa.UniqueConstraint(
            "workspace_id", "platform", "instance_url", "external_id", name="social_accounts_identity_uniq"
        ),
        sa.UniqueConstraint("id", "workspace_id", name="social_accounts_id_ws_uniq"),
        sa.CheckConstraint(
            "platform IN ('mastodon', 'bluesky', 'linkedin', 'x', 'facebook', 'instagram', 'youtube', 'tiktok')",
            name="social_accounts_platform_ck",
        ),
        sa.CheckConstraint(
            "status IN ('active', 'needs_reauth', 'disabled')", name="social_accounts_status_ck"
        ),
    )
    op.create_index("social_accounts_ws_idx", "social_accounts", ["workspace_id"])

    op.create_table(
        "social_credentials",
        sa.Column(
            "account_id", UUID, sa.ForeignKey("social_accounts.id", ondelete="CASCADE"), primary_key=True
        ),
        _ws_fk(),
        sa.Column("secret_enc", sa.LargeBinary, nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.Column("refreshed_at", sa.DateTime(timezone=True)),
        _now("updated_at"),
        _parent_fk("social_credentials_account_ws_fk", "account_id", "social_accounts"),
    )
    op.create_index("social_credentials_expiry_idx", "social_credentials", ["expires_at"])

    op.create_table(
        "social_posts",
        sa.Column("id", UUID, primary_key=True),
        _ws_fk(),
        _text("body"),
        _json("hashtags", "'[]'::jsonb"),
        _text("link_url"),
        _json("media", "'[]'::jsonb"),
        _str("status", 20, "draft"),
        sa.Column("scheduled_at", sa.DateTime(timezone=True)),
        sa.Column("dry_run", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("version", sa.Integer, nullable=False, server_default="1"),
        _str("workflow_id", 200),
        sa.Column("via_api", sa.Boolean, nullable=False, server_default=sa.false()),
        _user_fk("submitted_by"),
        sa.Column("submitted_at", sa.DateTime(timezone=True)),
        _user_fk("reviewed_by"),
        sa.Column("reviewed_at", sa.DateTime(timezone=True)),
        _text("review_comment"),
        _text("error"),
        sa.Column("published_at", sa.DateTime(timezone=True)),
        _user_fk(),
        _now(),
        _now("updated_at"),
        sa.UniqueConstraint("id", "workspace_id", name="social_posts_id_ws_uniq"),
        sa.CheckConstraint(
            "status IN ('draft', 'pending_approval', 'scheduled', 'publishing', 'published', 'failed')",
            name="social_posts_status_ck",
        ),
    )
    op.create_index("social_posts_ws_sched_idx", "social_posts", ["workspace_id", "scheduled_at"])
    op.create_index("social_posts_ws_status_idx", "social_posts", ["workspace_id", "status"])

    op.create_table(
        "social_post_targets",
        sa.Column("id", UUID, primary_key=True),
        _ws_fk(),
        sa.Column("post_id", UUID, sa.ForeignKey("social_posts.id", ondelete="CASCADE"), nullable=False),
        sa.Column(
            "account_id", UUID, sa.ForeignKey("social_accounts.id", ondelete="CASCADE"), nullable=False
        ),
        _text("text"),
        _str("status", 20, "pending"),
        sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
        _str("external_id", 300),
        _text("url"),
        _text("error"),
        _json("result"),
        sa.Column("published_at", sa.DateTime(timezone=True)),
        _json("metrics"),
        sa.Column("metrics_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("post_id", "account_id", name="social_post_targets_uniq"),
        _parent_fk("social_targets_post_ws_fk", "post_id", "social_posts"),
        _parent_fk("social_targets_account_ws_fk", "account_id", "social_accounts"),
        sa.CheckConstraint(
            "status IN ('pending', 'publishing', 'published', 'failed', 'skipped')",
            name="social_targets_status_ck",
        ),
    )
    op.create_index("social_targets_account_pub_idx", "social_post_targets", ["account_id", "published_at"])

    op.create_table(
        "social_settings",
        sa.Column("workspace_id", UUID, sa.ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("require_approval", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("paused", sa.Boolean, nullable=False, server_default=sa.false()),
        _user_fk("paused_by"),
        sa.Column("paused_at", sa.DateTime(timezone=True)),
        sa.Column("default_dry_run", sa.Boolean, nullable=False, server_default=sa.false()),
        _text("brand_voice"),
        _user_fk("updated_by"),
        _now("updated_at"),
    )

    op.execute(RLS_SQL)
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON social_accounts, social_credentials, social_posts, "
        "social_post_targets, social_settings TO virelo_app"
    )


_MANAGERS = "('owner', 'admin')"
_WRITERS = "('owner', 'admin', 'member')"
_READ = "app_is_admin() OR app_ws_role(workspace_id) IS NOT NULL"
_MANAGE = f"app_is_admin() OR app_ws_role(workspace_id) IN {_MANAGERS}"
_SYSTEM = "app_is_admin()"

# A person may only leave a post in draft, pending approval or scheduled; and a member may only schedule
# directly when the workspace does not require approval. Publishing outcomes are the system's alone.
_POST_WRITE = f"""app_is_admin() OR (
  status IN ('draft', 'pending_approval', 'scheduled') AND (
    app_ws_role(workspace_id) IN {_MANAGERS}
    OR (app_ws_role(workspace_id) = 'member'
        AND (status <> 'scheduled' OR NOT social_requires_approval(workspace_id)))))"""
# Which existing rows a writer may update or delete: any, except a post that is being published right now.
# (The resulting row is then checked by _POST_WRITE, so a person can never produce a publishing outcome.)
_POST_TOUCH = f"app_is_admin() OR (app_ws_role(workspace_id) IN {_WRITERS} AND status <> 'publishing')"
# Targets: writers compose them; only the system records outcomes.
_TARGET_WRITE = f"app_is_admin() OR (app_ws_role(workspace_id) IN {_WRITERS} AND status = 'pending')"


def _policies(
    table: str, *, insert: str, update: str, delete: str, read: str = _READ, update_using: str | None = None
) -> str:
    return f"""
ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
CREATE POLICY {table}_read ON {table} FOR SELECT USING ({read});
CREATE POLICY {table}_insert ON {table} FOR INSERT WITH CHECK ({insert});
CREATE POLICY {table}_update ON {table} FOR UPDATE USING ({update_using or update}) WITH CHECK ({update});
CREATE POLICY {table}_delete ON {table} FOR DELETE USING ({delete});
"""


RLS_SQL = (
    """
-- SECURITY DEFINER so the post policies can read the setting whatever the caller may see.
CREATE OR REPLACE FUNCTION social_requires_approval(ws uuid) RETURNS boolean LANGUAGE sql STABLE
  SECURITY DEFINER SET search_path = public AS
  $$ SELECT coalesce((SELECT require_approval FROM social_settings WHERE workspace_id = ws), false) $$;
REVOKE ALL ON FUNCTION social_requires_approval(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION social_requires_approval(uuid) TO virelo_app;
"""
    + _policies("social_accounts", insert=_MANAGE, update=_MANAGE, delete=_MANAGE)
    + _policies("social_credentials", read=_SYSTEM, insert=_SYSTEM, update=_SYSTEM, delete=_SYSTEM)
    + _policies(
        "social_posts", insert=_POST_WRITE, update=_POST_WRITE, update_using=_POST_TOUCH, delete=_POST_TOUCH
    )
    # Updating a target: the existing row must still be pending (USING) and stay pending (WITH CHECK).
    + _policies("social_post_targets", insert=_TARGET_WRITE, update=_TARGET_WRITE, delete=_TARGET_WRITE)
    + _policies("social_settings", insert=_MANAGE, update=_MANAGE, delete=_SYSTEM)
)


def downgrade() -> None:
    for t in (
        "social_settings",
        "social_post_targets",
        "social_posts",
        "social_credentials",
        "social_accounts",
    ):
        op.drop_table(t)
    op.execute("DROP FUNCTION IF EXISTS social_requires_approval(uuid)")
