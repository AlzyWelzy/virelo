# SPDX-License-Identifier: AGPL-3.0-or-later
"""Workspace experience: invitations by email.

Revision ID: workspaceui_01
Revises: creative_01
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "workspaceui_01"
down_revision = "creative_01"
branch_labels = None
depends_on = None

UUID = pg.UUID(as_uuid=True)


def upgrade() -> None:
    op.create_table(
        "workspace_invitations",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("workspace_id", UUID, sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("workspace_name", sa.String(200), nullable=False, server_default=""),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column(
            "role",
            pg.ENUM("owner", "admin", "member", "viewer", name="workspace_role", create_type=False),
            nullable=False,
        ),
        sa.Column("status", sa.String(20), nullable=False, server_default="pending"),
        sa.Column("invited_by", UUID, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("responded_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "status IN ('pending', 'accepted', 'declined', 'revoked')", name="workspace_invitations_status_ck"
        ),
    )
    op.create_index("workspace_invitations_ws_idx", "workspace_invitations", ["workspace_id", "created_at"])
    op.create_index("workspace_invitations_email_idx", "workspace_invitations", [sa.text("lower(email)")])
    # At most one open invitation per workspace and address.
    op.create_index(
        "workspace_invitations_pending_key",
        "workspace_invitations",
        ["workspace_id", sa.text("lower(email)")],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.execute(RLS_SQL)
    # Answering or revoking only ever changes the status: no one (invitee or manager) can rewrite the address,
    # role or workspace of an existing invitation. Policies cannot compare old and new rows; column grants can.
    op.execute("REVOKE ALL ON workspace_invitations FROM virelo_app")
    op.execute("GRANT SELECT, INSERT, DELETE ON workspace_invitations TO virelo_app")
    op.execute("GRANT UPDATE (status, responded_at) ON workspace_invitations TO virelo_app")


RLS_SQL = """
-- The signed-in user's own email (users has no row-level security; SECURITY DEFINER keeps this robust if it
-- ever gets some). Invitations are matched case-insensitively.
CREATE OR REPLACE FUNCTION app_user_email() RETURNS text LANGUAGE sql STABLE SECURITY DEFINER
  SET search_path = public AS
  $$ SELECT lower(email) FROM users WHERE id = app_user_id() $$;
REVOKE ALL ON FUNCTION app_user_email() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app_user_email() TO virelo_app;

-- Owners and admins manage their workspace's invitations; only an owner may invite another owner.
-- The invitee sees invitations addressed to them and may answer them (accept or decline), nothing else.
ALTER TABLE workspace_invitations ENABLE ROW LEVEL SECURITY;
CREATE POLICY wsinv_read ON workspace_invitations FOR SELECT
  USING (app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin') OR lower(email) = app_user_email());
CREATE POLICY wsinv_insert ON workspace_invitations FOR INSERT
  WITH CHECK (
    app_is_admin()
    OR (app_ws_role(workspace_id) IN ('owner', 'admin') AND invited_by = app_user_id() AND status = 'pending'
        AND (role <> 'owner' OR app_ws_role(workspace_id) = 'owner'))
  );
CREATE POLICY wsinv_update_manager ON workspace_invitations FOR UPDATE
  USING (app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin'))
  WITH CHECK (app_is_admin() OR (app_ws_role(workspace_id) IN ('owner', 'admin')
                                 AND (role <> 'owner' OR app_ws_role(workspace_id) = 'owner')));
CREATE POLICY wsinv_update_invitee ON workspace_invitations FOR UPDATE
  USING (lower(email) = app_user_email() AND status = 'pending' AND expires_at > now())
  WITH CHECK (lower(email) = app_user_email() AND status IN ('accepted', 'declined'));
CREATE POLICY wsinv_delete ON workspace_invitations FOR DELETE
  USING (app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin'));

-- Accepting: a user may add themselves to a workspace with exactly the role of a pending, unexpired
-- invitation addressed to their email. Permissive policies are OR-ed with wm_insert from 0001.
CREATE POLICY wm_insert_invited ON workspace_members FOR INSERT
  WITH CHECK (
    user_id = app_user_id()
    AND EXISTS (
      SELECT 1 FROM workspace_invitations i
      WHERE i.workspace_id = workspace_members.workspace_id
        AND i.role = workspace_members.role
        AND i.status = 'pending'
        AND i.expires_at > now()
        AND lower(i.email) = app_user_email()
    )
  );
"""


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS wm_insert_invited ON workspace_members")
    op.drop_table("workspace_invitations")
    op.execute("DROP FUNCTION IF EXISTS app_user_email()")
