# SPDX-License-Identifier: AGPL-3.0-or-later
"""Assets, chunked uploads, jobs, usage events, model registry and knowledge base.

Revision ID: 0003
Revises: 0002
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql as pg

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

UUID = pg.UUID(as_uuid=True)
JSONB = pg.JSONB
RUN_STATUS = pg.ENUM(name="run_status", create_type=False)


def _ws_fk() -> sa.Column:
    return sa.Column("workspace_id", UUID, sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False)


def _user_fk(name: str = "created_by") -> sa.Column:
    return sa.Column(name, UUID, sa.ForeignKey("users.id", ondelete="SET NULL"))


def _now(name: str = "created_at", nullable: bool = False) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=nullable)


def _json(name: str, default: str = "'{}'::jsonb") -> sa.Column:
    return sa.Column(name, JSONB, server_default=sa.text(default), nullable=False)


def upgrade() -> None:
    op.create_table(
        "jobs",
        sa.Column("id", UUID, primary_key=True),
        _ws_fk(),
        _user_fk(),
        sa.Column("kind", sa.String(60), nullable=False),
        sa.Column("status", RUN_STATUS, nullable=False),
        sa.Column("priority", sa.Integer, nullable=False),
        sa.Column("queue", sa.String(60), nullable=False),
        _json("input"),
        _json("output"),
        sa.Column("progress", sa.Float, nullable=False),
        sa.Column("error", sa.Text, nullable=False),
        sa.Column("workflow_id", sa.String(200), nullable=False),
        _json("usage"),
        _now(),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
    )
    op.create_index("jobs_ws_created_idx", "jobs", ["workspace_id", "created_at"])
    op.create_index("jobs_status_idx", "jobs", ["status", "queue"])

    op.create_table(
        "assets",
        sa.Column("id", UUID, primary_key=True),
        _ws_fk(),
        _user_fk(),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("name", sa.String(300), nullable=False),
        sa.Column("mime", sa.String(120), nullable=False),
        sa.Column("size_bytes", sa.BigInteger, nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("storage_key", sa.String(300), nullable=False, unique=True),
        sa.Column("source", sa.String(20), nullable=False),
        _json("provenance"),
        _json("meta"),
        sa.Column("parent_id", UUID, sa.ForeignKey("assets.id", ondelete="SET NULL")),
        sa.Column("job_id", UUID, sa.ForeignKey("jobs.id", ondelete="SET NULL")),
        _now(),
    )
    op.create_index("assets_ws_created_idx", "assets", ["workspace_id", "created_at"])
    op.create_index("assets_sha_idx", "assets", ["workspace_id", "sha256"])

    op.create_table(
        "uploads",
        sa.Column("id", UUID, primary_key=True),
        _ws_fk(),
        _user_fk(),
        sa.Column("name", sa.String(300), nullable=False),
        sa.Column("mime", sa.String(120), nullable=False),
        sa.Column("size_bytes", sa.BigInteger, nullable=False),
        sa.Column("storage_key", sa.String(300), nullable=False),
        sa.Column("s3_upload_id", sa.String(300), nullable=False),
        _json("parts"),
        _now(),
    )

    op.create_table(
        "usage_events",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        _now("at"),
        _ws_fk(),
        _user_fk("user_id"),
        sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("quantity", sa.Float, nullable=False),
        sa.Column("unit", sa.String(20), nullable=False),
        sa.Column("gpu_seconds", sa.Float, nullable=False),
        sa.Column("model", sa.String(200), nullable=False),
        sa.Column("job_id", UUID),
        sa.Column("run_id", UUID),
    )
    op.create_index("usage_user_at_idx", "usage_events", ["user_id", "at"])
    op.create_index("usage_ws_at_idx", "usage_events", ["workspace_id", "at"])

    op.create_table(
        "ai_models",
        sa.Column("id", sa.String(120), primary_key=True),
        sa.Column("task", sa.String(30), nullable=False),
        sa.Column("repo", sa.String(200), nullable=False),
        sa.Column("revision", sa.String(80), nullable=False),
        _json("include", "'[]'::jsonb"),
        _json("exclude", "'[]'::jsonb"),
        sa.Column("backend", sa.String(30), nullable=False),
        sa.Column("license", sa.String(80), nullable=False),
        sa.Column("commercial_use", sa.Boolean, nullable=False),
        sa.Column("size_gb", sa.Float, nullable=False),
        sa.Column("vram_gb", sa.Float, nullable=False),
        sa.Column("gpu", sa.Integer),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("default_for_task", sa.Boolean, nullable=False),
        sa.Column("notes", sa.Text, nullable=False),
        _json("benchmark"),
        sa.Column("error", sa.Text, nullable=False),
        _now("updated_at"),
    )

    op.create_table(
        "knowledge_collections",
        sa.Column("id", UUID, primary_key=True),
        _ws_fk(),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("description", sa.Text, nullable=False),
        _user_fk(),
        _now(),
    )
    op.create_table(
        "knowledge_documents",
        sa.Column("id", UUID, primary_key=True),
        _ws_fk(),
        sa.Column(
            "collection_id",
            UUID,
            sa.ForeignKey("knowledge_collections.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("asset_id", UUID, sa.ForeignKey("assets.id", ondelete="SET NULL")),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("source_url", sa.Text, nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("error", sa.Text, nullable=False),
        sa.Column("chunk_count", sa.Integer, nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        _json("meta"),
        _user_fk(),
        _now(),
    )
    op.create_index("kdocs_collection_idx", "knowledge_documents", ["collection_id"])
    op.create_table(
        "knowledge_chunks",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        _ws_fk(),
        sa.Column(
            "collection_id",
            UUID,
            sa.ForeignKey("knowledge_collections.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "document_id", UUID, sa.ForeignKey("knowledge_documents.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("seq", sa.Integer, nullable=False),
        sa.Column("text", sa.Text, nullable=False),
        _json("meta"),
        sa.Column("embedding", Vector(1024), nullable=False),
    )
    op.create_index("kchunks_doc_idx", "knowledge_chunks", ["document_id", "seq"])
    # Hybrid search: HNSW for semantic similarity, a GIN full-text index for keywords.
    op.execute(
        "CREATE INDEX kchunks_embedding_idx ON knowledge_chunks USING hnsw (embedding vector_cosine_ops)"
    )
    op.execute("CREATE INDEX kchunks_fts_idx ON knowledge_chunks USING gin (to_tsvector('simple', text))")

    op.execute(RLS_SQL)
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON jobs, assets, uploads, usage_events, ai_models, "
        "knowledge_collections, knowledge_documents, knowledge_chunks TO virelo_app"
    )
    op.execute("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO virelo_app")


# Workspace data: members read; owners/admins/members write. Viewers are read-only.
_WS_TABLES = ("jobs", "assets", "uploads", "knowledge_collections", "knowledge_documents", "knowledge_chunks")
RLS_SQL = ""
for _t in _WS_TABLES:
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
# Usage: members of a workspace may read its usage; rows are written by the system (admin context) only.
RLS_SQL += """
ALTER TABLE usage_events ENABLE ROW LEVEL SECURITY;
CREATE POLICY usage_events_read ON usage_events FOR SELECT
  USING (app_is_admin() OR app_ws_role(workspace_id) IS NOT NULL);
CREATE POLICY usage_events_insert ON usage_events FOR INSERT WITH CHECK (app_is_admin());
"""
# The model registry is installation-wide: everyone may read it, only administrators change it.
RLS_SQL += """
ALTER TABLE ai_models ENABLE ROW LEVEL SECURITY;
CREATE POLICY ai_models_read ON ai_models FOR SELECT USING (true);
CREATE POLICY ai_models_write ON ai_models FOR ALL USING (app_is_admin()) WITH CHECK (app_is_admin());
"""


def downgrade() -> None:
    for t in (
        "knowledge_chunks",
        "knowledge_documents",
        "knowledge_collections",
        "ai_models",
        "usage_events",
        "uploads",
        "assets",
        "jobs",
    ):
        op.drop_table(t)
