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
    Boolean,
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
    # "" for the project's checkout, or the id of the coding session whose worktree the chunk is from.
    scope: Mapped[str] = mapped_column(String(64), default="", server_default="")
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
        Index("code_chunks_project_scope_path_idx", "project_id", "scope", "path"),
    )


class CodeSession(Base):
    """A coding session (migration coding_03, docs/CODING_SESSIONS.md): an agent conversation working on its own
    branch in its own git worktree of a project, kept on the server so it can be left and resumed from any
    device. Checkpoints are git refs (refs/virelo/checkpoints/<session>/...), not rows."""

    __tablename__ = "code_sessions"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    project_id: Mapped[uuid.UUID] = mapped_column()
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), unique=True
    )
    title: Mapped[str] = mapped_column(String(300))
    branch: Mapped[str] = mapped_column(String(200))
    base_branch: Mapped[str] = mapped_column(String(200))
    base_commit: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(20), default="active")  # active | archived
    forked_from: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("code_sessions.id", ondelete="SET NULL"))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        ForeignKeyConstraint(
            ["project_id", "workspace_id"],
            ["code_projects.id", "code_projects.workspace_id"],
            ondelete="CASCADE",
            name="code_sessions_project_ws_fkey",
        ),
        Index("code_sessions_project_updated_idx", "project_id", "updated_at"),
    )


class CodeTeam(Base):
    """A coding team (migration coding_04, docs/CODING_TEAMS.md): one goal split into tasks, each done by an agent
    in its own coding session, reviewed and merged into the team's integration branch, then checked as a whole."""

    __tablename__ = "code_teams"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    project_id: Mapped[uuid.UUID] = mapped_column()
    title: Mapped[str] = mapped_column(String(300))
    goal: Mapped[str] = mapped_column(Text)
    base_branch: Mapped[str] = mapped_column(String(200))
    branch: Mapped[str] = mapped_column(String(200))  # the integration branch
    base_commit: Mapped[str] = mapped_column(String(64), default="")
    # planning | planned | running | needs_attention | done | failed | cancelled
    status: Mapped[str] = mapped_column(String(20), default="planning")
    max_parallel: Mapped[int] = mapped_column(Integer, default=2)
    review: Mapped[bool] = mapped_column(Boolean, default=True)
    qa_command: Mapped[str] = mapped_column(Text, default="")
    # (integration_session_id, workspace_id) references code_sessions, like the tasks' sessions.
    integration_session_id: Mapped[uuid.UUID | None] = mapped_column()
    job_id: Mapped[uuid.UUID | None] = mapped_column()
    warnings: Mapped[list[Any]] = mapped_column(default=list, server_default=text("'[]'::jsonb"))
    qa: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default=text("'{}'::jsonb"))
    # role (or planner / reviewer / integration) -> "local" or an external model id (migration coding_05)
    models: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default=text("'{}'::jsonb"))
    # the final merge of the team's branch into yours: into, strategy, commit, by, at
    merge: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default=text("'{}'::jsonb"))
    note: Mapped[str] = mapped_column(Text, default="")
    error: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        ForeignKeyConstraint(
            ["project_id", "workspace_id"],
            ["code_projects.id", "code_projects.workspace_id"],
            ondelete="CASCADE",
            name="code_teams_project_ws_fkey",
        ),
        UniqueConstraint("id", "workspace_id", name="code_teams_id_ws_key"),
        Index("code_teams_project_updated_idx", "project_id", "updated_at"),
    )


class CodeTeamTask(Base):
    """One agent's part of a coding team's goal: a role, instructions, the files it owns and the tasks it waits
    for; its coding session, review and merge state (migration coding_04)."""

    __tablename__ = "code_team_tasks"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    team_id: Mapped[uuid.UUID] = mapped_column()
    position: Mapped[int] = mapped_column(Integer)
    key: Mapped[str] = mapped_column(String(40))
    role: Mapped[str] = mapped_column(String(40))
    title: Mapped[str] = mapped_column(String(300))
    instructions: Mapped[str] = mapped_column(Text)
    acceptance: Mapped[str] = mapped_column(Text, default="")
    owns: Mapped[list[Any]] = mapped_column(default=list, server_default=text("'[]'::jsonb"))
    depends_on: Mapped[list[Any]] = mapped_column(default=list, server_default=text("'[]'::jsonb"))
    # pending | running | reviewing | approved | merging | merged | blocked | failed | cancelled
    status: Mapped[str] = mapped_column(String(20), default="pending")
    # (session_id, workspace_id) references code_sessions; deleting the session clears session_id only.
    session_id: Mapped[uuid.UUID | None] = mapped_column()
    run_id: Mapped[uuid.UUID | None] = mapped_column()
    rounds: Mapped[int] = mapped_column(Integer, default=0)
    retries: Mapped[int] = mapped_column(Integer, default=0)
    # agents that try the task at once (1-3), and their sessions until one is chosen (migration coding_05)
    attempts: Mapped[int] = mapped_column(Integer, default=1)
    candidates: Mapped[list[Any]] = mapped_column(default=list, server_default=text("'[]'::jsonb"))
    changed: Mapped[list[Any]] = mapped_column(default=list, server_default=text("'[]'::jsonb"))
    violations: Mapped[list[Any]] = mapped_column(default=list, server_default=text("'[]'::jsonb"))
    review: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default=text("'{}'::jsonb"))
    result: Mapped[str] = mapped_column(Text, default="")
    merged_commit: Mapped[str] = mapped_column(String(64), default="")
    error: Mapped[str] = mapped_column(Text, default="")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        ForeignKeyConstraint(
            ["team_id", "workspace_id"],
            ["code_teams.id", "code_teams.workspace_id"],
            ondelete="CASCADE",
            name="code_team_tasks_team_ws_fkey",
        ),
        UniqueConstraint("team_id", "key", name="code_team_tasks_team_key_key"),
        Index("code_team_tasks_team_idx", "team_id", "position"),
    )


class CodeProjectEnv(Base):
    """An environment variable of a project for commands, terminals and agents (migration coding_03). The value
    is encrypted (purpose `code-env:<project>:<name>`) and never returned; members who can change the project
    can set and remove it, everyone in the workspace sees the names."""

    __tablename__ = "code_project_env"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    project_id: Mapped[uuid.UUID] = mapped_column()
    name: Mapped[str] = mapped_column(String(64))
    value_enc: Mapped[bytes] = mapped_column(LargeBinary)
    secret: Mapped[bool] = mapped_column(default=True)  # masked in command output
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        ForeignKeyConstraint(
            ["project_id", "workspace_id"],
            ["code_projects.id", "code_projects.workspace_id"],
            ondelete="CASCADE",
            name="code_project_env_project_ws_fkey",
        ),
        UniqueConstraint("project_id", "name", name="code_project_env_project_name_key"),
    )
