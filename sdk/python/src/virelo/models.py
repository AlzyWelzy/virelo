# SPDX-License-Identifier: AGPL-3.0-or-later
"""Typed views of API responses.

Every model keeps the full response in `.raw`, so fields added by newer servers are never lost, and unknown
fields never break parsing.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from typing import Any, ClassVar, TypeVar

M = TypeVar("M", bound="Model")


@dataclass
class Model:
    raw: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_dict(cls: type[M], data: dict[str, Any]) -> M:
        names = {f.name for f in dataclasses.fields(cls)} - {"raw"}
        kwargs = {k: v for k, v in data.items() if k in names}
        obj = cls(**kwargs)
        obj.raw = data
        return obj

    @classmethod
    def from_list(cls: type[M], items: list[dict[str, Any]]) -> list[M]:
        return [cls.from_dict(i) for i in items]


# ---------------------------------------------------------------------------- account and workspaces


@dataclass
class User(Model):
    id: str = ""
    email: str = ""
    name: str = ""
    status: str = ""
    is_superadmin: bool = False


@dataclass
class Workspace(Model):
    id: str = ""
    name: str = ""
    role: str | None = None
    created_at: str | None = None
    member_count: int | None = None


@dataclass
class Me(Model):
    user: User = field(default_factory=User)
    workspaces: list[Workspace] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Me:
        obj = cls(
            user=User.from_dict(data.get("user") or {}),
            workspaces=Workspace.from_list(data.get("workspaces") or []),
        )
        obj.raw = data
        return obj


# ---------------------------------------------------------------------------- chat


@dataclass
class Conversation(Model):
    id: str = ""
    workspace_id: str = ""
    title: str = ""
    created_at: str | None = None
    updated_at: str | None = None


@dataclass
class Message(Model):
    id: str = ""
    role: str = ""
    content: str = ""
    parts: list[dict[str, Any]] | None = None
    run_id: str | None = None
    created_at: str | None = None


@dataclass
class Run(Model):
    TERMINAL: ClassVar[tuple[str, ...]] = ("succeeded", "failed", "cancelled")

    id: str = ""
    conversation_id: str | None = None
    status: str = ""
    model: str = ""
    usage: dict[str, Any] | None = None
    error: str | None = None
    created_at: str | None = None
    started_at: str | None = None
    finished_at: str | None = None

    @property
    def done(self) -> bool:
        return self.status in self.TERMINAL


@dataclass
class RunEvent(Model):
    """One streamed event of an agent run.

    `type` is one of `text`, `thinking`, `tool_call`, `tool_result`, `model_done`, `notice` or `done`.
    For `text` and `thinking`, `delta` holds the new text; `done` carries the final `run`.
    """

    type: str = ""
    delta: str = ""
    id: str | None = None
    name: str | None = None
    args: Any = None
    content: str | None = None
    message: str | None = None
    event_id: str | None = None

    @property
    def run(self) -> Run | None:
        r = self.raw.get("run")
        return Run.from_dict(r) if isinstance(r, dict) else None


@dataclass
class ConversationDetail(Conversation):
    messages: list[Message] = field(default_factory=list)
    active_runs: list[Run] = field(default_factory=list)
    failed_runs: list[Run] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ConversationDetail:
        obj = cls(
            id=data.get("id", ""),
            workspace_id=data.get("workspace_id", ""),
            title=data.get("title", ""),
            created_at=data.get("created_at"),
            updated_at=data.get("updated_at"),
            messages=Message.from_list(data.get("messages") or []),
            active_runs=Run.from_list(data.get("active_runs") or []),
            failed_runs=Run.from_list(data.get("failed_runs") or []),
        )
        obj.raw = data
        return obj


@dataclass
class ChatResult:
    """The outcome of `chat.ask()`."""

    conversation_id: str
    run: Run
    answer: str
    events: list[RunEvent] = field(default_factory=list, repr=False)

    @property
    def ok(self) -> bool:
        return self.run.status == "succeeded"


# ---------------------------------------------------------------------------- files


@dataclass
class Asset(Model):
    id: str = ""
    workspace_id: str = ""
    kind: str = ""
    name: str = ""
    mime: str = ""
    size_bytes: int = 0
    sha256: str = ""
    source: str = ""
    provenance: dict[str, Any] | None = None
    meta: dict[str, Any] | None = None
    parent_id: str | None = None
    job_id: str | None = None
    created_by: str | None = None
    created_at: str | None = None
    url: str = ""


@dataclass
class Upload(Model):
    id: str = ""
    name: str = ""
    size_bytes: int = 0
    part_size: int = 0
    part_count: int = 0
    parts_received: list[int] = field(default_factory=list)


# ---------------------------------------------------------------------------- jobs


@dataclass
class Job(Model):
    TERMINAL: ClassVar[tuple[str, ...]] = ("succeeded", "failed", "cancelled")

    id: str = ""
    workspace_id: str = ""
    kind: str = ""
    status: str = ""
    priority: int = 3
    queue: str = ""
    input: dict[str, Any] | None = None
    output: dict[str, Any] | None = None
    progress: float = 0.0
    error: str | None = None
    created_by: str | None = None
    created_at: str | None = None
    started_at: str | None = None
    finished_at: str | None = None

    @property
    def done(self) -> bool:
        return self.status in self.TERMINAL


@dataclass
class JobKind(Model):
    kind: str = ""
    queue: str = ""
    about: str = ""
    input_schema: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------- knowledge


@dataclass
class Collection(Model):
    id: str = ""
    workspace_id: str = ""
    name: str = ""
    description: str = ""
    documents: int | None = None
    created_at: str | None = None


@dataclass
class Document(Model):
    id: str = ""
    collection_id: str = ""
    asset_id: str | None = None
    title: str = ""
    source_url: str = ""
    status: str = ""
    error: str = ""
    chunk_count: int = 0
    version: int = 1
    meta: dict[str, Any] | None = None
    created_at: str | None = None
    job_id: str | None = None


@dataclass
class Chunk(Model):
    id: int | str = 0
    seq: int = 0
    text: str = ""
    meta: dict[str, Any] | None = None


@dataclass
class SearchHit(Model):
    chunk_id: int | str = 0
    document_id: str = ""
    document_title: str = ""
    collection_id: str = ""
    text: str = ""
    meta: dict[str, Any] | None = None
    score: float = 0.0
    source_url: str = ""
    citation: str = ""


# ---------------------------------------------------------------------------- webhooks and events


@dataclass
class Webhook(Model):
    id: str = ""
    workspace_id: str = ""
    name: str = ""
    url: str = ""
    events: list[str] = field(default_factory=list)
    active: bool = True
    disabled_reason: str = ""
    failure_count: int = 0
    secret_hint: str = ""
    last_success_at: str | None = None
    last_failure_at: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    # Only present in the responses of create and rotate-secret; store it, it is never shown again.
    secret: str | None = field(default=None, repr=False)


@dataclass
class WebhookDelivery(Model):
    id: str = ""
    webhook_id: str = ""
    event_id: str | None = None
    event_type: str = ""
    status: str = ""
    attempts: int = 0
    max_attempts: int = 1
    response_status: int | None = None
    error: str = ""
    duration_ms: int | None = None
    redelivery_of: str | None = None
    created_at: str | None = None
    last_attempt_at: str | None = None
    next_attempt_at: str | None = None
    finished_at: str | None = None
    payload: dict[str, Any] | None = None
    response_body: str | None = None


@dataclass
class EventType(Model):
    type: str = ""
    description: str = ""


@dataclass
class Event(Model):
    """A workspace event, as delivered to webhooks and listed by `events.list()`."""

    id: str = ""
    type: str = ""
    created_at: str = ""
    workspace_id: str = ""
    data: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------- coding projects and sessions


@dataclass
class CodeProject(Model):
    id: str = ""
    workspace_id: str = ""
    name: str = ""
    description: str = ""
    status: str = ""
    error: str | None = None
    default_branch: str | None = None
    github_repo: str | None = None
    created_at: str | None = None
    updated_at: str | None = None


@dataclass
class CodeSession(Model):
    """A coding session: the agent's own conversation and git worktree on its own branch.

    `latest_run` is the conversation's most recent turn; `worktree` (from `get_session` only) tells whether the
    worktree is there, its HEAD and whether it has uncommitted changes."""

    id: str = ""
    workspace_id: str = ""
    project_id: str = ""
    conversation_id: str = ""
    title: str = ""
    branch: str = ""
    base_branch: str = ""
    base_commit: str = ""
    status: str = ""
    forked_from: str | None = None
    created_by: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    archived_at: str | None = None
    worktree: dict[str, Any] | None = None

    @property
    def latest_run(self) -> Run | None:
        r = self.raw.get("latest_run")
        return Run.from_dict(r) if isinstance(r, dict) else None


@dataclass
class Checkpoint(Model):
    """A saved state of a session's files. `unchanged` is True when saving found nothing new since the last one
    (that one is returned)."""

    id: str = ""
    sha: str = ""
    at: str | None = None
    message: str = ""
    unchanged: bool | None = None


@dataclass
class TeamTask(Model):
    """One agent's task in a coding team (docs/CODING_TEAMS.md).

    `status`: pending, running, reviewing, approved, merging, merged, blocked, failed or cancelled. `owns` are
    the path patterns of the files it may change; `session_id` and `branch` are its coding session's."""

    id: str = ""
    key: str = ""
    position: int = 0
    role: str = ""
    title: str = ""
    instructions: str = ""
    acceptance: str = ""
    owns: list[str] = field(default_factory=list)
    depends_on: list[str] = field(default_factory=list)
    status: str = ""
    session_id: str | None = None
    branch: str | None = None
    run_id: str | None = None
    rounds: int = 0
    retries: int = 0
    attempts: int = 1
    candidates: list[dict[str, Any]] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    violations: list[str] = field(default_factory=list)
    review: dict[str, Any] = field(default_factory=dict)
    result: str = ""
    merged_commit: str = ""
    error: str = ""
    started_at: str | None = None
    finished_at: str | None = None

    @property
    def latest_run(self) -> Run | None:
        r = self.raw.get("latest_run")
        return Run.from_dict(r) if isinstance(r, dict) else None


@dataclass
class Team(Model):
    """A coding team: several agents on one goal, each task on its own branch, merged into `branch`.

    `status`: planning, planned, running, needs_attention, done, failed or cancelled. `tasks` is filled by
    `team()` (not by `teams()`, which gives `task_counts`). `qa` is the QA report once it ran."""

    TERMINAL: ClassVar[frozenset[str]] = frozenset({"planned", "needs_attention", "done", "failed", "cancelled"})

    id: str = ""
    workspace_id: str = ""
    project_id: str = ""
    title: str = ""
    goal: str = ""
    base_branch: str = ""
    branch: str = ""
    base_commit: str = ""
    status: str = ""
    max_parallel: int = 2
    review: bool = True
    qa_command: str = ""
    integration_session_id: str | None = None
    job_id: str | None = None
    warnings: list[str] = field(default_factory=list)
    qa: dict[str, Any] = field(default_factory=dict)
    models: dict[str, str] = field(default_factory=dict)
    merge: dict[str, Any] = field(default_factory=dict)
    note: str = ""
    error: str = ""
    task_counts: dict[str, int] = field(default_factory=dict)
    created_by: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    finished_at: str | None = None

    @property
    def tasks(self) -> list[TeamTask]:
        return TeamTask.from_list(self.raw.get("tasks") or [])

    @property
    def stopped(self) -> bool:
        """True when the team is not working (it waits for you, finished, failed or was cancelled)."""
        return self.status in self.TERMINAL


@dataclass
class Process(Model):
    """A background process of a coding project or session (docs/PREVIEWS.md)."""

    id: str = ""
    name: str = ""
    command: str = ""
    cwd: str = ""
    running: bool = False
    exit_code: int | None = None
    stopped: bool = False
    started_at: str | None = None
    ended_at: str | None = None
    log_bytes: int = 0


@dataclass
class Port(Model):
    """A TCP port something listens on in a project's sandbox. `reachable`: it listens on 127.0.0.1, ::1 or all
    addresses, so it can be forwarded. `process` is {"id", "name"} when a Virelo process opened it; `mine` when
    that process belongs to the checkout asked about."""

    port: int = 0
    addresses: list[str] = field(default_factory=list)
    reachable: bool = False
    process: dict[str, Any] | None = None
    mine: bool = False
    listening: bool = True


@dataclass
class EnvVar(Model):
    """A project variable. Values are write-only: the API never returns them."""

    name: str = ""
    secret: bool = True
    updated_at: str | None = None
    updated_by: str | None = None
