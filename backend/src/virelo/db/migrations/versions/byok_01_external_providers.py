# SPDX-License-Identifier: AGPL-3.0-or-later
"""Bring-your-own-key external AI providers: providers, their models, workspace defaults, per-conversation
choices and users' acknowledgements (docs/EXTERNAL_PROVIDERS.md).

Row-level security: every member reads a workspace's providers and models (to pick one); only owners and
admins change them; members choose a conversation's model; viewers change nothing. Cross-workspace references
are impossible: every reference is a composite foreign key that includes the workspace.

Revision ID: byok_01
Revises: hub_01
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "byok_01"
down_revision = "hub_01"
branch_labels = None
depends_on = None

UUID = pg.UUID(as_uuid=True)
JSONB = pg.JSONB


def _ws_fk() -> sa.Column:
    return sa.Column("workspace_id", UUID, sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False)


def _user_fk(name: str) -> sa.Column:
    return sa.Column(name, UUID, sa.ForeignKey("users.id", ondelete="SET NULL"))


def _now(name: str = "created_at") -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def _str(name: str, n: int, default: str = "") -> sa.Column:
    return sa.Column(name, sa.String(n), server_default=default, nullable=False)


KINDS = "'openai_compatible', 'openai', 'anthropic', 'google', 'mistral', 'openrouter'"


def upgrade() -> None:
    op.create_table(
        "ext_ai_providers",
        sa.Column("id", UUID, primary_key=True),
        _ws_fk(),
        sa.Column("kind", sa.String(30), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        _str("base_url", 500),
        sa.Column("key_enc", sa.LargeBinary),
        _str("key_hint", 12),
        sa.Column("enabled", sa.Boolean, server_default=sa.true(), nullable=False),
        _str("status", 20, "untested"),
        sa.Column("last_error", sa.Text, server_default="", nullable=False),
        sa.Column("last_tested_at", sa.DateTime(timezone=True)),
        sa.Column("available_models", JSONB, server_default=sa.text("'[]'::jsonb"), nullable=False),
        _user_fk("created_by"),
        _now(),
        _now("updated_at"),
        sa.UniqueConstraint("workspace_id", "name", name="ext_ai_providers_ws_name_key"),
        sa.UniqueConstraint("id", "workspace_id", name="ext_ai_providers_id_ws_key"),
        sa.CheckConstraint(f"kind IN ({KINDS})", name="ext_ai_providers_kind_check"),
        sa.CheckConstraint(
            "status IN ('untested', 'testing', 'ok', 'failed')", name="ext_ai_providers_status_check"
        ),
        # A custom base URL only for OpenAI-compatible servers; the fixed providers' SDKs know their endpoint.
        sa.CheckConstraint(
            "(kind = 'openai_compatible') = (base_url <> '')", name="ext_ai_providers_base_url_check"
        ),
    )
    op.create_table(
        "ext_ai_models",
        sa.Column("id", UUID, primary_key=True),
        _ws_fk(),
        sa.Column("provider_id", UUID, nullable=False),
        sa.Column("model", sa.String(200), nullable=False),
        _str("label", 200),
        sa.Column("enabled", sa.Boolean, server_default=sa.true(), nullable=False),
        _user_fk("created_by"),
        _now(),
        sa.ForeignKeyConstraint(
            ["provider_id", "workspace_id"],
            ["ext_ai_providers.id", "ext_ai_providers.workspace_id"],
            ondelete="CASCADE",
            name="ext_ai_models_provider_fkey",
        ),
        sa.UniqueConstraint("provider_id", "model", name="ext_ai_models_provider_model_key"),
        sa.UniqueConstraint("id", "workspace_id", name="ext_ai_models_id_ws_key"),
        sa.CheckConstraint("model <> ''", name="ext_ai_models_model_check"),
    )
    op.create_table(
        "ext_ai_workspace_settings",
        sa.Column("workspace_id", UUID, sa.ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("default_model_id", UUID),
        _user_fk("updated_by"),
        _now("updated_at"),
    )
    # (id, workspace_id) is trivially unique (id is the key); the index lets the conversation-model table
    # reference a conversation together with its workspace.
    op.execute("CREATE UNIQUE INDEX conversations_id_ws_key ON conversations (id, workspace_id)")
    op.create_table(
        "ext_ai_conversation_models",
        sa.Column("conversation_id", UUID, primary_key=True),
        _ws_fk(),
        sa.Column("model_id", UUID),
        _user_fk("updated_by"),
        _now("updated_at"),
        sa.ForeignKeyConstraint(
            ["conversation_id", "workspace_id"],
            ["conversations.id", "conversations.workspace_id"],
            ondelete="CASCADE",
            name="ext_ai_conv_models_conversation_fkey",
        ),
    )
    # A deleted model clears only the model column (the workspace column stays): PostgreSQL 15+ column lists.
    op.execute(
        "ALTER TABLE ext_ai_workspace_settings ADD CONSTRAINT ext_ai_ws_settings_model_fkey "
        "FOREIGN KEY (default_model_id, workspace_id) REFERENCES ext_ai_models (id, workspace_id) "
        "ON DELETE SET NULL (default_model_id)"
    )
    op.execute(
        "ALTER TABLE ext_ai_conversation_models ADD CONSTRAINT ext_ai_conv_models_model_fkey "
        "FOREIGN KEY (model_id, workspace_id) REFERENCES ext_ai_models (id, workspace_id) "
        "ON DELETE SET NULL (model_id)"
    )
    op.create_table(
        "ext_ai_acknowledgements",
        sa.Column("user_id", UUID, sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        _now("acknowledged_at"),
    )
    op.create_index("ext_ai_models_ws_idx", "ext_ai_models", ["workspace_id"])
    op.create_index("ext_ai_conv_models_ws_idx", "ext_ai_conversation_models", ["workspace_id"])
    op.execute(RLS_SQL)
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON ext_ai_providers, ext_ai_models, ext_ai_workspace_settings, "
        "ext_ai_conversation_models, ext_ai_acknowledgements TO virelo_app"
    )


MANAGERS = "('owner', 'admin')"
WRITERS = "('owner', 'admin', 'member')"

RLS_SQL = (
    "".join(
        f"""
-- {_t}: every member reads (to pick a model); only owners and admins change it. Viewers and members are read-only.
ALTER TABLE {_t} ENABLE ROW LEVEL SECURITY;
CREATE POLICY {_t}_read ON {_t} FOR SELECT USING (app_is_admin() OR app_ws_role(workspace_id) IS NOT NULL);
CREATE POLICY {_t}_insert ON {_t} FOR INSERT
  WITH CHECK (app_is_admin() OR app_ws_role(workspace_id) IN {MANAGERS});
CREATE POLICY {_t}_update ON {_t} FOR UPDATE
  USING (app_is_admin() OR app_ws_role(workspace_id) IN {MANAGERS})
  WITH CHECK (app_is_admin() OR app_ws_role(workspace_id) IN {MANAGERS});
CREATE POLICY {_t}_delete ON {_t} FOR DELETE
  USING (app_is_admin() OR app_ws_role(workspace_id) IN {MANAGERS});
"""
        for _t in ("ext_ai_providers", "ext_ai_models", "ext_ai_workspace_settings")
    )
    + f"""
-- A conversation's model: members read; owners, admins and members choose (as themselves). Viewers read only.
ALTER TABLE ext_ai_conversation_models ENABLE ROW LEVEL SECURITY;
CREATE POLICY ext_ai_conversation_models_read ON ext_ai_conversation_models FOR SELECT
  USING (app_is_admin() OR app_ws_role(workspace_id) IS NOT NULL);
CREATE POLICY ext_ai_conversation_models_insert ON ext_ai_conversation_models FOR INSERT
  WITH CHECK (app_is_admin() OR (app_ws_role(workspace_id) IN {WRITERS} AND updated_by = app_user_id()));
CREATE POLICY ext_ai_conversation_models_update ON ext_ai_conversation_models FOR UPDATE
  USING (app_is_admin() OR app_ws_role(workspace_id) IN {WRITERS})
  WITH CHECK (app_is_admin() OR (app_ws_role(workspace_id) IN {WRITERS} AND updated_by = app_user_id()));
CREATE POLICY ext_ai_conversation_models_delete ON ext_ai_conversation_models FOR DELETE
  USING (app_is_admin() OR app_ws_role(workspace_id) IN {WRITERS});

-- Acknowledgements: each user sees and records only their own.
ALTER TABLE ext_ai_acknowledgements ENABLE ROW LEVEL SECURITY;
CREATE POLICY ext_ai_acknowledgements_own ON ext_ai_acknowledgements FOR ALL
  USING (app_is_admin() OR user_id = app_user_id())
  WITH CHECK (app_is_admin() OR user_id = app_user_id());
"""
)


def downgrade() -> None:
    op.drop_table("ext_ai_acknowledgements")
    op.drop_table("ext_ai_conversation_models")
    op.execute("DROP INDEX IF EXISTS conversations_id_ws_key")
    op.drop_table("ext_ai_workspace_settings")
    op.drop_table("ext_ai_models")
    op.drop_table("ext_ai_providers")
