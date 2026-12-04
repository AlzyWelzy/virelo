# SPDX-License-Identifier: AGPL-3.0-or-later
"""Developer platform: workspace event log, outbound webhooks and the webhook delivery log.

Revision ID: devplatform_01
Revises: 0003
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "devplatform_01"
down_revision = "agents_01"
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
    op.create_table(
        "workspace_events",
        sa.Column("id", UUID, primary_key=True),
        _ws_fk(),
        sa.Column("type", sa.String(100), nullable=False),
        _json("data"),
        _now(),
    )
    op.create_index("wevents_ws_created_idx", "workspace_events", ["workspace_id", "created_at"])

    op.create_table(
        "webhooks",
        sa.Column("id", UUID, primary_key=True),
        _ws_fk(),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("url", sa.Text, nullable=False),
        _json("events", "'[]'::jsonb"),
        sa.Column("secret_enc", sa.LargeBinary, nullable=False),
        sa.Column("secret_hint", sa.String(16), nullable=False),
        sa.Column("active", sa.Boolean, nullable=False),
        sa.Column("disabled_reason", sa.Text, nullable=False),
        sa.Column("failure_count", sa.Integer, nullable=False),
        sa.Column("last_success_at", sa.DateTime(timezone=True)),
        sa.Column("last_failure_at", sa.DateTime(timezone=True)),
        _user_fk(),
        _now(),
        _now("updated_at"),
        sa.UniqueConstraint("id", "workspace_id", name="webhooks_id_ws_key"),
    )
    op.create_index("webhooks_ws_idx", "webhooks", ["workspace_id"])

    op.create_table(
        "webhook_deliveries",
        sa.Column("id", UUID, primary_key=True),
        _ws_fk(),
        sa.Column("webhook_id", UUID, nullable=False),
        sa.Column("event_id", UUID),
        sa.Column("event_type", sa.String(100), nullable=False),
        _json("payload"),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("attempts", sa.Integer, nullable=False),
        sa.Column("max_attempts", sa.Integer, nullable=False),
        sa.Column("response_status", sa.Integer),
        sa.Column("response_body", sa.Text, nullable=False),
        sa.Column("error", sa.Text, nullable=False),
        sa.Column("duration_ms", sa.Integer),
        sa.Column("redelivery_of", UUID),
        _user_fk(),
        _now(),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True)),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        # Same-workspace guarantee: a delivery can only reference a webhook of its own workspace.
        sa.ForeignKeyConstraint(
            ["webhook_id", "workspace_id"], ["webhooks.id", "webhooks.workspace_id"], ondelete="CASCADE"
        ),
    )
    op.create_index("wdeliveries_hook_created_idx", "webhook_deliveries", ["webhook_id", "created_at"])

    op.execute(RLS_SQL)
    # The event log has no UPDATE policy, so it is append-only for the app role whatever the table grants.
    op.execute("GRANT SELECT, INSERT, DELETE ON workspace_events TO virelo_app")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON webhooks, webhook_deliveries TO virelo_app")


# Events: every member (viewers included) may read their workspace's events. Only the system writes them
# (admin context), so a user can never forge an event that would then be signed and sent to a webhook.
RLS_SQL = """
ALTER TABLE workspace_events ENABLE ROW LEVEL SECURITY;
CREATE POLICY workspace_events_read ON workspace_events FOR SELECT
  USING (app_is_admin() OR app_ws_role(workspace_id) IS NOT NULL);
CREATE POLICY workspace_events_insert ON workspace_events FOR INSERT WITH CHECK (app_is_admin());
CREATE POLICY workspace_events_delete ON workspace_events FOR DELETE USING (app_is_admin());
"""
# Webhooks and their delivery log: owners and admins only. Members and viewers cannot even read them: the
# URL and the delivered payloads describe everything that happens in the workspace.
for _t in ("webhooks", "webhook_deliveries"):
    RLS_SQL += f"""
ALTER TABLE {_t} ENABLE ROW LEVEL SECURITY;
CREATE POLICY {_t}_read ON {_t} FOR SELECT
  USING (app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin'));
CREATE POLICY {_t}_insert ON {_t} FOR INSERT
  WITH CHECK (app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin'));
CREATE POLICY {_t}_update ON {_t} FOR UPDATE
  USING (app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin'))
  WITH CHECK (app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin'));
CREATE POLICY {_t}_delete ON {_t} FOR DELETE
  USING (app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin'));
"""


def downgrade() -> None:
    for t in ("webhook_deliveries", "webhooks", "workspace_events"):
        op.drop_table(t)
