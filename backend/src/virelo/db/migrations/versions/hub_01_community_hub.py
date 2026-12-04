# SPDX-License-Identifier: AGPL-3.0-or-later
"""Community Hub: index sources, publisher keys, installed packages, imports and library items.

Revision ID: hub_01
Revises: social_01
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "hub_01"
down_revision = "social_01"
branch_labels = None
depends_on = None

UUID = pg.UUID(as_uuid=True)
JSONB = pg.JSONB


def _ws_fk() -> sa.Column:
    return sa.Column("workspace_id", UUID, sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False)


def _user_fk(name: str) -> sa.Column:
    return sa.Column(name, UUID, sa.ForeignKey("users.id", ondelete="SET NULL"))


def _now(name: str = "created_at") -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def _json(name: str, default: str = "'{}'::jsonb") -> sa.Column:
    return sa.Column(name, JSONB, server_default=sa.text(default), nullable=False)


def _str(name: str, n: int, default: str = "") -> sa.Column:
    return sa.Column(name, sa.String(n), server_default=default, nullable=False)


def upgrade() -> None:
    op.create_table(
        "hub_sources",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("url", sa.String(2000), nullable=False, unique=True),
        _str("name", 200),
        sa.Column("enabled", sa.Boolean, server_default=sa.true(), nullable=False),
        sa.Column("is_default", sa.Boolean, server_default=sa.false(), nullable=False),
        _str("status", 20, "pending"),
        sa.Column("error", sa.Text, server_default="", nullable=False),
        _str("etag", 300),
        _str("last_modified", 100),
        _json("packages", "'[]'::jsonb"),
        sa.Column("fetched_at", sa.DateTime(timezone=True)),
        _user_fk("created_by"),
        _now(),
    )
    op.create_table(
        "hub_publishers",
        sa.Column("fingerprint", sa.String(64), primary_key=True),
        sa.Column("public_key", sa.String(100), nullable=False),
        _str("name", 200),
        _str("trust", 10, "tofu"),
        _str("note", 500),
        _str("first_package", 64),
        _user_fk("first_seen_by"),
        _user_fk("decided_by"),
        _now("first_seen_at"),
        _now("updated_at"),
        sa.CheckConstraint(
            "trust IN ('own', 'trusted', 'tofu', 'blocked')", name="hub_publishers_trust_check"
        ),
        sa.CheckConstraint("fingerprint ~ '^[0-9a-f]{64}$'", name="hub_publishers_fingerprint_check"),
    )
    op.create_table(
        "hub_installed_packages",
        sa.Column("id", UUID, primary_key=True),
        _ws_fk(),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("version", sa.String(64), nullable=False),
        sa.Column("licence", sa.String(200), nullable=False),
        sa.Column("author", sa.String(200), nullable=False),
        sa.Column("description", sa.Text, server_default="", nullable=False),
        _json("kinds", "'[]'::jsonb"),
        _str("sha256", 64),
        _str("signer_fingerprint", 64),
        _str("signer_name", 200),
        _str("signature_status", 20, "unsigned"),
        sa.Column("source_id", UUID, sa.ForeignKey("hub_sources.id", ondelete="SET NULL")),
        _json("items", "'[]'::jsonb"),
        _user_fk("installed_by"),
        _now("installed_at"),
        _now("updated_at"),
        sa.UniqueConstraint("workspace_id", "name", name="hub_installed_ws_name_key"),
    )
    op.create_table(
        "hub_imports",
        sa.Column("id", UUID, primary_key=True),
        _ws_fk(),
        _str("status", 20, "ready"),
        _str("origin", 10, "upload"),
        sa.Column("source_id", UUID, sa.ForeignKey("hub_sources.id", ondelete="SET NULL")),
        _str("source_url", 2000),
        _str("filename", 300),
        _str("package_name", 64),
        _str("package_version", 64),
        _str("sha256", 64),
        sa.Column("size_bytes", sa.BigInteger, server_default="0", nullable=False),
        _str("storage_key", 300),
        _json("analysis"),
        _json("decisions"),
        _json("result"),
        sa.Column("error", sa.Text, server_default="", nullable=False),
        sa.Column("job_id", UUID, sa.ForeignKey("jobs.id", ondelete="SET NULL")),
        _user_fk("created_by"),
        _now(),
        sa.Column("applied_at", sa.DateTime(timezone=True)),
    )
    op.create_index("hub_imports_ws_created_idx", "hub_imports", ["workspace_id", "created_at"])
    op.create_table(
        "hub_library_items",
        sa.Column("id", UUID, primary_key=True),
        _ws_fk(),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("slug", sa.String(60), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("description", sa.Text, server_default="", nullable=False),
        _json("data"),
        _str("package_name", 64),
        _user_fk("created_by"),
        _now(),
        _now("updated_at"),
        sa.UniqueConstraint("workspace_id", "kind", "slug", name="hub_library_ws_kind_slug_key"),
        sa.CheckConstraint("kind IN ('studio_template', 'prompt_library')", name="hub_library_kind_check"),
    )
    op.execute(RLS_SQL)
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON hub_sources, hub_publishers, hub_installed_packages, "
        "hub_imports, hub_library_items TO virelo_app"
    )


WORKSPACE_TABLES = ("hub_installed_packages", "hub_library_items")

RLS_SQL = """
-- Installation-wide tables: every signed-in user may read them (to browse indexes and see who signed a
-- package); only superadmin (verified admin context) changes them.
ALTER TABLE hub_sources ENABLE ROW LEVEL SECURITY;
CREATE POLICY hub_sources_read ON hub_sources FOR SELECT
  USING (app_is_admin() OR app_user_id() IS NOT NULL);
CREATE POLICY hub_sources_write ON hub_sources FOR ALL
  USING (app_is_admin()) WITH CHECK (app_is_admin());

-- Publisher keys: a user importing a validly signed package from an unknown key records it as first seen
-- (trust-on-first-use) as themselves; only an administrator can trust, block or remove a key.
ALTER TABLE hub_publishers ENABLE ROW LEVEL SECURITY;
CREATE POLICY hub_publishers_read ON hub_publishers FOR SELECT
  USING (app_is_admin() OR app_user_id() IS NOT NULL);
CREATE POLICY hub_publishers_insert ON hub_publishers FOR INSERT
  WITH CHECK (
    app_is_admin()
    OR (app_user_id() IS NOT NULL AND trust = 'tofu' AND first_seen_by = app_user_id() AND decided_by IS NULL)
  );
CREATE POLICY hub_publishers_update ON hub_publishers FOR UPDATE
  USING (app_is_admin()) WITH CHECK (app_is_admin());
CREATE POLICY hub_publishers_delete ON hub_publishers FOR DELETE USING (app_is_admin());

-- Imports: members read; writers create (as themselves), update and delete. Viewers are read-only.
ALTER TABLE hub_imports ENABLE ROW LEVEL SECURITY;
CREATE POLICY hub_imports_read ON hub_imports FOR SELECT
  USING (app_is_admin() OR app_ws_role(workspace_id) IS NOT NULL);
CREATE POLICY hub_imports_insert ON hub_imports FOR INSERT
  WITH CHECK (
    app_is_admin()
    OR (app_ws_role(workspace_id) IN ('owner', 'admin', 'member') AND created_by = app_user_id())
  );
CREATE POLICY hub_imports_update ON hub_imports FOR UPDATE
  USING (app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin', 'member'))
  WITH CHECK (app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin', 'member'));
CREATE POLICY hub_imports_delete ON hub_imports FOR DELETE
  USING (app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin', 'member'));
""" + "".join(
    f"""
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
    for _t in WORKSPACE_TABLES
)


def downgrade() -> None:
    op.drop_table("hub_library_items")
    op.drop_index("hub_imports_ws_created_idx", table_name="hub_imports")
    op.drop_table("hub_imports")
    op.drop_table("hub_installed_packages")
    op.drop_table("hub_publishers")
    op.drop_table("hub_sources")
