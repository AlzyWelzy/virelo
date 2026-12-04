# SPDX-License-Identifier: AGPL-3.0-or-later
"""AI evaluation lab (datasets, cases, runs, results) and indexes for the admin console's cross-workspace views.

Child rows reference their parent through a composite foreign key on (id, workspace_id), so a row can never
point at a parent in another workspace, whatever the application does.

Revision ID: admin_01
Revises: collab_01
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "admin_01"
down_revision = "collab_01"
branch_labels = None
depends_on = None

UUID = pg.UUID(as_uuid=True)
JSONB = pg.JSONB
RUN_STATUS = pg.ENUM(name="run_status", create_type=False)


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
        "eval_datasets",
        sa.Column("id", UUID, primary_key=True),
        _ws_fk(),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("description", sa.Text, nullable=False),
        _user_fk(),
        _now(),
        _now("updated_at"),
        sa.UniqueConstraint("id", "workspace_id", name="eval_datasets_id_ws_key"),
    )
    op.create_index("eval_datasets_ws_idx", "eval_datasets", ["workspace_id", "created_at"])

    op.create_table(
        "eval_cases",
        sa.Column("id", UUID, primary_key=True),
        _ws_fk(),
        sa.Column("dataset_id", UUID, nullable=False),
        sa.Column("seq", sa.Integer, nullable=False),
        sa.Column("input", sa.Text, nullable=False),
        sa.Column("expected", sa.Text, nullable=False),
        sa.Column("rubric", sa.Text, nullable=False),
        _json("checks", "'[]'::jsonb"),
        _json("tags", "'[]'::jsonb"),
        _now(),
        sa.ForeignKeyConstraint(
            ["dataset_id", "workspace_id"],
            ["eval_datasets.id", "eval_datasets.workspace_id"],
            ondelete="CASCADE",
            name="eval_cases_dataset_fk",
        ),
        sa.UniqueConstraint("id", "workspace_id", name="eval_cases_id_ws_key"),
    )
    op.create_index("eval_cases_dataset_idx", "eval_cases", ["dataset_id", "seq"])

    op.create_table(
        "eval_runs",
        sa.Column("id", UUID, primary_key=True),
        _ws_fk(),
        sa.Column("dataset_id", UUID, nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        _json("target"),
        sa.Column("judge", sa.Boolean, nullable=False),
        sa.Column("status", RUN_STATUS, nullable=False),
        sa.Column("job_id", UUID, sa.ForeignKey("jobs.id", ondelete="SET NULL")),
        sa.Column("baseline_run_id", UUID),
        _json("config"),
        _json("metrics"),
        sa.Column("regression", sa.Boolean),
        sa.Column("case_count", sa.Integer, nullable=False),
        sa.Column("error", sa.Text, nullable=False),
        _user_fk(),
        _now(),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(
            ["dataset_id", "workspace_id"],
            ["eval_datasets.id", "eval_datasets.workspace_id"],
            ondelete="CASCADE",
            name="eval_runs_dataset_fk",
        ),
        sa.UniqueConstraint("id", "workspace_id", name="eval_runs_id_ws_key"),
    )
    op.create_index("eval_runs_ws_idx", "eval_runs", ["workspace_id", "created_at"])
    op.create_index("eval_runs_dataset_idx", "eval_runs", ["dataset_id", "created_at"])
    # A baseline must be a run in the same workspace; deleting it only clears the reference.
    op.execute(
        "ALTER TABLE eval_runs ADD CONSTRAINT eval_runs_baseline_fk FOREIGN KEY (baseline_run_id, workspace_id) "
        "REFERENCES eval_runs (id, workspace_id) ON DELETE SET NULL (baseline_run_id)"
    )

    op.create_table(
        "eval_results",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        _ws_fk(),
        sa.Column("run_id", UUID, nullable=False),
        sa.Column("case_id", UUID),
        sa.Column("seq", sa.Integer, nullable=False),
        sa.Column("input", sa.Text, nullable=False),
        sa.Column("expected", sa.Text, nullable=False),
        _json("tags", "'[]'::jsonb"),
        sa.Column("output", sa.Text, nullable=False),
        _json("checks", "'[]'::jsonb"),
        sa.Column("judge", JSONB),
        sa.Column("score", sa.Float, nullable=False),
        sa.Column("passed", sa.Boolean, nullable=False),
        sa.Column("latency_s", sa.Float, nullable=False),
        _json("usage"),
        _json("trace", "'[]'::jsonb"),
        sa.Column("error", sa.Text, nullable=False),
        _now(),
        sa.ForeignKeyConstraint(
            ["run_id", "workspace_id"],
            ["eval_runs.id", "eval_runs.workspace_id"],
            ondelete="CASCADE",
            name="eval_results_run_fk",
        ),
        sa.UniqueConstraint("run_id", "case_id", name="eval_results_run_case_key"),
    )
    op.create_index("eval_results_run_idx", "eval_results", ["run_id", "seq"])
    op.execute(
        "ALTER TABLE eval_results ADD CONSTRAINT eval_results_case_fk FOREIGN KEY (case_id, workspace_id) "
        "REFERENCES eval_cases (id, workspace_id) ON DELETE SET NULL (case_id)"
    )

    # Admin console: cross-workspace job list and usage aggregation over time.
    op.create_index("jobs_created_idx", "jobs", ["created_at"])
    op.create_index("usage_at_idx", "usage_events", ["at"])

    op.execute(RLS_SQL)
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON eval_datasets, eval_cases, eval_runs, eval_results TO virelo_app"
    )
    op.execute("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO virelo_app")


# Datasets, cases and runs: members read; owners/admins/members write. Viewers are read-only.
RLS_SQL = ""
for _t in ("eval_datasets", "eval_cases", "eval_runs"):
    RLS_SQL += f"""
ALTER TABLE {_t} ENABLE ROW LEVEL SECURITY;
CREATE POLICY {_t}_read ON {_t} FOR SELECT USING (app_is_admin() OR app_ws_role(workspace_id) IS NOT NULL);
CREATE POLICY {_t}_insert ON {_t} FOR INSERT
  WITH CHECK (app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin', 'member'));
CREATE POLICY {_t}_update ON {_t} FOR UPDATE
  USING (app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin', 'member'))
  WITH CHECK (app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin', 'member'));
CREATE POLICY {_t}_delete ON {_t} FOR DELETE
  USING (app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin', 'member'));
"""
# Results are produced by the eval.run job (system context) only, so nobody can forge a score; members read
# them and writers may delete them (with their run).
RLS_SQL += """
ALTER TABLE eval_results ENABLE ROW LEVEL SECURITY;
CREATE POLICY eval_results_read ON eval_results FOR SELECT
  USING (app_is_admin() OR app_ws_role(workspace_id) IS NOT NULL);
CREATE POLICY eval_results_insert ON eval_results FOR INSERT WITH CHECK (app_is_admin());
CREATE POLICY eval_results_update ON eval_results FOR UPDATE USING (app_is_admin()) WITH CHECK (app_is_admin());
CREATE POLICY eval_results_delete ON eval_results FOR DELETE
  USING (app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin', 'member'));
"""


def downgrade() -> None:
    op.drop_index("usage_at_idx", table_name="usage_events")
    op.drop_index("jobs_created_idx", table_name="jobs")
    for t in ("eval_results", "eval_runs", "eval_cases", "eval_datasets"):
        op.drop_table(t)
