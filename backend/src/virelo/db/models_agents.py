# SPDX-License-Identifier: AGPL-3.0-or-later
"""Custom agents, their versions, departments, conversation bindings, tool approvals and invocation history.

Every table carries `workspace_id` and is protected by row-level security (migration agents_01). Rows that
point at another workspace-scoped row do so through a composite foreign key on (id, workspace_id), so a row
can never link two workspaces, whatever the API does.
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
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from virelo.db.models import Base, Timestamped, new_id


class Agent(Timestamped, Base):
    """A workspace's custom agent. Its behaviour lives in versioned configs (AgentVersion)."""

    __tablename__ = "agents"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    slug: Mapped[str] = mapped_column(String(60))  # the name the supervisor uses to delegate
    name: Mapped[str] = mapped_column(String(120))
    avatar: Mapped[str] = mapped_column(String(16), default="")  # an emoji or up to two letters
    color: Mapped[str] = mapped_column(String(7), default="#5b3fe0")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    delegable: Mapped[bool] = mapped_column(Boolean, default=True)  # the supervisor may delegate to it
    current_version: Mapped[int] = mapped_column(Integer, default=1)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("workspace_id", "slug", name="agents_ws_slug_key"),
        UniqueConstraint("id", "workspace_id", name="agents_id_ws_key"),
    )


class AgentVersion(Base):
    """An immutable snapshot of an agent's behaviour. Rolling back creates a new version with an old config."""

    __tablename__ = "agent_versions"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    agent_id: Mapped[uuid.UUID] = mapped_column()
    version: Mapped[int] = mapped_column(Integer)
    # description, instructions, tools, approval_tools, knowledge_collection_ids, temperature, max_tokens
    config: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default=text("'{}'::jsonb"))
    note: Mapped[str] = mapped_column(String(300), default="")
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        ForeignKeyConstraint(
            ["agent_id", "workspace_id"], ["agents.id", "agents.workspace_id"], ondelete="CASCADE"
        ),
        UniqueConstraint("agent_id", "version", name="agent_versions_agent_version_key"),
    )


class Department(Timestamped, Base):
    """A group of agents under a lead agent. The supervisor can delegate to the department as a whole."""

    __tablename__ = "departments"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    slug: Mapped[str] = mapped_column(String(60))
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default="")
    lead_agent_id: Mapped[uuid.UUID] = mapped_column()
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        ForeignKeyConstraint(["lead_agent_id", "workspace_id"], ["agents.id", "agents.workspace_id"]),
        UniqueConstraint("workspace_id", "slug", name="departments_ws_slug_key"),
        UniqueConstraint("id", "workspace_id", name="departments_id_ws_key"),
    )


class DepartmentMember(Base):
    __tablename__ = "department_members"
    department_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    agent_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        ForeignKeyConstraint(
            ["department_id", "workspace_id"],
            ["departments.id", "departments.workspace_id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["agent_id", "workspace_id"], ["agents.id", "agents.workspace_id"], ondelete="CASCADE"
        ),
    )


class ConversationAgent(Base):
    """Binds a conversation to a custom agent: its turns run that agent instead of the supervisor."""

    __tablename__ = "conversation_agents"
    conversation_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    agent_id: Mapped[uuid.UUID] = mapped_column()
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        ForeignKeyConstraint(
            ["conversation_id", "workspace_id"],
            ["conversations.id", "conversations.workspace_id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["agent_id", "workspace_id"], ["agents.id", "agents.workspace_id"], ondelete="CASCADE"
        ),
        Index("conversation_agents_agent_idx", "agent_id"),
    )


class AgentToolApproval(Base):
    """A tool call waiting for (or decided by) a person. `token` resumes the waiting workflow."""

    __tablename__ = "agent_tool_approvals"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    run_id: Mapped[uuid.UUID] = mapped_column()
    agent_id: Mapped[uuid.UUID | None] = mapped_column()
    agent_name: Mapped[str] = mapped_column(String(120), default="")
    tool_call_id: Mapped[str] = mapped_column(String(200))
    tool_name: Mapped[str] = mapped_column(String(100))
    args: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default=text("'{}'::jsonb"))
    token: Mapped[str] = mapped_column(String(300))
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending|approved|denied|expired
    # A high-risk tool (registry risk "high"): decided by workspace owners and admins only.
    high_risk: Mapped[bool] = mapped_column(default=True, server_default=text("true"))
    note: Mapped[str] = mapped_column(String(500), default="")
    decided_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        ForeignKeyConstraint(
            ["run_id", "workspace_id"], ["runs.id", "runs.workspace_id"], ondelete="CASCADE"
        ),
        ForeignKeyConstraint(
            ["agent_id", "workspace_id"], ["agents.id", "agents.workspace_id"], ondelete="CASCADE"
        ),
        UniqueConstraint("token", "tool_call_id", name="agent_tool_approvals_token_call_key"),
        Index("agent_tool_approvals_run_idx", "run_id", "status"),
    )


class AgentInvocation(Base):
    """One run of an agent: a chat turn, a delegation from the supervisor or a department assignment.

    Feeds the workforce dashboard. Built-in agents have no agent_id; agent_key names them ("supervisor",
    "researcher", ...).
    """

    __tablename__ = "agent_invocations"
    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    agent_id: Mapped[uuid.UUID | None] = mapped_column()
    agent_key: Mapped[str] = mapped_column(String(80))
    agent_name: Mapped[str] = mapped_column(String(120), default="")
    agent_version: Mapped[int] = mapped_column(Integer, default=0)
    mode: Mapped[str] = mapped_column(String(20))  # chat | delegation | department | assignment
    run_id: Mapped[uuid.UUID | None] = mapped_column()
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(String(20))  # succeeded | failed | cancelled
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    requests: Mapped[int] = mapped_column(Integer, default=0)
    tool_calls: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        ForeignKeyConstraint(
            ["agent_id", "workspace_id"], ["agents.id", "agents.workspace_id"], ondelete="CASCADE"
        ),
        Index("agent_invocations_ws_at_idx", "workspace_id", "created_at"),
        Index("agent_invocations_agent_idx", "workspace_id", "agent_key", "created_at"),
    )


AGENT_TABLES = (
    "agents",
    "agent_versions",
    "departments",
    "department_members",
    "conversation_agents",
    "agent_tool_approvals",
    "agent_invocations",
)
