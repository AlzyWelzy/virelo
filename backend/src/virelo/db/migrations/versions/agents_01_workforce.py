# SPDX-License-Identifier: AGPL-3.0-or-later
"""Custom agents, versions, departments, conversation bindings, tool approvals and invocation history.

Cross-workspace links are impossible at the database layer: every reference to another workspace-scoped row
is a composite foreign key on (id, workspace_id), and row-level security limits reads to members and writes to
owners, admins and members (viewers are read-only).

Revision ID: agents_01
Revises: 0003
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "agents_01"
down_revision = "0003"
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


def upgrade() -> None:
    # Targets for composite (id, workspace_id) foreign keys on existing tables.
    op.create_unique_constraint("conversations_id_ws_key", "conversations", ["id", "workspace_id"])
    op.create_unique_constraint("runs_id_ws_key", "runs", ["id", "workspace_id"])

    op.create_table(
        "agents",
        sa.Column("id", UUID, primary_key=True),
        _ws_fk(),
        sa.Column("slug", sa.String(60), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("avatar", sa.String(16), nullable=False),
        sa.Column("color", sa.String(7), nullable=False),
        sa.Column("enabled", sa.Boolean, nullable=False),
        sa.Column("delegable", sa.Boolean, nullable=False),
        sa.Column("current_version", sa.Integer, nullable=False),
        _user_fk(),
        _now(),
        _now("updated_at"),
        sa.UniqueConstraint("workspace_id", "slug", name="agents_ws_slug_key"),
        sa.UniqueConstraint("id", "workspace_id", name="agents_id_ws_key"),
        sa.CheckConstraint("slug ~ '^[a-z0-9][a-z0-9_-]{0,59}$'", name="agents_slug_format"),
        sa.CheckConstraint("color ~ '^#[0-9a-fA-F]{6}$'", name="agents_color_format"),
    )

    op.create_table(
        "agent_versions",
        sa.Column("id", UUID, primary_key=True),
        _ws_fk(),
        sa.Column("agent_id", UUID, nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        _json("config"),
        sa.Column("note", sa.String(300), nullable=False),
        _user_fk(),
        _now(),
        sa.ForeignKeyConstraint(
            ["agent_id", "workspace_id"], ["agents.id", "agents.workspace_id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint("agent_id", "version", name="agent_versions_agent_version_key"),
    )

    op.create_table(
        "departments",
        sa.Column("id", UUID, primary_key=True),
        _ws_fk(),
        sa.Column("slug", sa.String(60), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("description", sa.Text, nullable=False),
        sa.Column("lead_agent_id", UUID, nullable=False),
        sa.Column("enabled", sa.Boolean, nullable=False),
        _user_fk(),
        _now(),
        _now("updated_at"),
        # NO ACTION: an agent that leads a department cannot be deleted on its own (the API says so), but deleting
        # the whole workspace removes both in one statement.
        sa.ForeignKeyConstraint(["lead_agent_id", "workspace_id"], ["agents.id", "agents.workspace_id"]),
        sa.UniqueConstraint("workspace_id", "slug", name="departments_ws_slug_key"),
        sa.UniqueConstraint("id", "workspace_id", name="departments_id_ws_key"),
        sa.CheckConstraint("slug ~ '^[a-z0-9][a-z0-9_-]{0,59}$'", name="departments_slug_format"),
    )

    op.create_table(
        "department_members",
        sa.Column("department_id", UUID, primary_key=True),
        sa.Column("agent_id", UUID, primary_key=True),
        _ws_fk(),
        _now(),
        sa.ForeignKeyConstraint(
            ["department_id", "workspace_id"],
            ["departments.id", "departments.workspace_id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["agent_id", "workspace_id"], ["agents.id", "agents.workspace_id"], ondelete="CASCADE"
        ),
    )

    op.create_table(
        "conversation_agents",
        sa.Column("conversation_id", UUID, primary_key=True),
        _ws_fk(),
        sa.Column("agent_id", UUID, nullable=False),
        _user_fk(),
        _now(),
        sa.ForeignKeyConstraint(
            ["conversation_id", "workspace_id"],
            ["conversations.id", "conversations.workspace_id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["agent_id", "workspace_id"], ["agents.id", "agents.workspace_id"], ondelete="CASCADE"
        ),
    )
    op.create_index("conversation_agents_agent_idx", "conversation_agents", ["agent_id"])

    op.create_table(
        "agent_tool_approvals",
        sa.Column("id", UUID, primary_key=True),
        _ws_fk(),
        sa.Column("run_id", UUID, nullable=False),
        sa.Column("agent_id", UUID),
        sa.Column("agent_name", sa.String(120), nullable=False),
        sa.Column("tool_call_id", sa.String(200), nullable=False),
        sa.Column("tool_name", sa.String(100), nullable=False),
        _json("args"),
        sa.Column("token", sa.String(300), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("note", sa.String(500), nullable=False),
        _user_fk("decided_by"),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        _now(),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["run_id", "workspace_id"], ["runs.id", "runs.workspace_id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["agent_id", "workspace_id"], ["agents.id", "agents.workspace_id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint("token", "tool_call_id", name="agent_tool_approvals_token_call_key"),
        sa.CheckConstraint(
            "status IN ('pending', 'approved', 'denied', 'expired')", name="agent_tool_approvals_status"
        ),
    )
    op.create_index("agent_tool_approvals_run_idx", "agent_tool_approvals", ["run_id", "status"])

    op.create_table(
        "agent_invocations",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        _ws_fk(),
        sa.Column("agent_id", UUID),
        sa.Column("agent_key", sa.String(80), nullable=False),
        sa.Column("agent_name", sa.String(120), nullable=False),
        sa.Column("agent_version", sa.Integer, nullable=False),
        sa.Column("mode", sa.String(20), nullable=False),
        sa.Column("run_id", UUID),
        _user_fk(),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("latency_ms", sa.Integer, nullable=False),
        sa.Column("input_tokens", sa.Integer, nullable=False),
        sa.Column("output_tokens", sa.Integer, nullable=False),
        sa.Column("requests", sa.Integer, nullable=False),
        sa.Column("tool_calls", sa.Integer, nullable=False),
        sa.Column("error", sa.Text, nullable=False),
        _now(),
        sa.ForeignKeyConstraint(
            ["agent_id", "workspace_id"], ["agents.id", "agents.workspace_id"], ondelete="CASCADE"
        ),
    )
    op.create_index("agent_invocations_ws_at_idx", "agent_invocations", ["workspace_id", "created_at"])
    op.create_index(
        "agent_invocations_agent_idx", "agent_invocations", ["workspace_id", "agent_key", "created_at"]
    )

    op.execute(RLS_SQL)
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON agents, agent_versions, departments, department_members, "
        "conversation_agents, agent_tool_approvals, agent_invocations TO virelo_app"
    )
    op.execute("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO virelo_app")


_READ = "app_is_admin() OR app_ws_role(workspace_id) IS NOT NULL"
_WRITE = "app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin', 'member')"

RLS_SQL = ""
# Configuration: members read; owners, admins and members write. Viewers are read-only.
for _t in ("agents", "agent_versions", "departments", "department_members", "conversation_agents"):
    RLS_SQL += f"""
ALTER TABLE {_t} ENABLE ROW LEVEL SECURITY;
CREATE POLICY {_t}_read ON {_t} FOR SELECT USING ({_READ});
CREATE POLICY {_t}_insert ON {_t} FOR INSERT WITH CHECK ({_WRITE});
CREATE POLICY {_t}_update ON {_t} FOR UPDATE USING ({_WRITE}) WITH CHECK ({_WRITE});
CREATE POLICY {_t}_delete ON {_t} FOR DELETE USING ({_WRITE});
"""
# Versions are history: never edited or removed on their own (rollback writes a new version; deleting the agent
# removes its versions through the foreign key, which row-level security does not apply to).
RLS_SQL += """
DROP POLICY agent_versions_update ON agent_versions;
CREATE POLICY agent_versions_update ON agent_versions FOR UPDATE USING (app_is_admin()) WITH CHECK (app_is_admin());
DROP POLICY agent_versions_delete ON agent_versions;
CREATE POLICY agent_versions_delete ON agent_versions FOR DELETE USING (app_is_admin());
"""
# Approvals: written by the worker as the run's user, so only for a run that user started. Decided by that user
# or by a workspace owner/admin (the API checks the same). Never deleted except with their run.
_OWN_RUN = "EXISTS (SELECT 1 FROM runs r WHERE r.id = run_id AND r.created_by = app_user_id())"
_DECIDE = (
    "app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin') "
    f"OR (app_ws_role(workspace_id) = 'member' AND {_OWN_RUN})"
)
RLS_SQL += f"""
ALTER TABLE agent_tool_approvals ENABLE ROW LEVEL SECURITY;
CREATE POLICY agent_tool_approvals_read ON agent_tool_approvals FOR SELECT USING ({_READ});
CREATE POLICY agent_tool_approvals_insert ON agent_tool_approvals FOR INSERT
  WITH CHECK (app_is_admin() OR (app_ws_role(workspace_id) IN ('owner', 'admin', 'member') AND {_OWN_RUN}));
CREATE POLICY agent_tool_approvals_update ON agent_tool_approvals FOR UPDATE USING ({_DECIDE}) WITH CHECK ({_DECIDE});
"""
# Invocation history: append-only for users (each row as themselves); only administrators change or remove rows.
RLS_SQL += f"""
ALTER TABLE agent_invocations ENABLE ROW LEVEL SECURITY;
CREATE POLICY agent_invocations_read ON agent_invocations FOR SELECT USING ({_READ});
CREATE POLICY agent_invocations_insert ON agent_invocations FOR INSERT
  WITH CHECK (app_is_admin() OR (({_WRITE}) AND created_by = app_user_id()));
CREATE POLICY agent_invocations_admin ON agent_invocations FOR UPDATE USING (app_is_admin()) WITH CHECK (app_is_admin());
CREATE POLICY agent_invocations_admin_delete ON agent_invocations FOR DELETE USING (app_is_admin());
"""


def downgrade() -> None:
    for t in (
        "agent_invocations",
        "agent_tool_approvals",
        "conversation_agents",
        "department_members",
        "departments",
        "agent_versions",
        "agents",
    ):
        op.drop_table(t)
    op.drop_constraint("runs_id_ws_key", "runs", type_="unique")
    op.drop_constraint("conversations_id_ws_key", "conversations", type_="unique")
