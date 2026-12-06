# SPDX-License-Identifier: AGPL-3.0-or-later
"""Coding platform: projects (a git repository in a sandbox), conversation links and git credentials.

`code_projects` and `code_conversation_projects` are workspace data protected by row-level security like every
other workspace table. `git_credentials` belong to one user and are visible only to that user (and to system
jobs); the token itself is stored encrypted and is never returned by the API.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from virelo.db.models import EMBED_DIM, Base, Timestamped, new_id

# Project trust settings (code_projects.settings). Defaults are the safe choice.
DEFAULT_PROJECT_SETTINGS: dict[str, Any] = {
    "network": False,  # internet access from the sandbox (also needs the administrator to allow it)
    "command_policy": "open",  # open | allowlist | off
    "allowed_commands": ["python", "python3", "pip", "pytest", "node", "npm", "npx", "make", "ls", "cat"],
}


class CodeProject(Timestamped, Base):
    __tablename__ = "code_projects"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    # {"type": "empty" | "template" | "git", "template": ..., "url": ..., "branch": ..., "github": bool}
    source: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default=text("'{}'::jsonb"))
    status: Mapped[str] = mapped_column(String(20), default="creating")  # creating | ready | failed
    error: Mapped[str] = mapped_column(Text, default="")
    default_branch: Mapped[str] = mapped_column(String(200), default="main")
    github_repo: Mapped[str] = mapped_column(String(200), default="")  # "owner/name" when linked to GitHub
    settings: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default=text("'{}'::jsonb"))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        Index("code_projects_ws_created_idx", "workspace_id", "created_at"),
        UniqueConstraint("id", "workspace_id", name="code_projects_id_ws_key"),
    )


class CodeConversationLink(Base):
    """A conversation attached to a project: the coder specialist works on that project."""

    __tablename__ = "code_conversation_projects"
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), primary_key=True
    )
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    project_id: Mapped[uuid.UUID] = mapped_column()
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        # The project must be in the same workspace as the link (and so as the conversation, see the RLS policy).
        ForeignKeyConstraint(
            ["project_id", "workspace_id"],
            ["code_projects.id", "code_projects.workspace_id"],
            ondelete="CASCADE",
            name="code_conv_project_ws_fkey",
        ),
        Index("code_conv_project_idx", "project_id"),
    )


class GitCredential(Timestamped, Base):
    """A user's personal access token for a git host (GitHub). Encrypted at rest; never returned."""

    __tablename__ = "git_credentials"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    provider: Mapped[str] = mapped_column(String(20), default="github")
    login: Mapped[str] = mapped_column(String(200), default="")
    token_enc: Mapped[bytes] = mapped_column(LargeBinary)
    token_hint: Mapped[str] = mapped_column(String(20), default="")
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (UniqueConstraint("user_id", "provider", name="git_credentials_user_provider_key"),)


class CodeChunk(Base):
    """One embedded chunk of a project file for semantic code search (migration coding_02). No text is kept."""

    __tablename__ = "code_chunks"
    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    project_id: Mapped[uuid.UUID] = mapped_column()
    path: Mapped[str] = mapped_column(Text)
    file_sha: Mapped[str] = mapped_column(String(64))
    start_line: Mapped[int] = mapped_column(Integer)
    end_line: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(Text)
    embedding: Mapped[Any] = mapped_column(Vector(EMBED_DIM), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        ForeignKeyConstraint(
            ["project_id", "workspace_id"],
            ["code_projects.id", "code_projects.workspace_id"],
            ondelete="CASCADE",
            name="code_chunks_project_ws_fkey",
        ),
        Index("code_chunks_project_path_idx", "project_id", "path"),
    )
