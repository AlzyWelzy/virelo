# SPDX-License-Identifier: AGPL-3.0-or-later
"""Only owners manage owners, also at the database layer.

The API lets workspace admins manage members but not owners: only an owner adds an owner, changes an owner's
role or removes an owner. Row-level security allowed admins all of it (wm_insert / wm_update / wm_delete
checked only "owner or admin"). These policies add the same rule as defence in depth; an owner leaving a
workspace and accepting an invitation as owner (wm_insert_invited) are unchanged.

Revision ID: harden_identity_01
Revises: byok_01
"""

from __future__ import annotations

from alembic import op

revision = "harden_identity_01"
down_revision = "byok_01"
branch_labels = None
depends_on = None

# The caller may manage a membership row whose role is `role`: administrators of the installation, owners,
# and workspace admins as long as no owner is involved.
_MANAGES = (
    "app_is_admin() OR app_ws_role(workspace_id) = 'owner'"
    " OR (app_ws_role(workspace_id) = 'admin' AND role <> 'owner')"
)

UPGRADE_SQL = f"""
DROP POLICY wm_insert ON workspace_members;
CREATE POLICY wm_insert ON workspace_members FOR INSERT
  WITH CHECK (
    {_MANAGES}
    -- the creator may add themselves as the first owner of a new workspace
    OR (user_id = app_user_id() AND role = 'owner' AND app_ws_member_count(workspace_id) = 0
        AND app_ws_created_by(workspace_id) = app_user_id())
  );
DROP POLICY wm_update ON workspace_members;
CREATE POLICY wm_update ON workspace_members FOR UPDATE
  USING ({_MANAGES})
  WITH CHECK ({_MANAGES});
DROP POLICY wm_delete ON workspace_members;
CREATE POLICY wm_delete ON workspace_members FOR DELETE
  USING ({_MANAGES} OR user_id = app_user_id());
"""

DOWNGRADE_SQL = """
DROP POLICY wm_insert ON workspace_members;
CREATE POLICY wm_insert ON workspace_members FOR INSERT
  WITH CHECK (
    app_is_admin()
    OR app_ws_role(workspace_id) IN ('owner', 'admin')
    OR (user_id = app_user_id() AND role = 'owner' AND app_ws_member_count(workspace_id) = 0
        AND app_ws_created_by(workspace_id) = app_user_id())
  );
DROP POLICY wm_update ON workspace_members;
CREATE POLICY wm_update ON workspace_members FOR UPDATE
  USING (app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin'));
DROP POLICY wm_delete ON workspace_members;
CREATE POLICY wm_delete ON workspace_members FOR DELETE
  USING (app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin') OR user_id = app_user_id());
"""


def upgrade() -> None:
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    op.execute(DOWNGRADE_SQL)
