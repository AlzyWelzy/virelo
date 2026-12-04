# SPDX-License-Identifier: AGPL-3.0-or-later
"""Coding platform: code projects, conversation-project links and encrypted git credentials.

Revision ID: coding_01
Revises: 0003
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "coding_01"
down_revision = "admin_01"
branch_labels = None
depends_on = None

UUID = pg.UUID(as_uuid=True)
JSONB = pg.JSONB


def upgrade() -> None:
    op.create_table(
        "code_projects",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("workspace_id", UUID, sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("description", sa.Text, nullable=False),
        sa.Column("source", JSONB, server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("error", sa.Text, nullable=False),
        sa.Column("default_branch", sa.String(200), nullable=False),
        sa.Column("github_repo", sa.String(200), nullable=False),
        sa.Column("settings", JSONB, server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("created_by", UUID, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("id", "workspace_id", name="code_projects_id_ws_key"),
    )
    op.create_index("code_projects_ws_created_idx", "code_projects", ["workspace_id", "created_at"])

    op.create_table(
        "code_conversation_projects",
        sa.Column(
            "conversation_id",
            UUID,
            sa.ForeignKey("conversations.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("workspace_id", UUID, sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("project_id", UUID, nullable=False),
        sa.Column("created_by", UUID, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id", "workspace_id"],
            ["code_projects.id", "code_projects.workspace_id"],
            ondelete="CASCADE",
            name="code_conv_project_ws_fkey",
        ),
    )
    op.create_index("code_conv_project_idx", "code_conversation_projects", ["project_id"])

    op.create_table(
        "git_credentials",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("user_id", UUID, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("provider", sa.String(20), nullable=False),
        sa.Column("login", sa.String(200), nullable=False),
        sa.Column("token_enc", sa.LargeBinary, nullable=False),
        sa.Column("token_hint", sa.String(20), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("user_id", "provider", name="git_credentials_user_provider_key"),
    )

    op.execute(RLS_SQL)
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON code_projects, code_conversation_projects, git_credentials "
        "TO virelo_app"
    )


RLS_SQL = """
-- Projects: members read; owners/admins/members write. Viewers are read-only.
ALTER TABLE code_projects ENABLE ROW LEVEL SECURITY;
CREATE POLICY code_projects_read ON code_projects FOR SELECT
  USING (app_is_admin() OR app_ws_role(workspace_id) IS NOT NULL);
CREATE POLICY code_projects_insert ON code_projects FOR INSERT
  WITH CHECK (app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin', 'member'));
CREATE POLICY code_projects_update ON code_projects FOR UPDATE
  USING (app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin', 'member'))
  WITH CHECK (app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin', 'member'));
CREATE POLICY code_projects_delete ON code_projects FOR DELETE
  USING (app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin', 'member'));

-- Conversation links: the conversation must be in the link's workspace (the project is tied to it by a
-- composite foreign key), so a link can never join a conversation to another workspace's project.
ALTER TABLE code_conversation_projects ENABLE ROW LEVEL SECURITY;
CREATE POLICY code_conv_read ON code_conversation_projects FOR SELECT
  USING (app_is_admin() OR app_ws_role(workspace_id) IS NOT NULL);
CREATE POLICY code_conv_insert ON code_conversation_projects FOR INSERT
  WITH CHECK (
    (app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin', 'member'))
    AND EXISTS (SELECT 1 FROM conversations c WHERE c.id = code_conversation_projects.conversation_id
                AND c.workspace_id = code_conversation_projects.workspace_id)
  );
CREATE POLICY code_conv_update ON code_conversation_projects FOR UPDATE
  USING (app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin', 'member'))
  WITH CHECK (
    (app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin', 'member'))
    AND EXISTS (SELECT 1 FROM conversations c WHERE c.id = code_conversation_projects.conversation_id
                AND c.workspace_id = code_conversation_projects.workspace_id)
  );
CREATE POLICY code_conv_delete ON code_conversation_projects FOR DELETE
  USING (app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin', 'member'));

-- Git credentials belong to one user. System jobs (admin context) read them to clone or push for that user.
ALTER TABLE git_credentials ENABLE ROW LEVEL SECURITY;
CREATE POLICY git_credentials_own ON git_credentials FOR ALL
  USING (app_is_admin() OR user_id = app_user_id())
  WITH CHECK (app_is_admin() OR user_id = app_user_id());
"""


def downgrade() -> None:
    op.drop_table("code_conversation_projects")
    op.drop_table("code_projects")
    op.drop_table("git_credentials")
