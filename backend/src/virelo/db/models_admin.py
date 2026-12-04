# SPDX-License-Identifier: AGPL-3.0-or-later
"""Schema for the AI evaluation lab: datasets of test cases, evaluation runs and per-case results.

Every table is workspace-scoped and protected by row-level security (migration admin_01). Child rows carry
their parent's workspace_id and reference the parent through a composite foreign key on (id, workspace_id),
so the database itself refuses a case, run or result whose workspace differs from its parent's.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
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

from virelo.db.models import Base, RunStatus, _enum, new_id


class EvalDataset(Base):
    __tablename__ = "eval_datasets"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("id", "workspace_id", name="eval_datasets_id_ws_key"),
        Index("eval_datasets_ws_idx", "workspace_id", "created_at"),
    )


class EvalCase(Base):
    """One test case: an input, an optional expected answer, automatic checks, a rubric for the judge, tags."""

    __tablename__ = "eval_cases"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    dataset_id: Mapped[uuid.UUID] = mapped_column()
    seq: Mapped[int] = mapped_column(Integer, default=0)
    input: Mapped[str] = mapped_column(Text)
    expected: Mapped[str] = mapped_column(Text, default="")
    rubric: Mapped[str] = mapped_column(Text, default="")
    checks: Mapped[list[Any]] = mapped_column(default=list, server_default=text("'[]'::jsonb"))
    tags: Mapped[list[Any]] = mapped_column(default=list, server_default=text("'[]'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        ForeignKeyConstraint(
            ["dataset_id", "workspace_id"],
            ["eval_datasets.id", "eval_datasets.workspace_id"],
            ondelete="CASCADE",
            name="eval_cases_dataset_fk",
        ),
        UniqueConstraint("id", "workspace_id", name="eval_cases_id_ws_key"),
        Index("eval_cases_dataset_idx", "dataset_id", "seq"),
    )


class EvalRun(Base):
    """One execution of a target (chat agent, a specialist or a knowledge search) over a dataset."""

    __tablename__ = "eval_runs"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    dataset_id: Mapped[uuid.UUID] = mapped_column()
    name: Mapped[str] = mapped_column(String(200), default="")
    # {"type": "chat" | "specialist" | "knowledge", "specialist": ..., "k": ...}
    target: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default=text("'{}'::jsonb"))
    judge: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[RunStatus] = mapped_column(_enum(RunStatus, "run_status"), default=RunStatus.queued)
    job_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"))
    baseline_run_id: Mapped[uuid.UUID | None] = mapped_column()
    # What was evaluated: model, prompt version (hash of the instructions), tool names and versions.
    config: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default=text("'{}'::jsonb"))
    metrics: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default=text("'{}'::jsonb"))
    regression: Mapped[bool | None] = mapped_column(Boolean)
    case_count: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        ForeignKeyConstraint(
            ["dataset_id", "workspace_id"],
            ["eval_datasets.id", "eval_datasets.workspace_id"],
            ondelete="CASCADE",
            name="eval_runs_dataset_fk",
        ),
        UniqueConstraint("id", "workspace_id", name="eval_runs_id_ws_key"),
        Index("eval_runs_ws_idx", "workspace_id", "created_at"),
        Index("eval_runs_dataset_idx", "dataset_id", "created_at"),
    )


class EvalResult(Base):
    """The output and scores of one case in one run. Written by the eval.run job only."""

    __tablename__ = "eval_results"
    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    run_id: Mapped[uuid.UUID] = mapped_column()
    case_id: Mapped[uuid.UUID | None] = mapped_column()
    seq: Mapped[int] = mapped_column(Integer, default=0)
    input: Mapped[str] = mapped_column(Text, default="")
    expected: Mapped[str] = mapped_column(Text, default="")
    tags: Mapped[list[Any]] = mapped_column(default=list, server_default=text("'[]'::jsonb"))
    output: Mapped[str] = mapped_column(Text, default="")
    checks: Mapped[list[Any]] = mapped_column(default=list, server_default=text("'[]'::jsonb"))
    judge: Mapped[dict[str, Any] | None] = mapped_column()
    score: Mapped[float] = mapped_column(Float, default=0.0)
    passed: Mapped[bool] = mapped_column(Boolean, default=False)
    latency_s: Mapped[float] = mapped_column(Float, default=0.0)
    usage: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default=text("'{}'::jsonb"))
    trace: Mapped[list[Any]] = mapped_column(default=list, server_default=text("'[]'::jsonb"))
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        ForeignKeyConstraint(
            ["run_id", "workspace_id"],
            ["eval_runs.id", "eval_runs.workspace_id"],
            ondelete="CASCADE",
            name="eval_results_run_fk",
        ),
        UniqueConstraint("run_id", "case_id", name="eval_results_run_case_key"),
        Index("eval_results_run_idx", "run_id", "seq"),
    )


EVAL_TABLES = ("eval_datasets", "eval_cases", "eval_runs", "eval_results")
