# SPDX-License-Identifier: AGPL-3.0-or-later
"""Automation engine tables: workflow definitions, their immutable versions, runs, per-node steps,
human approvals and write-only workspace secrets.

Every table carries `workspace_id` and is protected by row-level security (migration automation_01):
members read, owners/admins/members write definitions and start runs, viewers are read-only. Run steps,
approval requests and versions are written only by the system (the engine). Secrets are readable only by
workspace writers and changeable only by owners and admins; their values are stored encrypted. Child rows
reference their parent through composite (id, workspace_id) foreign keys, so a row can never point at a
parent in another workspace.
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
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from virelo.db.models import Base, Timestamped, new_id

RUN_STATUSES = ("queued", "running", "waiting", "succeeded", "failed", "cancelled")
STEP_STATUSES = ("pending", "running", "waiting", "succeeded", "failed", "skipped", "cancelled")


class Automation(Timestamped, Base):
    """A workflow definition. The graph itself lives in AutomationVersion; `version` is the current one."""

    __tablename__ = "automations"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    version: Mapped[int] = mapped_column(Integer, default=1)
    # Schedule and webhook triggers fire only while enabled. Manual runs are always possible for writers.
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    # Runs started by a schedule or webhook act as this user (the last writer who saved or enabled it).
    run_as: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    # sha256 of the webhook token; the token itself is shown once and never stored.
    webhook_token_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    webhook_token_hint: Mapped[str] = mapped_column(String(12), default="")
    # Last schedule synchronisation problem, shown in the editor ("" when fine).
    schedule_error: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        Index("automations_ws_idx", "workspace_id", "updated_at"),
        UniqueConstraint("id", "workspace_id", name="automations_id_ws_uniq"),
    )


class AutomationVersion(Base):
    __tablename__ = "automation_versions"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    automation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("automations.id", ondelete="CASCADE"))
    version: Mapped[int] = mapped_column(Integer)
    graph: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default=text("'{}'::jsonb"))
    note: Mapped[str] = mapped_column(String(300), default="")
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("automation_id", "version", name="automation_versions_uniq"),
        ForeignKeyConstraint(
            ["automation_id", "workspace_id"],
            ["automations.id", "automations.workspace_id"],
            ondelete="CASCADE",
            name="automation_versions_auto_ws_fk",
        ),
    )


class AutomationRun(Base):
    __tablename__ = "automation_runs"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    automation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("automations.id", ondelete="CASCADE"))
    version: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), default="queued")
    trigger: Mapped[str] = mapped_column(String(20))  # manual | test | schedule | webhook | rerun
    trigger_node_id: Mapped[str] = mapped_column(String(64), default="")
    trigger_payload: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default=text("'{}'::jsonb"))
    # The user the run acts as: data access (knowledge, members, secrets) uses their row-level security.
    actor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    workflow_id: Mapped[str] = mapped_column(String(200), unique=True)
    rerun_of: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("automation_runs.id", ondelete="SET NULL"))
    error: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        Index("automation_runs_auto_idx", "automation_id", "created_at"),
        Index("automation_runs_ws_status_idx", "workspace_id", "status"),
        UniqueConstraint("id", "workspace_id", name="automation_runs_id_ws_uniq"),
        ForeignKeyConstraint(
            ["automation_id", "workspace_id"],
            ["automations.id", "automations.workspace_id"],
            ondelete="CASCADE",
            name="automation_runs_auto_ws_fk",
        ),
    )


class AutomationStep(Base):
    """One node of one run: its status, rendered inputs, output and error (the run history)."""

    __tablename__ = "automation_steps"
    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("automation_runs.id", ondelete="CASCADE"))
    node_id: Mapped[str] = mapped_column(String(64))
    node_type: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(20), default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    branch: Mapped[str] = mapped_column(String(20), default="")  # the branch a condition/approval chose
    input: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default=text("'{}'::jsonb"))
    output: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default=text("'{}'::jsonb"))
    error: Mapped[str] = mapped_column(Text, default="")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint("run_id", "node_id", name="automation_steps_uniq"),
        ForeignKeyConstraint(
            ["run_id", "workspace_id"],
            ["automation_runs.id", "automation_runs.workspace_id"],
            ondelete="CASCADE",
            name="automation_steps_run_ws_fk",
        ),
    )


class AutomationApproval(Base):
    """A human-in-the-loop decision a run is waiting for."""

    __tablename__ = "automation_approvals"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("automation_runs.id", ondelete="CASCADE"))
    automation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("automations.id", ondelete="CASCADE"))
    node_id: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(
        String(20), default="pending"
    )  # pending|approved|rejected|expired|cancelled
    title: Mapped[str] = mapped_column(String(300), default="")
    message: Mapped[str] = mapped_column(Text, default="")
    # Leads to a high-risk step (graph.approval_is_high_risk): decided by workspace owners and admins only.
    high_risk: Mapped[bool] = mapped_column(default=True, server_default=text("true"))
    decided_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    comment: Mapped[str] = mapped_column(Text, default="")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("run_id", "node_id", name="automation_approvals_uniq"),
        Index("automation_approvals_ws_status_idx", "workspace_id", "status"),
        ForeignKeyConstraint(
            ["run_id", "workspace_id"],
            ["automation_runs.id", "automation_runs.workspace_id"],
            ondelete="CASCADE",
            name="automation_approvals_run_ws_fk",
        ),
        ForeignKeyConstraint(
            ["automation_id", "workspace_id"],
            ["automations.id", "automations.workspace_id"],
            ondelete="CASCADE",
            name="automation_approvals_auto_ws_fk",
        ),
    )


class AutomationSecret(Base):
    """A named, encrypted value HTTP request steps can use as {{ secrets.NAME }}, only towards its allowed
    hosts (exact names or *.domain wildcards). The value is write-only via the API."""

    __tablename__ = "automation_secrets"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(64))
    value_enc: Mapped[bytes] = mapped_column(LargeBinary)
    allowed_hosts: Mapped[list[Any]] = mapped_column(default=list, server_default=text("'[]'::jsonb"))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (UniqueConstraint("workspace_id", "name", name="automation_secrets_uniq"),)


AUTOMATION_TABLES = (
    "automations",
    "automation_versions",
    "automation_runs",
    "automation_steps",
    "automation_approvals",
    "automation_secrets",
)
