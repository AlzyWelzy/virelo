# SPDX-License-Identifier: AGPL-3.0-or-later
"""Voice profiles: consented reference recordings for Qwen3-TTS voice cloning.

Revision ID: voice_01
Revises: workspaceui_02
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "voice_01"
down_revision = "workspaceui_02"
branch_labels = None
depends_on = None

UUID = pg.UUID(as_uuid=True)


def _fk(name: str, table: str, ondelete: str = "CASCADE", nullable: bool = True) -> sa.Column:
    return sa.Column(name, UUID, sa.ForeignKey(f"{table}.id", ondelete=ondelete), nullable=nullable)


def upgrade() -> None:
    op.create_table(
        "voice_profiles",
        sa.Column("id", UUID, primary_key=True),
        _fk("workspace_id", "workspaces", nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("description", sa.Text, server_default="", nullable=False),
        sa.Column("speaker_name", sa.String(200), nullable=False),
        sa.Column("consent_basis", sa.String(20), nullable=False),
        sa.Column("consent_statement", sa.Text, nullable=False),
        sa.Column("consent_version", sa.Integer, server_default="1", nullable=False),
        sa.Column("consent_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        _fk("consented_by", "users", "SET NULL"),
        _fk("reference_asset_id", "assets", "SET NULL"),
        sa.Column("reference_text", sa.Text, server_default="", nullable=False),
        sa.Column("language", sa.String(10), server_default="", nullable=False),
        _fk("spoken_consent_asset_id", "assets", "SET NULL"),
        sa.Column("spoken_consent_phrase", sa.Text, server_default="", nullable=False),
        sa.Column("status", sa.String(20), server_default="pending", nullable=False),
        sa.Column("verification", pg.JSONB, server_default=sa.text("'{}'::jsonb"), nullable=False),
        _fk("created_by", "users", "SET NULL"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("consent_basis IN ('self', 'permission')", name="voice_profiles_basis"),
        sa.CheckConstraint("status IN ('pending', 'ready', 'failed')", name="voice_profiles_status"),
        sa.CheckConstraint(
            "length(btrim(consent_statement)) > 0 AND length(btrim(speaker_name)) > 0",
            name="voice_profiles_consent",
        ),
    )
    op.create_index("voice_profiles_ws_idx", "voice_profiles", ["workspace_id", "name"])
    op.execute(RLS_SQL)
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON voice_profiles TO virelo_app")


WRITERS = "('owner', 'admin', 'member')"

RLS_SQL = f"""
CREATE OR REPLACE FUNCTION voice_profiles_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NOT app_is_admin() THEN
      -- Consent is given by the user who creates the profile, now; the system decides the status.
      IF NEW.consented_by IS DISTINCT FROM app_user_id() OR NEW.created_by IS DISTINCT FROM app_user_id() THEN
        RAISE EXCEPTION 'consent must be given by the user creating the voice profile' USING ERRCODE = '42501';
      END IF;
      NEW.consent_at := now();
      NEW.status := 'pending';
      NEW.verification := '{{}}'::jsonb;
      NEW.last_used_at := NULL;
    END IF;
    IF NEW.reference_asset_id IS NULL THEN
      RAISE EXCEPTION 'a voice profile needs a reference recording' USING ERRCODE = '23514';
    END IF;
  ELSE
    IF NEW.workspace_id <> OLD.workspace_id OR NEW.speaker_name <> OLD.speaker_name
       OR NEW.consent_basis <> OLD.consent_basis OR NEW.consent_statement <> OLD.consent_statement
       OR NEW.consent_version <> OLD.consent_version OR NEW.consent_at <> OLD.consent_at
       OR NEW.consented_by IS DISTINCT FROM OLD.consented_by
       OR NEW.created_by IS DISTINCT FROM OLD.created_by
       OR NEW.spoken_consent_phrase <> OLD.spoken_consent_phrase
       -- a recording may only disappear (its file was deleted), never be swapped
       OR (NEW.reference_asset_id IS NOT NULL AND NEW.reference_asset_id IS DISTINCT FROM OLD.reference_asset_id)
       OR (NEW.spoken_consent_asset_id IS NOT NULL
           AND NEW.spoken_consent_asset_id IS DISTINCT FROM OLD.spoken_consent_asset_id)
    THEN
      RAISE EXCEPTION 'the consent, speaker and recordings of a voice profile cannot be changed'
        USING ERRCODE = '42501';
    END IF;
    IF NOT app_is_admin() AND (NEW.status <> OLD.status OR NEW.verification <> OLD.verification
                               OR NEW.reference_text <> OLD.reference_text
                               OR NEW.last_used_at IS DISTINCT FROM OLD.last_used_at) THEN
      RAISE EXCEPTION 'only the system can change the status of a voice profile' USING ERRCODE = '42501';
    END IF;
  END IF;
  IF (NEW.reference_asset_id IS NOT NULL AND (TG_OP = 'INSERT' OR NEW.reference_asset_id IS DISTINCT FROM OLD.reference_asset_id)
      AND NOT EXISTS (SELECT 1 FROM assets a WHERE a.id = NEW.reference_asset_id AND a.workspace_id = NEW.workspace_id))
     OR (NEW.spoken_consent_asset_id IS NOT NULL
         AND (TG_OP = 'INSERT' OR NEW.spoken_consent_asset_id IS DISTINCT FROM OLD.spoken_consent_asset_id)
         AND NOT EXISTS (SELECT 1 FROM assets a WHERE a.id = NEW.spoken_consent_asset_id
                         AND a.workspace_id = NEW.workspace_id))
  THEN
    RAISE EXCEPTION 'a recording of the voice profile is not in this workspace' USING ERRCODE = '42501';
  END IF;
  RETURN NEW;
END $$;

CREATE TRIGGER voice_profiles_guard BEFORE INSERT OR UPDATE ON voice_profiles
  FOR EACH ROW EXECUTE FUNCTION voice_profiles_guard();
ALTER TABLE voice_profiles ENABLE ROW LEVEL SECURITY;
CREATE POLICY voice_profiles_read ON voice_profiles FOR SELECT
  USING (app_is_admin() OR app_ws_role(workspace_id) IS NOT NULL);
CREATE POLICY voice_profiles_insert ON voice_profiles FOR INSERT
  WITH CHECK (app_is_admin() OR (app_ws_role(workspace_id) IN {WRITERS} AND consented_by = app_user_id()));
CREATE POLICY voice_profiles_update ON voice_profiles FOR UPDATE
  USING (app_is_admin() OR app_ws_role(workspace_id) IN {WRITERS})
  WITH CHECK (app_is_admin() OR app_ws_role(workspace_id) IN {WRITERS});
CREATE POLICY voice_profiles_delete ON voice_profiles FOR DELETE
  USING (app_is_admin() OR app_ws_role(workspace_id) IN {WRITERS});
"""


def downgrade() -> None:
    op.drop_table("voice_profiles")
    op.execute("DROP FUNCTION IF EXISTS voice_profiles_guard()")
