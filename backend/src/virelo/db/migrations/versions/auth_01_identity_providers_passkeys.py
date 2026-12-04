# SPDX-License-Identifier: AGPL-3.0-or-later
"""Identity providers (OIDC / OAuth sign-in), linked identities and passkeys.

Revision ID: auth_01
Revises: 0003
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "auth_01"
down_revision = "devplatform_01"
branch_labels = None
depends_on = None

UUID = pg.UUID(as_uuid=True)
JSONB = pg.JSONB
KIND = pg.ENUM("oidc", "google", "microsoft", "github", name="identity_provider_kind", create_type=False)


def _now(name: str = "created_at", nullable: bool = False) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=nullable)


def upgrade() -> None:
    KIND.create(op.get_bind(), checkfirst=True)
    op.create_table(
        "identity_providers",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("slug", sa.String(40), nullable=False, unique=True),
        sa.Column("kind", KIND, nullable=False),
        sa.Column("display_name", sa.String(100), nullable=False),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("client_id", sa.String(500), nullable=False, server_default=""),
        sa.Column("client_secret_enc", sa.LargeBinary),
        sa.Column("issuer", sa.String(500), nullable=False, server_default=""),
        sa.Column("tenant", sa.String(100), nullable=False, server_default=""),
        sa.Column("scopes", sa.String(500), nullable=False, server_default=""),
        sa.Column("allowed_domains", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("trust_email", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("match_by_email", sa.Boolean, nullable=False, server_default=sa.false()),
        _now(),
        _now("updated_at"),
        sa.Column("updated_by", UUID, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.CheckConstraint("slug ~ '^[a-z0-9][a-z0-9-]{1,39}$'", name="identity_providers_slug_check"),
    )
    op.create_table(
        "user_identities",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("user_id", UUID, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column(
            "provider_id", UUID, sa.ForeignKey("identity_providers.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("issuer", sa.String(500), nullable=False, server_default=""),
        sa.Column("subject", sa.String(255), nullable=False),
        sa.Column("email", sa.String(320), nullable=False, server_default=""),
        sa.Column("email_verified", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("display_name", sa.String(200), nullable=False, server_default=""),
        _now(),
        sa.Column("last_login_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_user_identities_user_id", "user_identities", ["user_id"])
    op.create_index(
        "user_identities_provider_issuer_subject_key",
        "user_identities",
        ["provider_id", "issuer", "subject"],
        unique=True,
    )
    op.create_table(
        "passkeys",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("user_id", UUID, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("credential_id", sa.LargeBinary, nullable=False, unique=True),
        sa.Column("public_key", sa.LargeBinary, nullable=False),
        sa.Column("sign_count", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("aaguid", sa.String(36), nullable=False, server_default=""),
        sa.Column("transports", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("backed_up", sa.Boolean, nullable=False, server_default=sa.false()),
        _now(),
        sa.Column("last_used_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_passkeys_user_id", "passkeys", ["user_id"])

    op.execute(RLS_SQL)
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON identity_providers, user_identities, passkeys TO virelo_app"
    )


RLS_SQL = """
-- Installation-wide sign-in configuration: the sign-in page lists enabled providers before anyone is
-- signed in, so enabled rows are readable; disabled rows and every change are for administrators only.
ALTER TABLE identity_providers ENABLE ROW LEVEL SECURITY;
CREATE POLICY identity_providers_read ON identity_providers FOR SELECT USING (enabled OR app_is_admin());
CREATE POLICY identity_providers_insert ON identity_providers FOR INSERT WITH CHECK (app_is_admin());
CREATE POLICY identity_providers_update ON identity_providers FOR UPDATE
  USING (app_is_admin()) WITH CHECK (app_is_admin());
CREATE POLICY identity_providers_delete ON identity_providers FOR DELETE USING (app_is_admin());

-- Per-user credentials: only the owner (or an administrator) can see or change them.
ALTER TABLE user_identities ENABLE ROW LEVEL SECURITY;
CREATE POLICY user_identities_read ON user_identities FOR SELECT
  USING (app_is_admin() OR user_id = app_user_id());
CREATE POLICY user_identities_insert ON user_identities FOR INSERT
  WITH CHECK (app_is_admin() OR user_id = app_user_id());
CREATE POLICY user_identities_update ON user_identities FOR UPDATE
  USING (app_is_admin() OR user_id = app_user_id()) WITH CHECK (app_is_admin() OR user_id = app_user_id());
CREATE POLICY user_identities_delete ON user_identities FOR DELETE
  USING (app_is_admin() OR user_id = app_user_id());

ALTER TABLE passkeys ENABLE ROW LEVEL SECURITY;
CREATE POLICY passkeys_read ON passkeys FOR SELECT USING (app_is_admin() OR user_id = app_user_id());
CREATE POLICY passkeys_insert ON passkeys FOR INSERT WITH CHECK (app_is_admin() OR user_id = app_user_id());
CREATE POLICY passkeys_update ON passkeys FOR UPDATE
  USING (app_is_admin() OR user_id = app_user_id()) WITH CHECK (app_is_admin() OR user_id = app_user_id());
CREATE POLICY passkeys_delete ON passkeys FOR DELETE USING (app_is_admin() OR user_id = app_user_id());

-- Sign-in with an external provider has to find the user who linked (provider, issuer, subject) before
-- anyone is signed in. This returns only that user's id; the identity row itself stays hidden.
-- SECURITY DEFINER: the table is schema-qualified and pg_temp comes last, so no object planted in
-- another schema can stand in for it.
CREATE OR REPLACE FUNCTION app_identity_user(p uuid, iss text, sub text) RETURNS uuid LANGUAGE sql STABLE
  SECURITY DEFINER SET search_path = public, pg_temp AS
  $$ SELECT i.user_id FROM public.user_identities i
     WHERE i.provider_id = p AND i.issuer = iss AND i.subject = sub $$;
REVOKE ALL ON FUNCTION app_identity_user(uuid, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app_identity_user(uuid, text, text) TO virelo_app;
"""


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS app_identity_user(uuid, text, text)")
    op.drop_table("passkeys")
    op.drop_table("user_identities")
    op.drop_table("identity_providers")
    op.execute("DROP TYPE IF EXISTS identity_provider_kind")
