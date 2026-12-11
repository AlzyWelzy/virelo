# SPDX-License-Identifier: AGPL-3.0-or-later
"""Coding teams: models per role, several attempts at one task, and merging the team's branch into yours
(docs/CODING_TEAMS.md).

`code_teams.models`: the model each role uses ("local" or the id of one of the workspace's external models).
`code_teams.merge`: where and how the team's branch was merged at the end, by whom.
`code_team_tasks.attempts`: how many agents try the task at once (1-3); `candidates` their sessions and what
became of each, until one is chosen.

Revision ID: coding_05
Revises: coding_04
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "coding_05"
down_revision = "coding_04"
branch_labels = None
depends_on = None

JSONB = pg.JSONB


def upgrade() -> None:
    op.add_column(
        "code_teams", sa.Column("models", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb"))
    )
    op.add_column(
        "code_teams", sa.Column("merge", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb"))
    )
    op.add_column(
        "code_team_tasks", sa.Column("attempts", sa.Integer, nullable=False, server_default=sa.text("1"))
    )
    op.add_column(
        "code_team_tasks",
        sa.Column("candidates", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
    )
    op.create_check_constraint(
        "code_team_tasks_attempts_check", "code_team_tasks", "attempts BETWEEN 1 AND 3"
    )


def downgrade() -> None:
    op.drop_constraint("code_team_tasks_attempts_check", "code_team_tasks", type_="check")
    op.drop_column("code_team_tasks", "candidates")
    op.drop_column("code_team_tasks", "attempts")
    op.drop_column("code_teams", "merge")
    op.drop_column("code_teams", "models")
