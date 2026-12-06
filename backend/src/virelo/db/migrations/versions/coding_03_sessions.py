# SPDX-License-Identifier: AGPL-3.0-or-later
"""Coding sessions and project environment variables (docs/CODING_SESSIONS.md).

`code_sessions`: an agent conversation working on its own branch and git worktree of a project. Members read
them; owners, admins and members create and change them. The conversation must be in the session's workspace,
and the project is tied to it by a composite foreign key.

`code_project_env`: variables for a project's commands, terminals and agents, the values encrypted by the API.
Everyone in the workspace may see the names; only those who can change the project may set or remove them.

`code_chunks.scope`: semantic search keeps the embeddings of each session's worktree apart from the project's.

Revision ID: coding_03
Revises: coding_02
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "coding_03"
down_revision = "coding_02"
branch_labels = None
depends_on = None

UUID = pg.UUID(as_uuid=True)


def upgrade() -> None:
    op.create_table(
        "code_sessions",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("workspace_id", UUID, sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("project_id", UUID, nullable=False),
        sa.Column(
            "conversation_id",
            UUID,
            sa.ForeignKey("conversations.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("branch", sa.String(200), nullable=False),
        sa.Column("base_branch", sa.String(200), nullable=False),
        sa.Column("base_commit", sa.String(64), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="active"),
        sa.Column("forked_from", UUID, sa.ForeignKey("code_sessions.id", ondelete="SET NULL")),
        sa.Column("created_by", UUID, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("archived_at", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(
            ["project_id", "workspace_id"],
            ["code_projects.id", "code_projects.workspace_id"],
            ondelete="CASCADE",
            name="code_sessions_project_ws_fkey",
        ),
        sa.CheckConstraint("status IN ('active', 'archived')", name="code_sessions_status_check"),
    )
    op.create_index("code_sessions_project_updated_idx", "code_sessions", ["project_id", "updated_at"])

    op.create_table(
        "code_project_env",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("workspace_id", UUID, sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("project_id", UUID, nullable=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("value_enc", sa.LargeBinary, nullable=False),
        sa.Column("secret", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("updated_by", UUID, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id", "workspace_id"],
            ["code_projects.id", "code_projects.workspace_id"],
            ondelete="CASCADE",
            name="code_project_env_project_ws_fkey",
        ),
        sa.UniqueConstraint("project_id", "name", name="code_project_env_project_name_key"),
    )

    op.add_column("code_chunks", sa.Column("scope", sa.String(64), nullable=False, server_default=""))
    op.drop_index("code_chunks_project_path_idx", table_name="code_chunks")
    op.create_index("code_chunks_project_scope_path_idx", "code_chunks", ["project_id", "scope", "path"])

    op.execute(RLS_SQL)
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON code_sessions, code_project_env TO virelo_app")


WRITER = "(app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin', 'member'))"

RLS_SQL = f"""
ALTER TABLE code_sessions ENABLE ROW LEVEL SECURITY;
CREATE POLICY code_sessions_read ON code_sessions FOR SELECT
  USING (app_is_admin() OR app_ws_role(workspace_id) IS NOT NULL);
CREATE POLICY code_sessions_insert ON code_sessions FOR INSERT
  WITH CHECK (
    {WRITER}
    AND EXISTS (SELECT 1 FROM conversations c WHERE c.id = code_sessions.conversation_id
                AND c.workspace_id = code_sessions.workspace_id)
  );
CREATE POLICY code_sessions_update ON code_sessions FOR UPDATE
  USING ({WRITER})
  WITH CHECK (
    {WRITER}
    AND EXISTS (SELECT 1 FROM conversations c WHERE c.id = code_sessions.conversation_id
                AND c.workspace_id = code_sessions.workspace_id)
  );
CREATE POLICY code_sessions_delete ON code_sessions FOR DELETE USING ({WRITER});

ALTER TABLE code_project_env ENABLE ROW LEVEL SECURITY;
CREATE POLICY code_project_env_read ON code_project_env FOR SELECT
  USING (app_is_admin() OR app_ws_role(workspace_id) IS NOT NULL);
CREATE POLICY code_project_env_insert ON code_project_env FOR INSERT WITH CHECK ({WRITER});
CREATE POLICY code_project_env_update ON code_project_env FOR UPDATE USING ({WRITER}) WITH CHECK ({WRITER});
CREATE POLICY code_project_env_delete ON code_project_env FOR DELETE USING ({WRITER});
"""


def downgrade() -> None:
    op.drop_index("code_chunks_project_scope_path_idx", table_name="code_chunks")
    op.drop_column("code_chunks", "scope")
    op.create_index("code_chunks_project_path_idx", "code_chunks", ["project_id", "path"])
    op.drop_table("code_project_env")
    op.drop_table("code_sessions")
