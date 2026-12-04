# SPDX-License-Identifier: AGPL-3.0-or-later
"""Community Hub tables (migration hub_01, docs/COMMUNITY_HUB.md).

Installation-wide (written only by superadmins; readable by signed-in users so they can browse):
- `hub_sources`: Hub indexes (static index.json URLs) and the cached copy of each;
- `hub_publishers`: signing keys seen on this installation and how far they are trusted.

Workspace data (row-level security: members read, owners/admins/members write, viewers read only):
- `hub_installed_packages`: packages installed into a workspace and what they created;
- `hub_imports`: a package being imported (analysis for the preview, decisions, result);
- `hub_library_items`: Studio templates and prompt libraries.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from virelo.db.models import Base, new_id

TRUST_LEVELS = ("own", "trusted", "tofu", "blocked")
IMPORT_STATUSES = ("fetching", "ready", "applying", "applied", "failed", "discarded")
LIBRARY_KINDS = ("studio_template", "prompt_library")


class HubSource(Base):
    __tablename__ = "hub_sources"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    url: Mapped[str] = mapped_column(String(2000), unique=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending | ok | error
    error: Mapped[str] = mapped_column(Text, default="")
    etag: Mapped[str] = mapped_column(String(300), default="")
    last_modified: Mapped[str] = mapped_column(String(100), default="")
    # Normalised package list from the last successful fetch (hub.index.normalise_index).
    packages: Mapped[list[Any]] = mapped_column(default=list, server_default=text("'[]'::jsonb"))
    fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class HubPublisher(Base):
    __tablename__ = "hub_publishers"
    fingerprint: Mapped[str] = mapped_column(String(64), primary_key=True)  # sha256 of the raw ed25519 key
    public_key: Mapped[str] = mapped_column(String(100))  # base64 of the 32-byte key
    name: Mapped[str] = mapped_column(String(200), default="")
    trust: Mapped[str] = mapped_column(String(10), default="tofu")  # own | trusted | tofu | blocked
    note: Mapped[str] = mapped_column(String(500), default="")
    first_package: Mapped[str] = mapped_column(String(64), default="")
    first_seen_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    decided_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class HubInstalledPackage(Base):
    __tablename__ = "hub_installed_packages"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(64))
    version: Mapped[str] = mapped_column(String(64))
    licence: Mapped[str] = mapped_column(String(200))
    author: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    kinds: Mapped[list[Any]] = mapped_column(default=list, server_default=text("'[]'::jsonb"))
    sha256: Mapped[str] = mapped_column(String(64), default="")
    signer_fingerprint: Mapped[str] = mapped_column(String(64), default="")
    signer_name: Mapped[str] = mapped_column(String(200), default="")
    signature_status: Mapped[str] = mapped_column(String(20), default="unsigned")
    source_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("hub_sources.id", ondelete="SET NULL"))
    # [{kind, key, name, target_id}] — what this package created or replaced in the workspace.
    items: Mapped[list[Any]] = mapped_column(default=list, server_default=text("'[]'::jsonb"))
    installed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    installed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (UniqueConstraint("workspace_id", "name", name="hub_installed_ws_name_key"),)


class HubImport(Base):
    __tablename__ = "hub_imports"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String(20), default="ready")
    origin: Mapped[str] = mapped_column(String(10), default="upload")  # upload | index
    source_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("hub_sources.id", ondelete="SET NULL"))
    source_url: Mapped[str] = mapped_column(String(2000), default="")
    filename: Mapped[str] = mapped_column(String(300), default="")
    package_name: Mapped[str] = mapped_column(String(64), default="")
    package_version: Mapped[str] = mapped_column(String(64), default="")
    sha256: Mapped[str] = mapped_column(String(64), default="")
    size_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    # The package bytes, kept in object storage between the preview and the import.
    storage_key: Mapped[str] = mapped_column(String(300), default="")
    analysis: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default=text("'{}'::jsonb"))
    decisions: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default=text("'{}'::jsonb"))
    result: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default=text("'{}'::jsonb"))
    error: Mapped[str] = mapped_column(Text, default="")
    job_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("hub_imports_ws_created_idx", "workspace_id", "created_at"),)


class HubLibraryItem(Base):
    """A Studio template (generation preset) or a prompt library, made in the workspace or installed."""

    __tablename__ = "hub_library_items"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(20))  # studio_template | prompt_library
    slug: Mapped[str] = mapped_column(String(60))
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    data: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default=text("'{}'::jsonb"))
    package_name: Mapped[str] = mapped_column(String(64), default="")
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (UniqueConstraint("workspace_id", "kind", "slug", name="hub_library_ws_kind_slug_key"),)


HUB_WORKSPACE_TABLES = ("hub_installed_packages", "hub_imports", "hub_library_items")
HUB_INSTALLATION_TABLES = ("hub_sources", "hub_publishers")
