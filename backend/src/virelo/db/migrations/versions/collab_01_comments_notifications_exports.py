# SPDX-License-Identifier: AGPL-3.0-or-later
"""Comments, notifications, data exports and account deletion requests.

Revision ID: collab_01
Revises: 0003
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "collab_01"
down_revision = "auth_01"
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


def upgrade() -> None:
    op.create_table(
        "comments",
        sa.Column("id", UUID, primary_key=True),
        _fk("workspace_id", "workspaces", nullable=False),
        _fk("conversation_id", "conversations"),
        _fk("message_id", "messages"),
        _fk("asset_id", "assets"),
        _fk("document_id", "knowledge_documents"),
        _fk("parent_id", "comments"),
        _fk("author_id", "users", "SET NULL"),
        sa.Column("body", sa.Text, nullable=False),
        _json("mentions", "'[]'::jsonb"),
        _now(),
        sa.Column("edited_at", sa.DateTime(timezone=True)),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "num_nonnulls(conversation_id, asset_id, document_id) = 1", name="comments_one_target"
        ),
        sa.CheckConstraint(
            "message_id IS NULL OR conversation_id IS NOT NULL", name="comments_message_in_conv"
        ),
    )
    op.create_index("comments_conv_idx", "comments", ["conversation_id", "created_at"])
    op.create_index("comments_asset_idx", "comments", ["asset_id", "created_at"])
    op.create_index("comments_doc_idx", "comments", ["document_id", "created_at"])
    op.create_index("comments_parent_idx", "comments", ["parent_id"])

    op.create_table(
        "notifications",
        sa.Column("id", UUID, primary_key=True),
        _fk("user_id", "users", nullable=False),
        _fk("workspace_id", "workspaces"),
        sa.Column("type", sa.String(40), nullable=False),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("body", sa.Text, nullable=False),
        sa.Column("link", sa.String(500), nullable=False),
        _fk("actor_id", "users", "SET NULL"),
        _json("data"),
        sa.Column("email_state", sa.String(10), nullable=False),
        sa.Column("read_at", sa.DateTime(timezone=True)),
        _now(),
    )
    op.create_index("notifications_user_idx", "notifications", ["user_id", "created_at"])
    op.create_index(
        "notifications_unread_idx", "notifications", ["user_id"], postgresql_where=sa.text("read_at IS NULL")
    )
    op.create_index(
        "notifications_email_idx",
        "notifications",
        ["email_state"],
        postgresql_where=sa.text("email_state = 'pending'"),
    )

    op.create_table(
        "notification_prefs",
        sa.Column("user_id", UUID, sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        _json("prefs"),
        _now("updated_at"),
    )

    op.create_table(
        "data_exports",
        sa.Column("id", UUID, primary_key=True),
        _fk("user_id", "users", nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        _fk("workspace_id", "workspaces"),
        sa.Column("status", sa.String(20), nullable=False),
        _fk("job_id", "jobs", "SET NULL"),
        sa.Column("storage_key", sa.String(300), nullable=False),
        sa.Column("size_bytes", sa.BigInteger, nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("error", sa.Text, nullable=False),
        _json("stats"),
        sa.Column("link_hash", sa.String(64), nullable=False),
        sa.Column("link_expires_at", sa.DateTime(timezone=True)),
        _now(),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
    )
    op.create_index("data_exports_user_idx", "data_exports", ["user_id", "created_at"])

    op.create_table(
        "account_deletions",
        sa.Column("user_id", UUID, primary_key=True),
        sa.Column("status", sa.String(20), nullable=False),
        _now("requested_at"),
        sa.Column("purge_after", sa.DateTime(timezone=True), nullable=False),
        sa.Column("requested_by", UUID),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        _json("stats"),
    )
    op.create_index("account_deletions_due_idx", "account_deletions", ["status", "purge_after"])

    op.execute(RLS_SQL)
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON comments, notifications, notification_prefs, data_exports, "
        "account_deletions TO virelo_app"
    )


WRITERS = "('owner', 'admin', 'member')"
GRACE_FLOOR = "6 days 23 hours"  # the API schedules 7 days; the database refuses anything much shorter

RLS_SQL = f"""
-- A comment's target must be visible to the writer (RLS applies inside the trigger) and belong to the
-- comment's workspace; a reply must be in the same thread target. Defence in depth for the API checks.
CREATE OR REPLACE FUNCTION collab_comment_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE ws uuid;
BEGIN
  IF NEW.conversation_id IS NOT NULL THEN
    SELECT workspace_id INTO ws FROM conversations WHERE id = NEW.conversation_id;
  ELSIF NEW.asset_id IS NOT NULL THEN
    SELECT workspace_id INTO ws FROM assets WHERE id = NEW.asset_id;
  ELSE
    SELECT workspace_id INTO ws FROM knowledge_documents WHERE id = NEW.document_id;
  END IF;
  IF ws IS NULL OR ws <> NEW.workspace_id THEN
    RAISE EXCEPTION 'comment target is not in this workspace' USING ERRCODE = '42501';
  END IF;
  IF NEW.message_id IS NOT NULL AND NOT EXISTS (
      SELECT 1 FROM messages WHERE id = NEW.message_id AND conversation_id = NEW.conversation_id) THEN
    RAISE EXCEPTION 'message is not in this conversation' USING ERRCODE = '42501';
  END IF;
  -- Authorship is fixed; only the system clears it (ON DELETE SET NULL when an account is purged).
  IF TG_OP = 'UPDATE' AND NEW.author_id IS DISTINCT FROM OLD.author_id AND NEW.author_id IS NOT NULL
     AND NOT app_is_admin() THEN
    RAISE EXCEPTION 'comment author cannot change' USING ERRCODE = '42501';
  END IF;
  IF NEW.parent_id IS NOT NULL AND NOT EXISTS (
      SELECT 1 FROM comments p WHERE p.id = NEW.parent_id AND p.parent_id IS NULL
        AND p.workspace_id = NEW.workspace_id
        AND p.conversation_id IS NOT DISTINCT FROM NEW.conversation_id
        AND p.asset_id IS NOT DISTINCT FROM NEW.asset_id
        AND p.document_id IS NOT DISTINCT FROM NEW.document_id) THEN
    RAISE EXCEPTION 'reply does not belong to this thread' USING ERRCODE = '42501';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER comments_check BEFORE INSERT OR UPDATE OF workspace_id, conversation_id, message_id, asset_id,
  document_id, parent_id, author_id ON comments FOR EACH ROW EXECUTE FUNCTION collab_comment_check();

ALTER TABLE comments ENABLE ROW LEVEL SECURITY;
CREATE POLICY comments_read ON comments FOR SELECT
  USING (app_is_admin() OR app_ws_role(workspace_id) IS NOT NULL);
-- Viewers are read-only; you can only write comments as yourself.
CREATE POLICY comments_insert ON comments FOR INSERT
  WITH CHECK (app_is_admin() OR (app_ws_role(workspace_id) IN {WRITERS} AND author_id = app_user_id()));
-- Authors edit their own comments; workspace owners and admins may moderate (remove) any.
CREATE POLICY comments_update ON comments FOR UPDATE
  USING (app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin')
         OR (author_id = app_user_id() AND app_ws_role(workspace_id) IN {WRITERS}))
  WITH CHECK (app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin')
         OR (author_id = app_user_id() AND app_ws_role(workspace_id) IN {WRITERS}));
CREATE POLICY comments_delete ON comments FOR DELETE
  USING (app_is_admin() OR app_ws_role(workspace_id) IN ('owner', 'admin')
         OR (author_id = app_user_id() AND app_ws_role(workspace_id) IN {WRITERS}));

-- Notifications are private to their recipient and only ever created by the system.
ALTER TABLE notifications ENABLE ROW LEVEL SECURITY;
CREATE POLICY notifications_read ON notifications FOR SELECT USING (app_is_admin() OR user_id = app_user_id());
CREATE POLICY notifications_insert ON notifications FOR INSERT WITH CHECK (app_is_admin());
CREATE POLICY notifications_update ON notifications FOR UPDATE
  USING (app_is_admin() OR user_id = app_user_id()) WITH CHECK (app_is_admin() OR user_id = app_user_id());
CREATE POLICY notifications_delete ON notifications FOR DELETE USING (app_is_admin() OR user_id = app_user_id());

ALTER TABLE notification_prefs ENABLE ROW LEVEL SECURITY;
CREATE POLICY notification_prefs_own ON notification_prefs FOR ALL
  USING (app_is_admin() OR user_id = app_user_id()) WITH CHECK (app_is_admin() OR user_id = app_user_id());

-- Exports are private to whoever asked; workspace exports need an owner or admin of that workspace.
-- A user creates only an empty, queued request; the archive itself (storage key, checksum, ready state) is
-- recorded by the system, and the guard trigger below keeps users from pointing an export at another object.
ALTER TABLE data_exports ENABLE ROW LEVEL SECURITY;
CREATE POLICY data_exports_read ON data_exports FOR SELECT USING (app_is_admin() OR user_id = app_user_id());
CREATE POLICY data_exports_insert ON data_exports FOR INSERT
  WITH CHECK (app_is_admin() OR (user_id = app_user_id() AND status = 'queued' AND storage_key = ''
              AND kind IN ('personal', 'workspace')
              AND ((kind = 'personal' AND workspace_id IS NULL)
                   OR (kind = 'workspace' AND app_ws_role(workspace_id) IN ('owner', 'admin')))));
CREATE POLICY data_exports_update ON data_exports FOR UPDATE
  USING (app_is_admin() OR user_id = app_user_id()) WITH CHECK (app_is_admin() OR user_id = app_user_id());
CREATE POLICY data_exports_delete ON data_exports FOR DELETE USING (app_is_admin() OR user_id = app_user_id());
CREATE OR REPLACE FUNCTION collab_export_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF app_is_admin() THEN
    RETURN NEW;
  END IF;
  IF NEW.user_id IS DISTINCT FROM OLD.user_id OR NEW.kind IS DISTINCT FROM OLD.kind
     OR NEW.workspace_id IS DISTINCT FROM OLD.workspace_id OR NEW.storage_key IS DISTINCT FROM OLD.storage_key
     OR NEW.sha256 IS DISTINCT FROM OLD.sha256 OR NEW.size_bytes IS DISTINCT FROM OLD.size_bytes
     OR NEW.expires_at IS DISTINCT FROM OLD.expires_at OR NEW.stats IS DISTINCT FROM OLD.stats
     OR (NEW.job_id IS DISTINCT FROM OLD.job_id AND OLD.job_id IS NOT NULL)
     OR (NEW.status IS DISTINCT FROM OLD.status AND NOT (OLD.status = 'queued' AND NEW.status = 'failed')) THEN
    RAISE EXCEPTION 'only the system can change an export' USING ERRCODE = '42501';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER data_exports_guard BEFORE UPDATE ON data_exports
  FOR EACH ROW EXECUTE FUNCTION collab_export_guard();

-- A user may request (and, by signing in, cancel) their own deletion; only the system purges.
ALTER TABLE account_deletions ENABLE ROW LEVEL SECURITY;
CREATE POLICY account_deletions_read ON account_deletions FOR SELECT
  USING (app_is_admin() OR user_id = app_user_id());
-- A user's own request always carries the full grace period.
CREATE POLICY account_deletions_insert ON account_deletions FOR INSERT
  WITH CHECK (app_is_admin() OR (user_id = app_user_id() AND requested_by = app_user_id()
              AND status = 'pending' AND purge_after >= now() + interval '{GRACE_FLOOR}'));
CREATE POLICY account_deletions_update ON account_deletions FOR UPDATE
  USING (app_is_admin() OR (user_id = app_user_id() AND status IN ('pending', 'cancelled')))
  WITH CHECK (app_is_admin() OR (user_id = app_user_id() AND (status = 'cancelled'
              OR (status = 'pending' AND purge_after >= now() + interval '{GRACE_FLOOR}'))));
CREATE POLICY account_deletions_delete ON account_deletions FOR DELETE USING (app_is_admin());
"""


def downgrade() -> None:
    for t in ("account_deletions", "data_exports", "notification_prefs", "notifications", "comments"):
        op.drop_table(t)
    op.execute("DROP FUNCTION IF EXISTS collab_comment_check() CASCADE")
    op.execute("DROP FUNCTION IF EXISTS collab_export_guard() CASCADE")
