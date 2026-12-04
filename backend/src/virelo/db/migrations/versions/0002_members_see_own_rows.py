# SPDX-License-Identifier: AGPL-3.0-or-later
"""members can always see their own membership rows

Inserting a member with RETURNING requires the new row to pass the SELECT policy; the membership lookup
used by app_ws_role() cannot see a row inserted by the same statement, so the creator's first membership
was rejected. Users may always read their own membership rows.

Revision ID: 0002
Revises: 0001
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DROP POLICY wm_select ON workspace_members")
    op.execute("""CREATE POLICY wm_select ON workspace_members FOR SELECT
                  USING (app_is_admin() OR user_id = app_user_id() OR app_ws_role(workspace_id) IS NOT NULL)""")


def downgrade() -> None:
    op.execute("DROP POLICY wm_select ON workspace_members")
    op.execute("""CREATE POLICY wm_select ON workspace_members FOR SELECT
                  USING (app_is_admin() OR app_ws_role(workspace_id) IS NOT NULL)""")
