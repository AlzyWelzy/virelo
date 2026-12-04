# SPDX-License-Identifier: AGPL-3.0-or-later
"""Identity: external sign-in providers (OIDC / OAuth), linked identities and passkeys (WebAuthn).

Row-level security (migration auth_01):
- identity_providers: anyone may read enabled providers (the sign-in page needs them); only
  administrators see disabled ones or change anything. The client secret is stored encrypted.
- user_identities, passkeys: a user sees and changes only their own rows; administrators see all.
  Sign-in looks an identity up before the user is known through the narrow SECURITY DEFINER function
  app_identity_user(provider, issuer, subject), which returns only the owning user's id.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Index, LargeBinary, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from virelo.db.models import Base, Timestamped, _enum, new_id


class ProviderKind(str, enum.Enum):
    oidc = "oidc"
    google = "google"
    microsoft = "microsoft"
    github = "github"


class IdentityProvider(Timestamped, Base):
    __tablename__ = "identity_providers"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    slug: Mapped[str] = mapped_column(String(40), unique=True)
    kind: Mapped[ProviderKind] = mapped_column(_enum(ProviderKind, "identity_provider_kind"))
    display_name: Mapped[str] = mapped_column(String(100))
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    client_id: Mapped[str] = mapped_column(String(500), default="")
    client_secret_enc: Mapped[bytes | None] = mapped_column(LargeBinary)
    # Generic OIDC: the issuer URL (discovery is <issuer>/.well-known/openid-configuration).
    issuer: Mapped[str] = mapped_column(String(500), default="")
    # Microsoft Entra: tenant id or "common" / "organizations" / "consumers".
    tenant: Mapped[str] = mapped_column(String(100), default="")
    scopes: Mapped[str] = mapped_column(String(500), default="")
    allowed_domains: Mapped[list[Any]] = mapped_column(default=list, server_default=text("'[]'::jsonb"))
    # Treat the provider's email addresses as verified even without an email_verified claim. Only allowed
    # for generic OIDC and single-tenant Microsoft apps (never common / organizations / consumers).
    trust_email: Mapped[bool] = mapped_column(Boolean, default=False)
    # A verified address may sign in to (and link to) an existing account with that address. Off by default
    # for OIDC and Microsoft, on for Google and GitHub; never applies to administrator accounts.
    match_by_email: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class UserIdentity(Timestamped, Base):
    __tablename__ = "user_identities"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    provider_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("identity_providers.id", ondelete="CASCADE"))
    # The token's validated `iss` (for Microsoft it contains the tenant id). A subject is only unique
    # within its issuer, so changing a provider's issuer or tenant leaves old links unmatched.
    issuer: Mapped[str] = mapped_column(String(500), default="")
    subject: Mapped[str] = mapped_column(String(255))
    email: Mapped[str] = mapped_column(String(320), default="")
    email_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    display_name: Mapped[str] = mapped_column(String(200), default="")
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        Index("user_identities_provider_issuer_subject_key", "provider_id", "issuer", "subject", unique=True),
    )


class Passkey(Timestamped, Base):
    __tablename__ = "passkeys"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    credential_id: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    public_key: Mapped[bytes] = mapped_column(LargeBinary)  # COSE-encoded public key
    sign_count: Mapped[int] = mapped_column(BigInteger, default=0)
    name: Mapped[str] = mapped_column(String(100))
    aaguid: Mapped[str] = mapped_column(String(36), default="")
    transports: Mapped[list[Any]] = mapped_column(default=list, server_default=text("'[]'::jsonb"))
    backed_up: Mapped[bool] = mapped_column(Boolean, default=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


__all__ = ["IdentityProvider", "Passkey", "ProviderKind", "UserIdentity"]
