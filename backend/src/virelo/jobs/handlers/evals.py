# SPDX-License-Identifier: AGPL-3.0-or-later
"""eval.run: execute an evaluation run (a target over a dataset), score every case and aggregate the results.

The run acts as the user who started it (their row-level security applies to the cases it reads and to every
tool call of the agent under test). Results are written in the system context, one row per case, so a retried
job after a worker crash resumes where it stopped instead of starting over.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from typing import Any

from pydantic import BaseModel
from sqlalchemy import func, select

from virelo.byok.catalog import split_usage
from virelo.config import get_settings
from virelo.db import db_session
from virelo.db.models import Job, RunStatus, User, UserStatus, WorkspaceMember, WorkspaceRole
from virelo.db.models_admin import EvalCase, EvalResult, EvalRun
from virelo.evals import metrics as M
from virelo.evals.scoring import effective_checks, run_check, score_case
from virelo.evals.targets import Target, describe, load_agent, run_target
from virelo.jobs.base import JobContext, JobFailed, job_kind, owned_by_ending_job
from virelo.services.assets import record_usage
from virelo.services.quotas import daily_tokens_left
from virelo.workflows.activities import storable

MAX_RUN_CASES = 500
WRITERS = (WorkspaceRole.owner, WorkspaceRole.admin, WorkspaceRole.member)


class EvalRunIn(BaseModel):
    run_id: uuid.UUID


async def _on_unsuccessful(inp: EvalRunIn, status: str, error: str) -> None:
    async with db_session(is_admin=True) as s:
        run = await s.get(EvalRun, inp.run_id)
        if run is None or run.status not in (RunStatus.queued, RunStatus.running):
            return
        if not owned_by_ending_job(run.workspace_id):
            return
        # Only the job that owns the run may close it: a stray job naming this run (for example one submitted
        # through the generic jobs endpoint) must not mark it failed while the real job is still working.
        if run.job_id is not None:
            owner = await s.get(Job, run.job_id)
            if owner is not None and owner.status in (RunStatus.queued, RunStatus.running):
                return
        rows = await _results(s, inp.run_id)
        run.metrics = {**M.aggregate(rows), "partial": True} if rows else {}
        run.status = RunStatus.cancelled if status == "cancelled" else RunStatus.failed
        run.error = "Cancelled." if status == "cancelled" else (error or "The evaluation failed.")[:2000]
        run.finished_at = func.now()


def result_dict(r: EvalResult) -> dict[str, Any]:
    return {
        "id": r.id,
        "case_id": str(r.case_id) if r.case_id else None,
        "seq": r.seq,
        "input": r.input,
        "expected": r.expected,
        "tags": r.tags,
        "output": r.output,
        "checks": r.checks,
        "judge": r.judge,
        "score": r.score,
        "passed": r.passed,
        "latency_s": r.latency_s,
        "usage": r.usage,
        "trace": r.trace,
        "error": r.error,
    }


async def _results(s, run_id: uuid.UUID) -> list[dict[str, Any]]:
    rows = (
        await s.scalars(select(EvalResult).where(EvalResult.run_id == run_id).order_by(EvalResult.seq))
    ).all()
    return [result_dict(r) for r in rows]


@contextlib.asynccontextmanager
async def _keepalive(ctx: JobContext, note: str):
    """Heartbeat while a slow case runs, so the job is not mistaken for a dead worker."""

    async def beat() -> None:
        while True:
            await asyncio.sleep(20)
            ctx.heartbeat(note)

    task = asyncio.create_task(beat())
    try:
        yield
    finally:
        task.cancel()


async def _served_model() -> str:
    """The model the inference server reports (best effort), recorded as the run's model version."""
    import httpx

    s = get_settings()
    try:
        async with httpx.AsyncClient(timeout=5, trust_env=False) as c:
            r = await c.get(s.llm_base_url.rstrip("/") + "/models")
            r.raise_for_status()
            data = r.json().get("data") or []
            return ", ".join(str(m.get("root") or m.get("id")) for m in data)[:300]
    except Exception:
        return ""


async def _find_baseline(s, run: EvalRun) -> EvalRun | None:
    if run.baseline_run_id:
        return await s.get(EvalRun, run.baseline_run_id)
    candidates = (
        await s.scalars(
            select(EvalRun)
            .where(
                EvalRun.dataset_id == run.dataset_id,
                EvalRun.workspace_id == run.workspace_id,
                EvalRun.status == RunStatus.succeeded,
                EvalRun.id != run.id,
                EvalRun.created_at < run.created_at,
            )
            .order_by(EvalRun.created_at.desc())
            .limit(20)
        )
    ).all()
    want = Target.model_validate(run.target).label()
    for c in candidates:
        if _label(c.target) == want:
            return c
    return None


def _label(raw: dict[str, Any]) -> str:
    try:
        return Target.model_validate(raw).label()
    except ValueError:  # e.g. a specialist that has since been removed
        return ""


@job_kind(
    "eval.run",
    queue="cpu-default",
    input_model=EvalRunIn,
    timeout_s=6 * 3600,
    max_attempts=3,
    about="Run an evaluation: execute a target over a dataset and score every case",
    on_unsuccessful=_on_unsuccessful,
    direct=False,  # started by POST /api/workspaces/{id}/evals/runs, which creates the run row
)
async def eval_run(ctx: JobContext, inp: EvalRunIn) -> dict:
    async with db_session(is_admin=True) as s:
        run = await s.get(EvalRun, inp.run_id)
        if run is None:
            raise JobFailed("The evaluation run no longer exists.")
        if run.status not in (RunStatus.queued, RunStatus.running):
            raise JobFailed(f"The evaluation run is already {run.status.value}.")
        # The job must have been started for this run, in its workspace, by its creator.
        if run.workspace_id != ctx.workspace_id or run.created_by != ctx.user_id:
            raise JobFailed("This job does not belong to the evaluation run.")
        if run.job_id is None:
            run.job_id = ctx.job_id
        elif run.job_id != ctx.job_id:
            raise JobFailed("Another job is already running this evaluation.")
        ws_id, ds_id, user_id, use_judge = run.workspace_id, run.dataset_id, run.created_by, run.judge
        raw_target = dict(run.target)
    if user_id is None:
        raise JobFailed("The user who started this evaluation no longer exists.")
    try:
        target = Target.model_validate(raw_target)
    except Exception as e:
        raise JobFailed(f"Invalid target: {e}") from e

    # Everything the run reads, it reads as its user: a removed member's run stops here.
    async with db_session(user_id) as s:
        role = await s.scalar(
            select(WorkspaceMember.role).where(
                WorkspaceMember.workspace_id == ws_id, WorkspaceMember.user_id == user_id
            )
        )
        if role not in WRITERS:
            raise JobFailed("The user who started this evaluation can no longer run it in this workspace.")
        cases = (
            await s.scalars(
                select(EvalCase)
                .where(EvalCase.dataset_id == ds_id, EvalCase.workspace_id == ws_id)
                .order_by(EvalCase.seq, EvalCase.created_at)
                .limit(MAX_RUN_CASES + 1)
            )
        ).all()
    if not cases:
        raise JobFailed("The dataset has no cases.")
    if len(cases) > MAX_RUN_CASES:
        raise JobFailed(f"A run can evaluate at most {MAX_RUN_CASES} cases; split the dataset.")

    agent_spec = None
    if target.type == "agent":
        res = await load_agent(user_id, ws_id, target.agent or "")
        if res.spec is None:
            raise JobFailed(res.error or "The agent is not available in this workspace.")
        agent_spec = res.spec
    config = {**describe(target, agent_spec), "served_model": await _served_model(), "judge": use_judge}
    if use_judge:
        from virelo.evals.judge import JUDGE_INSTRUCTIONS, PASS_SCORE

        config["judge_prompt_version"] = _short_hash(JUDGE_INSTRUCTIONS)
        config["judge_pass_score"] = PASS_SCORE
    async with db_session(is_admin=True) as s:
        run = await s.get(EvalRun, inp.run_id)
        run.status = RunStatus.running
        run.started_at = run.started_at or func.now()
        run.case_count = len(cases)
        run.config = config
        done = set((await s.scalars(select(EvalResult.case_id).where(EvalResult.run_id == inp.run_id))).all())

    llm_model = get_settings().llm_model
    for i, case in enumerate(cases):
        if case.id in done:
            continue
        await _still_allowed(user_id, ws_id)
        note = f"case {i + 1} of {len(cases)}"
        await ctx.progress(i / len(cases), note)
        async with _keepalive(ctx, note):
            outcome = await run_target(target, user_id, ws_id, case.input)
            try:
                checks = effective_checks(case.checks, case.expected)
                check_results = (
                    [] if outcome.error else [run_check(c, outcome.output, case.expected) for c in checks]
                )
            except Exception as e:  # a stored check that no longer validates
                check_results = [
                    {"type": "invalid", "label": "invalid check", "passed": False, "detail": str(e)[:300]}
                ]
            verdict = None
            if use_judge and not outcome.error:
                from virelo.evals.judge import judge

                verdict = await judge(case.input, outcome.output, case.expected, case.rubric)
        score, passed = score_case(check_results, verdict, outcome.error)
        usage = dict(outcome.usage)
        if verdict:
            usage["judge_input_tokens"] = int(verdict.get("input_tokens") or 0)
            usage["judge_output_tokens"] = int(verdict.get("output_tokens") or 0)
        tokens = sum(
            int(usage.get(k) or 0)
            for k in ("input_tokens", "output_tokens", "judge_input_tokens", "judge_output_tokens")
        )
        async with db_session(is_admin=True) as s:
            s.add(
                EvalResult(
                    workspace_id=ws_id,
                    run_id=inp.run_id,
                    case_id=case.id,
                    seq=i,
                    input=case.input,
                    expected=case.expected,
                    tags=list(case.tags or []),
                    output=storable(outcome.output[:100_000]),
                    checks=storable(check_results),
                    judge=storable(verdict),
                    score=score,
                    passed=passed,
                    latency_s=outcome.latency_s,
                    usage=usage,
                    trace=storable(outcome.trace),
                    error=storable(outcome.error),
                )
            )
            # External models' tokens under their own label (docs/EXTERNAL_PROVIDERS.md), the rest as local.
            for model_name, quantity in (
                split_usage(tokens, usage.get("by_model"), llm_model) if tokens else []
            ):
                await record_usage(
                    s,
                    workspace_id=ws_id,
                    user_id=user_id,
                    kind="llm_tokens",
                    quantity=quantity,
                    unit="tokens",
                    model=model_name,
                    job_id=ctx.job_id,
                )

    await ctx.progress(0.99, "aggregating")
    async with db_session(is_admin=True) as s:
        run = await s.get(EvalRun, inp.run_id)
        rows = await _results(s, inp.run_id)
        metrics = M.aggregate(rows)
        base = await _find_baseline(s, run)
        if base is not None:
            cmp = M.compare(await _results(s, base.id), rows)
            metrics["comparison"] = {"baseline_run_id": str(base.id), **cmp}
            run.regression = M.is_regression(base.metrics or {}, metrics, cmp)
            run.baseline_run_id = base.id
        run.metrics = metrics
        run.status = RunStatus.succeeded
        run.error = ""
        run.finished_at = func.now()
    return {
        "run_id": str(inp.run_id),
        "cases": metrics["cases"],
        "pass_rate": metrics["pass_rate"],
        "regression": run.regression,
    }


async def _still_allowed(user_id: uuid.UUID, ws_id: uuid.UUID) -> None:
    """Checked before every case: the user is still a writer in the workspace and has tokens left today.
    The results so far are kept (the run ends as failed, with partial metrics)."""
    async with db_session(user_id) as s:
        role = await s.scalar(
            select(WorkspaceMember.role).where(
                WorkspaceMember.workspace_id == ws_id, WorkspaceMember.user_id == user_id
            )
        )
        if role not in WRITERS:
            raise JobFailed("The user who started this evaluation can no longer run it in this workspace.")
        user = await s.get(User, user_id)
        if user is None or user.status != UserStatus.active:
            raise JobFailed("The account that started this evaluation is no longer active.")
        if await daily_tokens_left(s, user) == 0:
            raise JobFailed("The daily token allowance of the user who started this evaluation is used up.")


def _short_hash(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode()).hexdigest()[:12]
