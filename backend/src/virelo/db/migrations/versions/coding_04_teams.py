# SPDX-License-Identifier: AGPL-3.0-or-later
"""Coding teams: several agents working on one goal, each on its own task (docs/CODING_TEAMS.md).

`code_teams`: a goal for a project, the integration branch the tasks are merged into, and the state of the run.
`code_team_tasks`: one agent's task: its role, instructions, the files it owns, the tasks it waits for, its
coding session, review and merge state.

Members read both; owners, admins and members create and change them (the run itself works as the person who
started the team). A task belongs to a team of the same workspace; a team to a project of the same workspace.

Revision ID: coding_04
Revises: coding_03
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "coding_04"
down_revision = "coding_03"
branch_labels = None
depends_on = None

UUID = pg.UUID(as_uuid=True)
JSONB = pg.JSONB

TEAM_STATUSES = ("planning", "planned", "running", "needs_attention", "done", "failed", "cancelled")
TASK_STATUSES = (
    "pending", "running", "reviewing", "approved", "merging", "merged", "blocked", "failed", "cancelled",
)  # fmt: skip


def _in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


def upgrade() -> None:
    op.create_table(
        "code_teams",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("workspace_id", UUID, sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("project_id", UUID, nullable=False),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("goal", sa.Text, nullable=False),
        sa.Column("base_branch", sa.String(200), nullable=False),
        sa.Column("branch", sa.String(200), nullable=False),
        sa.Column("base_commit", sa.String(64), nullable=False, server_default=""),
        sa.Column("status", sa.String(20), nullable=False, server_default="planning"),
        sa.Column("max_parallel", sa.Integer, nullable=False, server_default="2"),
        sa.Column("review", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("qa_command", sa.Text, nullable=False, server_default=""),
        sa.Column("integration_session_id", UUID),  # composite key to code_sessions below
        sa.Column("job_id", UUID),
        sa.Column("warnings", JSONB, nullable=False, server_default="[]"),
        sa.Column("qa", JSONB, nullable=False, server_default="{}"),
        sa.Column("note", sa.Text, nullable=False, server_default=""),
        sa.Column("error", sa.Text, nullable=False, server_default=""),
        sa.Column("created_by", UUID, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(
            ["project_id", "workspace_id"],
            ["code_projects.id", "code_projects.workspace_id"],
            ondelete="CASCADE",
            name="code_teams_project_ws_fkey",
        ),
        sa.UniqueConstraint("id", "workspace_id", name="code_teams_id_ws_key"),
        sa.CheckConstraint(f"status IN ({_in(TEAM_STATUSES)})", name="code_teams_status_check"),
        sa.CheckConstraint("max_parallel BETWEEN 1 AND 4", name="code_teams_parallel_check"),
    )
    op.create_index("code_teams_project_updated_idx", "code_teams", ["project_id", "updated_at"])

    op.create_table(
        "code_team_tasks",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("workspace_id", UUID, sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("team_id", UUID, nullable=False),
        sa.Column("position", sa.Integer, nullable=False),
        sa.Column("key", sa.String(40), nullable=False),
        sa.Column("role", sa.String(40), nullable=False),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("instructions", sa.Text, nullable=False),
        sa.Column("acceptance", sa.Text, nullable=False, server_default=""),
        sa.Column("owns", JSONB, nullable=False, server_default="[]"),
        sa.Column("depends_on", JSONB, nullable=False, server_default="[]"),
        sa.Column("status", sa.String(20), nullable=False, server_default="pending"),
        sa.Column("session_id", UUID),  # composite key to code_sessions below
        sa.Column("run_id", UUID),
        sa.Column("rounds", sa.Integer, nullable=False, server_default="0"),
        sa.Column("retries", sa.Integer, nullable=False, server_default="0"),
        sa.Column("changed", JSONB, nullable=False, server_default="[]"),
        sa.Column("violations", JSONB, nullable=False, server_default="[]"),
        sa.Column("review", JSONB, nullable=False, server_default="{}"),
        sa.Column("result", sa.Text, nullable=False, server_default=""),
        sa.Column("merged_commit", sa.String(64), nullable=False, server_default=""),
        sa.Column("error", sa.Text, nullable=False, server_default=""),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(
            ["team_id", "workspace_id"],
            ["code_teams.id", "code_teams.workspace_id"],
            ondelete="CASCADE",
            name="code_team_tasks_team_ws_fkey",
        ),
        sa.UniqueConstraint("team_id", "key", name="code_team_tasks_team_key_key"),
        sa.CheckConstraint(f"status IN ({_in(TASK_STATUSES)})", name="code_team_tasks_status_check"),
    )
    op.create_index("code_team_tasks_team_idx", "code_team_tasks", ["team_id", "position"])

    # A team's sessions are sessions of its own workspace. Deleting a session clears the reference only.
    op.create_unique_constraint("code_sessions_id_ws_key", "code_sessions", ["id", "workspace_id"])
    op.execute(
        "ALTER TABLE code_teams ADD CONSTRAINT code_teams_integration_session_fkey "
        "FOREIGN KEY (integration_session_id, workspace_id) REFERENCES code_sessions (id, workspace_id) "
        "ON DELETE SET NULL (integration_session_id)"
    )
    op.execute(
        "ALTER TABLE code_team_tasks ADD CONSTRAINT code_team_tasks_session_fkey "
        "FOREIGN KEY (session_id, workspace_id) REFERENCES code_sessions (id, workspace_id) "
        "ON DELETE SET NULL (session_id)"
    )
    op.execute(RLS_SQL)
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON code_teams, code_team_tasks TO virelo_app")


WRITER = "(app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin', 'member'))"
READER = "(app_is_admin() OR app_ws_role(workspace_id) IS NOT NULL)"

RLS_SQL = f"""
ALTER TABLE code_teams ENABLE ROW LEVEL SECURITY;
CREATE POLICY code_teams_read ON code_teams FOR SELECT USING ({READER});
CREATE POLICY code_teams_insert ON code_teams FOR INSERT WITH CHECK ({WRITER});
CREATE POLICY code_teams_update ON code_teams FOR UPDATE USING ({WRITER}) WITH CHECK ({WRITER});
CREATE POLICY code_teams_delete ON code_teams FOR DELETE USING ({WRITER});

ALTER TABLE code_team_tasks ENABLE ROW LEVEL SECURITY;
CREATE POLICY code_team_tasks_read ON code_team_tasks FOR SELECT USING ({READER});
CREATE POLICY code_team_tasks_insert ON code_team_tasks FOR INSERT WITH CHECK ({WRITER});
CREATE POLICY code_team_tasks_update ON code_team_tasks FOR UPDATE USING ({WRITER}) WITH CHECK ({WRITER});
CREATE POLICY code_team_tasks_delete ON code_team_tasks FOR DELETE USING ({WRITER});
"""


def downgrade() -> None:
    op.drop_table("code_team_tasks")
    op.drop_table("code_teams")
    op.drop_constraint("code_sessions_id_ws_key", "code_sessions", type_="unique")
