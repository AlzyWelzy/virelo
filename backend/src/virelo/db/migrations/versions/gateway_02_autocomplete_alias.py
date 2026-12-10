# SPDX-License-Identifier: AGPL-3.0-or-later
"""Model gateway: the virelo-autocomplete alias (inline code completion, docs/FIM_AUTOCOMPLETE.md).

It names the `coder` upstream, the optional fill-in-the-middle model server (`sudo ./install.sh --autocomplete`).
Without that server the alias is listed as unavailable and requests to it fail with 503; nothing else changes.
The prompt format is recognised from the model the server runs, so the alias carries no `fim` default.
An administrator who already created an alias of this name keeps it.

Revision ID: gateway_02
Revises: gateway_01
"""

from __future__ import annotations

from alembic import op

revision = "gateway_02"
down_revision = "gateway_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "INSERT INTO model_aliases (alias, upstream, served_model, description, defaults, sort) "
        "VALUES ('virelo-autocomplete', 'coder', 'virelo-autocomplete', "
        "'Inline code completion (fill-in-the-middle)', '{}'::jsonb, 50) "
        "ON CONFLICT (alias) DO NOTHING"
    )


def downgrade() -> None:
    op.execute("DELETE FROM model_aliases WHERE alias = 'virelo-autocomplete' AND upstream = 'coder'")
