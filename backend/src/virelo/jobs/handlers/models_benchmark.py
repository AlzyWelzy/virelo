# SPDX-License-Identifier: AGPL-3.0-or-later
"""models.benchmark: measure an installed model on this hardware and store the result in ai_models.benchmark."""

from __future__ import annotations

from datetime import UTC, datetime

from pydantic import BaseModel, Field

from virelo.config import get_settings
from virelo.db import db_session
from virelo.db.models import AIModel, User
from virelo.inference import benchmark as B
from virelo.jobs.base import JobContext, JobFailed, job_kind
from virelo.services.assets import record_usage

SUPPORTED = ("chat", "embedding", "rerank")
HISTORY = 5


class BenchmarkIn(BaseModel):
    model_id: str = Field(max_length=120)
    max_tokens: int = Field(default=256, ge=32, le=2048)
    concurrency: int = Field(default=4, ge=1, le=16)
    repeats: int = Field(default=3, ge=1, le=10)


@job_kind(
    "models.benchmark",
    queue="cpu-default",
    input_model=BenchmarkIn,
    timeout_s=1800,
    max_attempts=1,
    about="Measure a model's latency and throughput on this server (TTFT, tokens/s, embeddings/s)",
    direct=False,  # administrators only: POST /api/admin/models/{id}/benchmark
)
async def benchmark(ctx: JobContext, inp: BenchmarkIn) -> dict:
    async with db_session(is_admin=True) as s:
        # Only administrators may benchmark (it loads the shared GPUs); refuse jobs submitted any other way.
        requester = await s.get(User, ctx.user_id) if ctx.user_id else None
        if requester is None or not requester.is_superadmin:
            raise JobFailed("Only administrators can benchmark models.")
        m = await s.get(AIModel, inp.model_id)
        if m is None:
            raise JobFailed(f"Unknown model {inp.model_id}.")
        if m.status != "installed":
            raise JobFailed("Install the model before benchmarking it.")
        if m.task not in SUPPORTED:
            raise JobFailed(f"Benchmarks for {m.task} models are not available yet.")
        task, repo, gpu = m.task, m.repo, m.gpu
    st = get_settings()
    await ctx.progress(0.05, "checking which model is served")
    try:
        if task == "chat":
            served = await B.served_chat_model()
        else:
            served = await B.served_tei_model(
                st.embed_base_url if task == "embedding" else st.rerank_base_url
            )
    except Exception as e:
        raise JobFailed(f"The {task} service is not reachable: {type(e).__name__}") from e
    if not B.matches_repo(served, repo):
        raise JobFailed(
            f"The {task} service is serving {served!r}, not {repo}. Switch the served model first; a benchmark "
            "only measures the model that is actually running."
        )
    await ctx.progress(0.15, f"benchmarking {task}")
    try:
        if task == "chat":
            results = await B.bench_chat(
                repeats=inp.repeats, max_tokens=inp.max_tokens, concurrency=inp.concurrency
            )
        elif task == "embedding":
            results = await B.bench_embed(repeats=max(inp.repeats, 3))
        else:
            results = await B.bench_rerank(repeats=max(inp.repeats, 3))
    except B.BenchmarkError as e:
        raise JobFailed(str(e)) from e
    record = {
        "task": task,
        "measured_at": datetime.now(UTC).isoformat(),
        "job_id": str(ctx.job_id),
        "served": served,
        "gpu": gpu,
        "results": results,
    }
    async with db_session(is_admin=True) as s:
        m = await s.get(AIModel, inp.model_id)
        if m is None:
            raise JobFailed("The model was removed during the benchmark.")
        prev = dict(m.benchmark or {})
        history = [h for h in (prev.get("history") or []) if isinstance(h, dict)]
        if prev.get("latest"):
            history = [prev["latest"], *history][:HISTORY]
        # Keep any hand-recorded notes (earlier releases stored free-form results here).
        m.benchmark = {**{k: v for k, v in prev.items() if k not in ("latest", "history")}, "latest": record}
        m.benchmark["history"] = history
        if task == "chat" and results.get("tokens_generated"):
            await record_usage(
                s,
                workspace_id=ctx.workspace_id,
                user_id=ctx.user_id,
                kind="llm_tokens",
                quantity=results["tokens_generated"],
                unit="tokens",
                model=st.llm_model,
                job_id=ctx.job_id,
            )
    return {"model_id": inp.model_id, **record}
