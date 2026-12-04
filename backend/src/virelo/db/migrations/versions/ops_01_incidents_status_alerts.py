# SPDX-License-Identifier: AGPL-3.0-or-later
"""Operations: incidents and their timeline, component status and history, recovery actions, alert
de-duplication and maintenance windows.

Every table is installation-wide and protected by row-level security that admits only a verified
administrator context (app_is_admin()); an ordinary user's transaction sees and changes nothing.

Revision ID: ops_01
Revises: 0003
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "ops_01"
down_revision = "automation_01"
branch_labels = None
depends_on = None

UUID = pg.UUID(as_uuid=True)
JSONB = pg.JSONB

TABLES = (
    "ops_incidents",
    "ops_incident_events",
    "ops_components",
    "ops_status_changes",
    "ops_actions",
    "ops_alerts",
    "ops_maintenance_windows",
)


def _now(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def _json(name: str, default: str = "'{}'::jsonb") -> sa.Column:
    return sa.Column(name, JSONB, server_default=sa.text(default), nullable=False)


def _user(name: str) -> sa.Column:
    return sa.Column(name, UUID, sa.ForeignKey("users.id", ondelete="SET NULL"))


def upgrade() -> None:
    op.create_table(
        "ops_incidents",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("key", sa.String(200), nullable=False),
        sa.Column("component", sa.String(120), nullable=False),
        sa.Column("category", sa.String(30), nullable=False),
        sa.Column("service", sa.String(60), nullable=False, server_default=""),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("severity", sa.String(20), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="open"),
        sa.Column("summary", sa.Text, nullable=False, server_default=""),
        _json("details"),
        _now("opened_at"),
        _now("updated_at"),
        _now("last_seen_at"),
        sa.Column("resolved_at", sa.DateTime(timezone=True)),
        sa.Column("resolution", sa.String(20), nullable=False, server_default=""),
        _user("resolved_by"),
        sa.Column("acknowledged_at", sa.DateTime(timezone=True)),
        _user("acknowledged_by"),
        sa.Column("failure_streak", sa.Integer, nullable=False, server_default="0"),
        sa.Column("healthy_streak", sa.Integer, nullable=False, server_default="0"),
        sa.Column("observation_count", sa.Integer, nullable=False, server_default="0"),
        sa.Column("restart_attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("escalated", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("in_maintenance", sa.Boolean, nullable=False, server_default=sa.false()),
        _json("analysis"),
        sa.CheckConstraint("severity IN ('warning', 'critical')", name="ops_incidents_severity_check"),
        sa.CheckConstraint("status IN ('open', 'resolved')", name="ops_incidents_status_check"),
    )
    op.create_index(
        "ops_incidents_open_key",
        "ops_incidents",
        ["key"],
        unique=True,
        postgresql_where=sa.text("status = 'open'"),
    )
    op.create_index("ops_incidents_status_opened_idx", "ops_incidents", ["status", "opened_at"])

    op.create_table(
        "ops_incident_events",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column("incident_id", UUID, sa.ForeignKey("ops_incidents.id", ondelete="CASCADE"), nullable=False),
        _now("at"),
        sa.Column("kind", sa.String(30), nullable=False),
        sa.Column("message", sa.Text, nullable=False, server_default=""),
        _json("data"),
        _user("actor_user_id"),
    )
    op.create_index("ops_incident_events_incident_idx", "ops_incident_events", ["incident_id", "id"])

    op.create_table(
        "ops_components",
        sa.Column("component", sa.String(120), primary_key=True),
        sa.Column("category", sa.String(30), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("summary", sa.Text, nullable=False, server_default=""),
        sa.Column("value", sa.Float),
        sa.Column("service", sa.String(60), nullable=False, server_default=""),
        _json("details"),
        _now("checked_at"),
        _now("changed_at"),
    )

    op.create_table(
        "ops_status_changes",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column("component", sa.String(120), nullable=False),
        sa.Column("category", sa.String(30), nullable=False, server_default=""),
        _now("at"),
        sa.Column("old_status", sa.String(20), nullable=False, server_default=""),
        sa.Column("new_status", sa.String(20), nullable=False),
        sa.Column("summary", sa.Text, nullable=False, server_default=""),
    )
    op.create_index("ops_status_changes_component_idx", "ops_status_changes", ["component", "at"])
    op.create_index("ops_status_changes_at_idx", "ops_status_changes", ["at"])

    op.create_table(
        "ops_actions",
        sa.Column("id", UUID, primary_key=True),
        _now("at"),
        sa.Column("action", sa.String(30), nullable=False, server_default="restart"),
        sa.Column("service", sa.String(60), nullable=False),
        sa.Column("requested_by", sa.String(80), nullable=False),
        _user("actor_user_id"),
        sa.Column("incident_id", UUID, sa.ForeignKey("ops_incidents.id", ondelete="SET NULL")),
        sa.Column("reason", sa.Text, nullable=False, server_default=""),
        sa.Column("result", sa.String(30), nullable=False),
        sa.Column("message", sa.Text, nullable=False, server_default=""),
    )
    op.create_index("ops_actions_at_idx", "ops_actions", ["at"])
    op.create_index("ops_actions_service_idx", "ops_actions", ["service", "at"])

    op.create_table(
        "ops_alerts",
        sa.Column("dedup_key", sa.String(200), primary_key=True),
        sa.Column("incident_id", UUID, sa.ForeignKey("ops_incidents.id", ondelete="CASCADE")),
        sa.Column("severity", sa.String(20), nullable=False),
        sa.Column("subject", sa.String(300), nullable=False, server_default=""),
        _now("first_sent_at"),
        _now("last_sent_at"),
        sa.Column("send_count", sa.Integer, nullable=False, server_default="1"),
        sa.Column("recipients", sa.Integer, nullable=False, server_default="0"),
    )

    op.create_table(
        "ops_maintenance_windows",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reason", sa.Text, nullable=False, server_default=""),
        _json("components", "'[]'::jsonb"),
        sa.Column("suppress_restarts", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("suppress_alerts", sa.Boolean, nullable=False, server_default=sa.true()),
        _user("created_by"),
        _now("created_at"),
        sa.CheckConstraint("ends_at > starts_at", name="ops_maintenance_order_check"),
    )
    op.create_index("ops_maintenance_ends_idx", "ops_maintenance_windows", ["ends_at"])

    op.execute(RLS_SQL)
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {', '.join(TABLES)} TO virelo_app")
    op.execute("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO virelo_app")


# Administrators only: nothing here belongs to a workspace, and nothing is visible to ordinary users.
RLS_SQL = ""
for _t in TABLES:
    RLS_SQL += f"""
ALTER TABLE {_t} ENABLE ROW LEVEL SECURITY;
CREATE POLICY {_t}_admin ON {_t} FOR ALL USING (app_is_admin()) WITH CHECK (app_is_admin());
"""


def downgrade() -> None:
    for t in reversed(TABLES):
        op.drop_table(t)
