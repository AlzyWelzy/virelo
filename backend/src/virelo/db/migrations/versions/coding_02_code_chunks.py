# SPDX-License-Identifier: AGPL-3.0-or-later
"""Code index: embeddings of code projects' definitions, for semantic code search (docs/CODEBASE_INTELLIGENCE.md).

Each row is one chunk of a project file (a function, class, documentation section or a run of loose code) with
its place in the file and its embedding; the text stays in the project and is read from the sandbox when a
search needs it. The rows are derived data: any member of the workspace, viewers too, may add or remove them
when a search brings them up to date. They are never updated.

Searches are exact (no approximate vector index): a project has at most a few tens of thousands of chunks, and
an approximate index over all projects would lose results to the per-project filter.

Revision ID: coding_02
Revises: gateway_02
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql as pg

revision = "coding_02"
down_revision = "gateway_02"
branch_labels = None
depends_on = None

UUID = pg.UUID(as_uuid=True)


def upgrade() -> None:
    op.create_table(
        "code_chunks",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column("workspace_id", UUID, sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("project_id", UUID, nullable=False),
        sa.Column("path", sa.Text, nullable=False),
        sa.Column("file_sha", sa.String(64), nullable=False),
        sa.Column("start_line", sa.Integer, nullable=False),
        sa.Column("end_line", sa.Integer, nullable=False),
        sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("name", sa.Text, nullable=False),
        # NULL for the one marker row of a file that has nothing to embed, so it is not asked for again.
        sa.Column("embedding", Vector(1024)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id", "workspace_id"],
            ["code_projects.id", "code_projects.workspace_id"],
            ondelete="CASCADE",
            name="code_chunks_project_ws_fkey",
        ),
    )
    op.create_index("code_chunks_project_path_idx", "code_chunks", ["project_id", "path"])
    op.execute(RLS_SQL)
    op.execute("GRANT SELECT, INSERT, DELETE ON code_chunks TO virelo_app")
    op.execute("REVOKE UPDATE ON code_chunks FROM virelo_app")  # the default privileges include it


RLS_SQL = """
ALTER TABLE code_chunks ENABLE ROW LEVEL SECURITY;
CREATE POLICY code_chunks_read ON code_chunks FOR SELECT
  USING (app_is_admin() OR app_ws_role(workspace_id) IS NOT NULL);
CREATE POLICY code_chunks_insert ON code_chunks FOR INSERT
  WITH CHECK (app_is_admin() OR app_ws_role(workspace_id) IS NOT NULL);
CREATE POLICY code_chunks_delete ON code_chunks FOR DELETE
  USING (app_is_admin() OR app_ws_role(workspace_id) IS NOT NULL);
"""


def downgrade() -> None:
    op.drop_table("code_chunks")
