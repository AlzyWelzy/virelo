# SPDX-License-Identifier: AGPL-3.0-or-later
"""Creative pipeline: brand kits, video timeline templates and video projects.

Revision ID: creative_01
Revises: coding_01
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "creative_01"
down_revision = "coding_01"
branch_labels = None
depends_on = None

UUID = pg.UUID(as_uuid=True)
JSONB = pg.JSONB


def _now(name: str = "created_at") -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def _json(name: str, default: str = "'{}'::jsonb") -> sa.Column:
    return sa.Column(name, JSONB, server_default=sa.text(default), nullable=False)


def _fk(name: str, table: str, ondelete: str = "CASCADE", nullable: bool = True) -> sa.Column:
    return sa.Column(name, UUID, sa.ForeignKey(f"{table}.id", ondelete=ondelete), nullable=nullable)


TABLES = ("brand_kits", "video_templates", "video_projects")


def upgrade() -> None:
    op.create_table(
        "brand_kits",
        sa.Column("id", UUID, primary_key=True),
        _fk("workspace_id", "workspaces", nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("is_default", sa.Boolean, server_default=sa.false(), nullable=False),
        _json("style"),
        _json("fonts", "'[]'::jsonb"),
        _fk("logo_light_asset_id", "assets", "SET NULL"),
        _fk("logo_dark_asset_id", "assets", "SET NULL"),
        _fk("intro_asset_id", "assets", "SET NULL"),
        _fk("outro_asset_id", "assets", "SET NULL"),
        _fk("created_by", "users", "SET NULL"),
        _now(),
        _now("updated_at"),
    )
    op.create_index("brand_kits_ws_idx", "brand_kits", ["workspace_id", "name"])
    op.create_index(
        "brand_kits_one_default",
        "brand_kits",
        ["workspace_id"],
        unique=True,
        postgresql_where=sa.text("is_default"),
    )

    op.create_table(
        "video_templates",
        sa.Column("id", UUID, primary_key=True),
        _fk("workspace_id", "workspaces", nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("description", sa.Text, server_default="", nullable=False),
        sa.Column("preset", sa.String(40), server_default="landscape", nullable=False),
        _json("timeline"),
        _fk("created_by", "users", "SET NULL"),
        _now(),
        _now("updated_at"),
    )
    op.create_index("video_templates_ws_idx", "video_templates", ["workspace_id", "name"])

    op.create_table(
        "video_projects",
        sa.Column("id", UUID, primary_key=True),
        _fk("workspace_id", "workspaces", nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        _json("timeline"),
        sa.Column("preset", sa.String(40), server_default="landscape", nullable=False),
        _fk("brand_kit_id", "brand_kits", "SET NULL"),
        sa.Column("template_ref", sa.String(80), server_default="", nullable=False),
        sa.Column("revision", sa.Integer, server_default="1", nullable=False),
        _fk("created_by", "users", "SET NULL"),
        _now(),
        _now("updated_at"),
    )
    op.create_index("video_projects_ws_idx", "video_projects", ["workspace_id", "updated_at"])

    op.execute(RLS_SQL)
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {', '.join(TABLES)} TO virelo_app")


WRITERS = "('owner', 'admin', 'member')"

# Every key ending in "asset_id" anywhere in the row (file columns, and inside JSON such as a timeline's clips
# or a brand kit's fonts) must name an asset of the row's own workspace. Lookups run with the caller's
# row-level security, so another workspace's asset is simply not found. On update only newly added references
# are checked, so deleting a file that a project still mentions does not make the project unsaveable (the
# renderer reports the missing file instead).
_IDS = (
    "jsonb_path_query(to_jsonb({row}), "
    '\'lax $.** ? (@.type() == "object").keyvalue() ? (@.key like_regex "asset_id$").value ? (@.type() == "string")\')'
)

RLS_SQL = f"""
CREATE OR REPLACE FUNCTION creative_refs_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  ids uuid[];
  old_ids uuid[] := '{{}}';
  n int;
BEGIN
  SELECT coalesce(array_agg(DISTINCT (v #>> '{{}}')::uuid), '{{}}') INTO ids FROM {_IDS.format(row="NEW")} AS v;
  IF TG_OP = 'UPDATE' AND NEW.workspace_id = OLD.workspace_id THEN
    SELECT coalesce(array_agg(DISTINCT (v #>> '{{}}')::uuid), '{{}}') INTO old_ids FROM {_IDS.format(row="OLD")} AS v;
    ids := ARRAY(SELECT unnest(ids) EXCEPT SELECT unnest(old_ids));
  END IF;
  IF cardinality(ids) > 0 THEN
    SELECT count(*) INTO n FROM assets WHERE id = ANY(ids) AND workspace_id = NEW.workspace_id;
    IF n <> cardinality(ids) THEN
      RAISE EXCEPTION 'a referenced file is not in this workspace' USING ERRCODE = '42501';
    END IF;
  END IF;
  -- (nested: PL/pgSQL resolves NEW.brand_kit_id even inside a false AND, and only projects have it)
  IF TG_TABLE_NAME = 'video_projects' THEN
    IF NEW.brand_kit_id IS NOT NULL
       AND (TG_OP = 'INSERT' OR NEW.brand_kit_id IS DISTINCT FROM OLD.brand_kit_id
            OR NEW.workspace_id <> OLD.workspace_id)
       AND NOT EXISTS (SELECT 1 FROM brand_kits b WHERE b.id = NEW.brand_kit_id AND b.workspace_id = NEW.workspace_id)
    THEN
      RAISE EXCEPTION 'the brand kit is not in this workspace' USING ERRCODE = '42501';
    END IF;
  END IF;
  RETURN NEW;
END $$;
"""
for _t in TABLES:
    RLS_SQL += f"""
CREATE TRIGGER {_t}_refs BEFORE INSERT OR UPDATE ON {_t} FOR EACH ROW EXECUTE FUNCTION creative_refs_check();
ALTER TABLE {_t} ENABLE ROW LEVEL SECURITY;
CREATE POLICY {_t}_read ON {_t} FOR SELECT USING (app_is_admin() OR app_ws_role(workspace_id) IS NOT NULL);
CREATE POLICY {_t}_insert ON {_t} FOR INSERT
  WITH CHECK (app_is_admin() OR app_ws_role(workspace_id) IN {WRITERS});
CREATE POLICY {_t}_update ON {_t} FOR UPDATE
  USING (app_is_admin() OR app_ws_role(workspace_id) IN {WRITERS})
  WITH CHECK (app_is_admin() OR app_ws_role(workspace_id) IN {WRITERS});
CREATE POLICY {_t}_delete ON {_t} FOR DELETE
  USING (app_is_admin() OR app_ws_role(workspace_id) IN {WRITERS});
"""


def downgrade() -> None:
    for t in reversed(TABLES):
        op.drop_table(t)
    op.execute("DROP FUNCTION IF EXISTS creative_refs_check()")
