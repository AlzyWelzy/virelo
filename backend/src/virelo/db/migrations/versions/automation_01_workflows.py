# SPDX-License-Identifier: AGPL-3.0-or-later
"""Automation engine: workflow definitions, versions, runs, steps, approvals and secrets.

Revision ID: automation_01
Revises: 0003
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "automation_01"
down_revision = "collab_01"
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


def _parent_fk(name: str, column: str, parent: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        [column, "workspace_id"], [f"{parent}.id", f"{parent}.workspace_id"], name=name, ondelete="CASCADE"
    )


def upgrade() -> None:
    op.create_table(
        "automations",
        sa.Column("id", UUID, primary_key=True),
        _ws_fk(),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("description", sa.Text, nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("enabled", sa.Boolean, nullable=False),
        _user_fk("run_as"),
        sa.Column("webhook_token_hash", sa.String(64), unique=True),
        sa.Column("webhook_token_hint", sa.String(12), nullable=False),
        sa.Column("schedule_error", sa.Text, nullable=False),
        _user_fk(),
        _now(),
        _now("updated_at"),
    )
    op.create_index("automations_ws_idx", "automations", ["workspace_id", "updated_at"])
    # Children reference (id, workspace_id) of their parent, so no row can point into another workspace.
    op.create_unique_constraint("automations_id_ws_uniq", "automations", ["id", "workspace_id"])

    op.create_table(
        "automation_versions",
        sa.Column("id", UUID, primary_key=True),
        _ws_fk(),
        sa.Column("automation_id", UUID, sa.ForeignKey("automations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        _json("graph"),
        sa.Column("note", sa.String(300), nullable=False),
        _user_fk(),
        _now(),
        sa.UniqueConstraint("automation_id", "version", name="automation_versions_uniq"),
        _parent_fk("automation_versions_auto_ws_fk", "automation_id", "automations"),
    )

    op.create_table(
        "automation_runs",
        sa.Column("id", UUID, primary_key=True),
        _ws_fk(),
        sa.Column("automation_id", UUID, sa.ForeignKey("automations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("trigger", sa.String(20), nullable=False),
        sa.Column("trigger_node_id", sa.String(64), nullable=False),
        _json("trigger_payload"),
        _user_fk("actor_id"),
        sa.Column("workflow_id", sa.String(200), nullable=False, unique=True),
        sa.Column("rerun_of", UUID, sa.ForeignKey("automation_runs.id", ondelete="SET NULL")),
        sa.Column("error", sa.Text, nullable=False),
        _user_fk(),
        _now(),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("id", "workspace_id", name="automation_runs_id_ws_uniq"),
        _parent_fk("automation_runs_auto_ws_fk", "automation_id", "automations"),
    )
    op.create_index("automation_runs_auto_idx", "automation_runs", ["automation_id", "created_at"])
    op.create_index("automation_runs_ws_status_idx", "automation_runs", ["workspace_id", "status"])

    op.create_table(
        "automation_steps",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        _ws_fk(),
        sa.Column("run_id", UUID, sa.ForeignKey("automation_runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("node_id", sa.String(64), nullable=False),
        sa.Column("node_type", sa.String(40), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("attempts", sa.Integer, nullable=False),
        sa.Column("branch", sa.String(20), nullable=False),
        _json("input"),
        _json("output"),
        sa.Column("error", sa.Text, nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("run_id", "node_id", name="automation_steps_uniq"),
        _parent_fk("automation_steps_run_ws_fk", "run_id", "automation_runs"),
    )

    op.create_table(
        "automation_approvals",
        sa.Column("id", UUID, primary_key=True),
        _ws_fk(),
        sa.Column("run_id", UUID, sa.ForeignKey("automation_runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("automation_id", UUID, sa.ForeignKey("automations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("node_id", sa.String(64), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("message", sa.Text, nullable=False),
        _user_fk("decided_by"),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.Column("comment", sa.Text, nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        _now(),
        sa.UniqueConstraint("run_id", "node_id", name="automation_approvals_uniq"),
        _parent_fk("automation_approvals_run_ws_fk", "run_id", "automation_runs"),
        _parent_fk("automation_approvals_auto_ws_fk", "automation_id", "automations"),
    )
    op.create_index("automation_approvals_ws_status_idx", "automation_approvals", ["workspace_id", "status"])

    op.create_table(
        "automation_secrets",
        sa.Column("id", UUID, primary_key=True),
        _ws_fk(),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("value_enc", sa.LargeBinary, nullable=False),
        _json("allowed_hosts", "'[]'::jsonb"),
        _user_fk(),
        _now(),
        _now("updated_at"),
        sa.UniqueConstraint("workspace_id", "name", name="automation_secrets_uniq"),
    )

    op.execute(RLS_SQL)
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON automations, automation_versions, automation_runs, "
        "automation_steps, automation_approvals, automation_secrets TO virelo_app"
    )
    op.execute("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO virelo_app")


# Definitions and runs: members read; owners/admins/members write. Viewers are read-only.
_WRITERS = "('owner', 'admin', 'member')"
_READ = "app_is_admin() OR app_ws_role(workspace_id) IS NOT NULL"
_WRITE = f"app_is_admin() OR app_ws_role(workspace_id) IN {_WRITERS}"
_SYSTEM = "app_is_admin()"


def _policies(table: str, *, insert: str, update: str, delete: str, read: str = _READ) -> str:
    return f"""
ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
CREATE POLICY {table}_read ON {table} FOR SELECT USING ({read});
CREATE POLICY {table}_insert ON {table} FOR INSERT WITH CHECK ({insert});
CREATE POLICY {table}_update ON {table} FOR UPDATE USING ({update}) WITH CHECK ({update});
CREATE POLICY {table}_delete ON {table} FOR DELETE USING ({delete});
"""


RLS_SQL = (
    _policies("automations", insert=_WRITE, update=_WRITE, delete=_WRITE)
    # Versions are an immutable history: writers add versions, only the system may change or remove one
    # (deleting the automation removes its versions through the foreign key).
    + _policies("automation_versions", insert=_WRITE, update=_SYSTEM, delete=_SYSTEM)
    # Writers start runs (and record a cancellation when the engine is unreachable).
    + _policies("automation_runs", insert=_WRITE, update=_WRITE, delete=_SYSTEM)
    # Step results are written only by the engine, so nobody can plant a "succeeded" step (and with it skip
    # an approval or forge an output).
    + _policies("automation_steps", insert=_SYSTEM, update=_SYSTEM, delete=_SYSTEM)
    # The engine opens approval requests; writers decide them.
    + _policies("automation_approvals", insert=_SYSTEM, update=_WRITE, delete=_SYSTEM)
    # Secrets: writers can read the encrypted rows (runs use them); only owners/admins change them.
    + _policies(
        "automation_secrets",
        read=_WRITE,
        insert="app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin')",
        update="app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin')",
        delete="app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin')",
    )
)


def downgrade() -> None:
    for t in (
        "automation_secrets",
        "automation_approvals",
        "automation_steps",
        "automation_runs",
        "automation_versions",
        "automations",
    ):
        op.drop_table(t)
