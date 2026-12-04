# SPDX-License-Identifier: AGPL-3.0-or-later
"""Re-apply the column-level grant on workspace_invitations.

`virelo-cli db upgrade` used to grant SELECT, INSERT, UPDATE, DELETE on every table after the migrations, which
gave the app role full UPDATE on workspace_invitations again and let an invitee change the role of its own
invitation. The command now grants only on tables without any privilege; this migration restores the intended
grants on databases where the old command already ran.

Revision ID: workspaceui_02
Revises: workspaceui_01
"""

from __future__ import annotations

from alembic import op

revision = "workspaceui_02"
down_revision = "workspaceui_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("REVOKE ALL ON workspace_invitations FROM virelo_app")
    op.execute("GRANT SELECT, INSERT, DELETE ON workspace_invitations TO virelo_app")
    op.execute("GRANT UPDATE (status, responded_at) ON workspace_invitations TO virelo_app")


def downgrade() -> None:
    pass  # the restricted grant is the intended state of workspaceui_01 as well
