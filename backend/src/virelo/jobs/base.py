# SPDX-License-Identifier: AGPL-3.0-or-later
"""Job kinds, the context handed to handlers, and the registry.

A job kind declares which *resource queue* runs it. Each queue is a Temporal task queue served by a
worker with a fixed concurrency, which is how GPU access is scheduled: `gpu1-media` runs one heavy
image/video job at a time, `gpu1-speech` a couple of speech jobs, CPU queues more. Adding a GPU node means
starting another worker that serves that node's queues; nothing else changes.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel
from temporalio import activity

QUEUES: dict[str, dict[str, Any]] = {
    # name: concurrency, description
    "gpu1-media": {"concurrency": 1, "resource": "gpu:1", "about": "image and video generation"},
    "gpu1-speech": {"concurrency": 2, "resource": "gpu:1", "about": "text-to-speech and transcription"},
    "gpu1-embed": {"concurrency": 4, "resource": "gpu:1", "about": "embeddings and reranking"},
    "cpu-media": {"concurrency": 2, "resource": "cpu", "about": "FFmpeg rendering, conversions"},
    "cpu-default": {"concurrency": 8, "resource": "cpu", "about": "document parsing, ingestion"},
    "downloads": {"concurrency": 1, "resource": "network", "about": "model downloads (one at a time)"},
}


@dataclass
class JobContext:
    job_id: uuid.UUID
    workspace_id: uuid.UUID
    user_id: uuid.UUID | None
    kind: str
    input: dict[str, Any]
    started: float = field(default_factory=time.monotonic)
    progress_cb: Callable[[float, str], Awaitable[None]] | None = None

    async def progress(self, fraction: float, note: str = "") -> None:
        """Report progress (0..1); also heartbeats so a dead worker is detected quickly."""
        activity.heartbeat({"progress": fraction, "note": note})
        if self.progress_cb:
            await self.progress_cb(max(0.0, min(1.0, fraction)), note)

    def heartbeat(self, note: str = "") -> None:
        activity.heartbeat({"note": note})

    @property
    def elapsed(self) -> float:
        return time.monotonic() - self.started


Handler = Callable[[JobContext, Any], Awaitable[dict[str, Any]]]


@dataclass
class JobKind:
    name: str
    queue: str
    input_model: type[BaseModel]
    handler: Handler
    timeout_s: int = 1800
    max_attempts: int = 3
    about: str = ""
    # quota key and how to measure one job's consumption from its validated input
    quota: str = ""
    cost: Callable[[Any], float] = lambda _inp: 1.0
    # Called (with the validated input, status and error) when a job ends without succeeding, however it
    # ended: handler error, retries exhausted, timeout, worker loss or cancellation. Keeps related rows
    # (for example a knowledge document) from being stuck in a "processing" state.
    on_unsuccessful: Callable[[Any, str, str], Awaitable[None]] | None = None
    # False: only the feature's own endpoint starts these jobs (it checks permissions and creates related rows);
    # the generic POST /workspaces/{id}/jobs refuses them.
    direct: bool = True


KINDS: dict[str, JobKind] = {}

# The workspace of the job whose on_unsuccessful hook is running (set by the job runtime). Hooks run with an
# administrative session and look rows up by an id taken from the job's input, so they must check that the row
# belongs to the job's workspace: a job naming another workspace's row must not mark that row failed.
_ENDING_WORKSPACE: ContextVar[uuid.UUID | None] = ContextVar("virelo_ending_job_workspace", default=None)


# The id of that job: for hooks whose row records the job that runs it (a newer job may have taken over).
_ENDING_JOB: ContextVar[uuid.UUID | None] = ContextVar("virelo_ending_job_id", default=None)


def ending_job_workspace() -> uuid.UUID | None:
    return _ENDING_WORKSPACE.get()


def ending_job_id() -> uuid.UUID | None:
    return _ENDING_JOB.get()


def owned_by_ending_job(row_workspace_id: uuid.UUID | None) -> bool:
    """True if a row (by its workspace id) belongs to the job whose on_unsuccessful hook is running."""
    ws = _ENDING_WORKSPACE.get()
    return ws is not None and row_workspace_id == ws


def job_kind(
    name: str,
    *,
    queue: str,
    input_model: type[BaseModel],
    timeout_s: int = 1800,
    max_attempts: int = 3,
    about: str = "",
    quota: str = "",
    cost: Callable[[Any], float] | None = None,
    on_unsuccessful: Callable[[Any, str, str], Awaitable[None]] | None = None,
    direct: bool = True,
) -> Callable[[Handler], Handler]:
    assert queue in QUEUES, queue

    def deco(fn: Handler) -> Handler:
        KINDS[name] = JobKind(
            name,
            queue,
            input_model,
            fn,
            timeout_s,
            max_attempts,
            about,
            quota,
            cost or (lambda _i: 1.0),
            on_unsuccessful,
            direct,
        )
        return fn

    return deco


def submittable(name: str) -> bool:
    """Whether users may start a job of this kind themselves.

    The one allowlist shared by POST /workspaces/{id}/jobs and automation "Background job" steps: kinds whose
    own endpoint checks permissions or creates related rows (`direct=False`) are refused by both.
    """
    kind = KINDS.get(name)
    return kind is not None and kind.direct


def submittable_kinds() -> list[JobKind]:
    return [k for k in KINDS.values() if k.direct]


def kind_available(kind: JobKind) -> bool:
    """GPU queues have no backing services (ComfyUI, speech) on CPU-only installs."""
    from virelo.config import get_settings

    return not (QUEUES[kind.queue]["resource"].startswith("gpu") and get_settings().gpu_count <= 0)


class JobFailed(Exception):
    """Raise from a handler for a clean, non-retryable failure with a user-facing message."""
