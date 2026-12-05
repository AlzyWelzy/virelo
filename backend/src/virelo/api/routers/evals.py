# SPDX-License-Identifier: AGPL-3.0-or-later
"""AI evaluation lab: datasets of cases, evaluation runs, results, run comparison and regression flags.

Everything is workspace-scoped. Non-members get 404, viewers can read but not change anything, and the
database enforces both with row-level security.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import delete, func, select

from virelo.api.deps import Principal, client_ip, current_principal
from virelo.api.routers.workspaces import WRITERS, my_role
from virelo.db import db_session
from virelo.db.models import Job, KnowledgeCollection, RunStatus
from virelo.db.models_admin import EvalCase, EvalDataset, EvalResult, EvalRun
from virelo.db.models_agents import Agent, Department
from virelo.evals import metrics as M
from virelo.evals.scoring import dump_checks, parse_checks
from virelo.evals.targets import Target, available_targets, load_agent
from virelo.jobs.handlers.evals import MAX_RUN_CASES, result_dict
from virelo.jobs.service import ACTIVE, create_job
from virelo.services.audit import audit
from virelo.services.quotas import daily_tokens_left
from virelo.temporal_client import get_client

router = APIRouter(tags=["evaluations"])

MAX_CASES = MAX_RUN_CASES
MAX_IMPORT_BYTES = 5 * 1024**2


# ---------------------------------------------------------------------------- schemas


class DatasetIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=4000)


class CaseIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    input: str = Field(min_length=1, max_length=50_000)
    expected: str = Field(default="", max_length=50_000)
    rubric: str = Field(default="", max_length=10_000)
    checks: list[dict[str, Any]] = Field(default_factory=list, max_length=20)
    tags: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("tags")
    @classmethod
    def _tags(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        for t in v:
            t = " ".join(str(t).split())[:50]
            if t and t not in out:
                out.append(t)
        return out

    @field_validator("checks")
    @classmethod
    def _checks(cls, v: list[dict[str, Any]]) -> list[dict[str, Any]]:
        try:
            return dump_checks(parse_checks(v))
        except ValidationError as e:
            first = e.errors()[0]
            where = ".".join(str(x) for x in first.get("loc", ()))
            raise ValueError(f"check {where}: {first.get('msg')}") from None


class ImportIn(BaseModel):
    jsonl: str = Field(min_length=1, max_length=MAX_IMPORT_BYTES)
    replace: bool = False


class RunIn(BaseModel):
    dataset_id: uuid.UUID
    target: Target
    judge: bool = False
    baseline_run_id: uuid.UUID | None = None
    name: str = Field(default="", max_length=200)


# ---------------------------------------------------------------------------- output


def dataset_out(d: EvalDataset, cases: int | None = None, last_run: dict | None = None) -> dict:
    return {
        "id": str(d.id),
        "workspace_id": str(d.workspace_id),
        "name": d.name,
        "description": d.description,
        "case_count": cases,
        "last_run": last_run,
        "created_at": d.created_at.isoformat() if d.created_at else None,
        "updated_at": d.updated_at.isoformat() if d.updated_at else None,
    }


def case_out(c: EvalCase) -> dict:
    return {
        "id": str(c.id),
        "dataset_id": str(c.dataset_id),
        "seq": c.seq,
        "input": c.input,
        "expected": c.expected,
        "rubric": c.rubric,
        "checks": c.checks,
        "tags": c.tags,
        "created_at": c.created_at.isoformat() if c.created_at else None,
    }


def _target_label(raw: dict[str, Any]) -> str:
    if raw.get("type") == "specialist":
        return f"Specialist: {raw.get('specialist')}"
    if raw.get("type") == "agent":
        key = str(raw.get("agent") or "")
        return f"Department: {key.removeprefix('dept:')}" if key.startswith("dept:") else f"Agent: {key}"
    return {"chat": "Chat agent", "knowledge": "Knowledge search"}.get(
        str(raw.get("type")), str(raw.get("type"))
    )


def run_out(r: EvalRun, job: Job | None = None, dataset_name: str | None = None) -> dict:
    return {
        "id": str(r.id),
        "workspace_id": str(r.workspace_id),
        "dataset_id": str(r.dataset_id),
        "dataset_name": dataset_name,
        "name": r.name,
        "target": r.target,
        "target_label": _target_label(r.target or {}),
        "judge": r.judge,
        "status": r.status.value,
        "progress": (job.progress if job else (1.0 if r.status == RunStatus.succeeded else 0.0)),
        "note": ((job.output or {}).get("note") if job and job.status in ACTIVE else None),
        "job_id": str(r.job_id) if r.job_id else None,
        "baseline_run_id": str(r.baseline_run_id) if r.baseline_run_id else None,
        "config": r.config,
        "metrics": r.metrics,
        "regression": r.regression,
        "case_count": r.case_count,
        "error": r.error,
        "created_by": str(r.created_by) if r.created_by else None,
        "created_at": r.created_at.isoformat() if r.created_at else None,
        "started_at": r.started_at.isoformat() if r.started_at else None,
        "finished_at": r.finished_at.isoformat() if r.finished_at else None,
    }


# ---------------------------------------------------------------------------- helpers


async def _writer(s, ws_id: uuid.UUID, p: Principal) -> None:
    if await my_role(s, ws_id, p.user.id) not in WRITERS:
        raise HTTPException(403, "Viewers can't change evaluations.")


async def _dataset(s, ds_id: uuid.UUID) -> EvalDataset:
    d = await s.get(EvalDataset, ds_id)
    if d is None:
        raise HTTPException(404, "Not found")
    return d


async def _run(s, run_id: uuid.UUID) -> EvalRun:
    r = await s.get(EvalRun, run_id)
    if r is None:
        raise HTTPException(404, "Not found")
    return r


async def _case_count(s, ds_id: uuid.UUID) -> int:
    return int(
        await s.scalar(select(func.count()).select_from(EvalCase).where(EvalCase.dataset_id == ds_id)) or 0
    )


async def _next_seq(s, ds_id: uuid.UUID) -> int:
    return (
        int(
            await s.scalar(
                select(func.coalesce(func.max(EvalCase.seq), -1)).where(EvalCase.dataset_id == ds_id)
            )
        )
        + 1
    )


def parse_jsonl(text: str) -> tuple[list[CaseIn], list[dict[str, Any]]]:
    """Parse JSONL into cases. Returns (cases, errors); errors carry 1-based line numbers."""
    cases: list[CaseIn] = []
    errors: list[dict[str, Any]] = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
            if not isinstance(obj, dict):
                raise TypeError("each line must be a JSON object")
            cases.append(CaseIn.model_validate(obj))
        except ValidationError as e:
            first = e.errors()[0]
            where = ".".join(str(x) for x in first.get("loc", ()))
            errors.append(
                {"line": n, "error": f"{where}: {first.get('msg')}" if where else str(first.get("msg"))}
            )
        except RecursionError:
            errors.append({"line": n, "error": "nested too deeply"})
        except (ValueError, TypeError) as e:
            errors.append({"line": n, "error": str(e)[:300]})
        if len(errors) >= 50:
            break
    return cases, errors


def to_jsonl(cases: list[EvalCase]) -> str:
    lines = []
    for c in cases:
        obj: dict[str, Any] = {"input": c.input}
        if c.expected:
            obj["expected"] = c.expected
        if c.rubric:
            obj["rubric"] = c.rubric
        if c.checks:
            obj["checks"] = c.checks
        if c.tags:
            obj["tags"] = c.tags
        lines.append(json.dumps(obj, ensure_ascii=False))
    return "\n".join(lines) + ("\n" if lines else "")


# ---------------------------------------------------------------------------- targets


@router.get("/evals/targets")
async def targets(p: Principal = Depends(current_principal)) -> list[dict]:
    """The built-in targets (chat agent, specialists, knowledge search)."""
    return available_targets()


@router.get("/workspaces/{ws_id}/evals/targets")
async def workspace_targets(ws_id: uuid.UUID, p: Principal = Depends(current_principal)) -> list[dict]:
    """Built-in targets plus this workspace's enabled custom agents and departments."""
    async with db_session(p.user.id) as s:
        await my_role(s, ws_id, p.user.id)
        agents = (
            await s.execute(
                select(Agent.slug, Agent.name)
                .where(Agent.workspace_id == ws_id, Agent.enabled.is_(True))
                .order_by(Agent.name)
                .limit(200)
            )
        ).all()
        depts = (
            await s.execute(
                select(Department.slug, Department.name, Department.description)
                .where(Department.workspace_id == ws_id, Department.enabled.is_(True))
                .order_by(Department.name)
                .limit(100)
            )
        ).all()
    builtin = available_targets()
    custom = [
        {
            "type": "agent",
            "agent": slug,
            "label": f"Agent: {name}",
            "about": "A custom agent of this workspace.",
        }
        for slug, name in agents
    ] + [
        {
            "type": "agent",
            "agent": f"dept:{slug}",
            "label": f"Department: {name}",
            "about": (" ".join(desc.split())[:200] or "Its lead agent, assigning work to the members."),
        }
        for slug, name, desc in depts
    ]
    # Custom agents go after the chat agent and specialists, before knowledge search.
    return [*builtin[:-1], *custom, builtin[-1]]


# ---------------------------------------------------------------------------- datasets


@router.get("/workspaces/{ws_id}/evals/datasets")
async def list_datasets(ws_id: uuid.UUID, p: Principal = Depends(current_principal)) -> list[dict]:
    async with db_session(p.user.id) as s:
        await my_role(s, ws_id, p.user.id)
        counts = dict(
            (
                await s.execute(
                    select(EvalCase.dataset_id, func.count())
                    .where(EvalCase.workspace_id == ws_id)
                    .group_by(EvalCase.dataset_id)
                )
            ).all()
        )
        latest = (
            select(EvalRun.dataset_id, func.max(EvalRun.created_at).label("at"))
            .where(EvalRun.workspace_id == ws_id)
            .group_by(EvalRun.dataset_id)
            .subquery()
        )
        last_runs = {
            r.dataset_id: r
            for r in (
                await s.scalars(
                    select(EvalRun).join(
                        latest,
                        (latest.c.dataset_id == EvalRun.dataset_id) & (latest.c.at == EvalRun.created_at),
                    )
                )
            ).all()
        }
        rows = (
            await s.scalars(
                select(EvalDataset)
                .where(EvalDataset.workspace_id == ws_id)
                .order_by(EvalDataset.created_at.desc())
            )
        ).all()
        return [
            dataset_out(
                d,
                counts.get(d.id, 0),
                {
                    "id": str(last_runs[d.id].id),
                    "status": last_runs[d.id].status.value,
                    "pass_rate": (last_runs[d.id].metrics or {}).get("pass_rate"),
                    "regression": last_runs[d.id].regression,
                    "created_at": last_runs[d.id].created_at.isoformat(),
                }
                if d.id in last_runs
                else None,
            )
            for d in rows
        ]


@router.post("/workspaces/{ws_id}/evals/datasets", status_code=201)
async def create_dataset(
    ws_id: uuid.UUID, body: DatasetIn, p: Principal = Depends(current_principal)
) -> dict:
    async with db_session(p.user.id) as s:
        await _writer(s, ws_id, p)
        d = EvalDataset(
            workspace_id=ws_id, name=body.name.strip(), description=body.description, created_by=p.user.id
        )
        s.add(d)
        await s.flush()
        await s.refresh(d)
        return dataset_out(d, 0)


@router.get("/evals/datasets/{ds_id}")
async def get_dataset(ds_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        d = await _dataset(s, ds_id)
        return dataset_out(d, await _case_count(s, ds_id))


@router.patch("/evals/datasets/{ds_id}")
async def update_dataset(
    ds_id: uuid.UUID, body: DatasetIn, p: Principal = Depends(current_principal)
) -> dict:
    async with db_session(p.user.id) as s:
        d = await _dataset(s, ds_id)
        await _writer(s, d.workspace_id, p)
        d.name, d.description, d.updated_at = body.name.strip(), body.description, func.now()
        await s.flush()
        await s.refresh(d)
        return dataset_out(d, await _case_count(s, ds_id))


@router.delete("/evals/datasets/{ds_id}", status_code=204)
async def delete_dataset(
    ds_id: uuid.UUID, request: Request, p: Principal = Depends(current_principal)
) -> None:
    async with db_session(p.user.id) as s:
        d = await _dataset(s, ds_id)
        await _writer(s, d.workspace_id, p)
        active = await s.scalar(
            select(func.count())
            .select_from(EvalRun)
            .where(EvalRun.dataset_id == ds_id, EvalRun.status.in_(ACTIVE))
        )
        if active:
            raise HTTPException(409, "An evaluation of this dataset is still running. Cancel it first.")
        await audit(
            s,
            "eval.dataset_delete",
            actor=p.user.id,
            target_type="eval_dataset",
            target_id=ds_id,
            workspace_id=d.workspace_id,
            ip=client_ip(request),
        )
        await s.delete(d)


# ---------------------------------------------------------------------------- cases


@router.get("/evals/datasets/{ds_id}/cases")
async def list_cases(
    ds_id: uuid.UUID,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=200, ge=1, le=500),
    p: Principal = Depends(current_principal),
) -> list[dict]:
    async with db_session(p.user.id) as s:
        await _dataset(s, ds_id)
        rows = (
            await s.scalars(
                select(EvalCase)
                .where(EvalCase.dataset_id == ds_id)
                .order_by(EvalCase.seq, EvalCase.created_at)
                .offset(offset)
                .limit(limit)
            )
        ).all()
        return [case_out(c) for c in rows]


@router.post("/evals/datasets/{ds_id}/cases", status_code=201)
async def add_case(ds_id: uuid.UUID, body: CaseIn, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        d = await _dataset(s, ds_id)
        await _writer(s, d.workspace_id, p)
        if await _case_count(s, ds_id) >= MAX_CASES:
            raise HTTPException(409, f"A dataset can hold at most {MAX_CASES} cases.")
        c = EvalCase(
            workspace_id=d.workspace_id, dataset_id=d.id, seq=await _next_seq(s, ds_id), **body.model_dump()
        )
        s.add(c)
        d.updated_at = func.now()
        await s.flush()
        await s.refresh(c)
        return case_out(c)


async def _case(s, case_id: uuid.UUID) -> EvalCase:
    c = await s.get(EvalCase, case_id)
    if c is None:
        raise HTTPException(404, "Not found")
    return c


@router.patch("/evals/cases/{case_id}")
async def update_case(case_id: uuid.UUID, body: CaseIn, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        c = await _case(s, case_id)
        await _writer(s, c.workspace_id, p)
        for k, v in body.model_dump().items():
            setattr(c, k, v)
        return case_out(c)


@router.delete("/evals/cases/{case_id}", status_code=204)
async def delete_case(case_id: uuid.UUID, p: Principal = Depends(current_principal)) -> None:
    async with db_session(p.user.id) as s:
        c = await _case(s, case_id)
        await _writer(s, c.workspace_id, p)
        await s.delete(c)


@router.post("/evals/datasets/{ds_id}/import")
async def import_cases(
    ds_id: uuid.UUID, body: ImportIn, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    """Import cases from JSONL: one JSON object per line with `input` and optional `expected`, `rubric`,
    `checks` and `tags`. Nothing is imported if any line is invalid."""
    cases, errors = parse_jsonl(body.jsonl)
    if errors:
        raise HTTPException(
            422, detail={"code": "invalid_jsonl", "message": "Some lines are invalid.", "errors": errors}
        )
    if not cases:
        raise HTTPException(422, "The file contains no cases.")
    async with db_session(p.user.id) as s:
        d = await _dataset(s, ds_id)
        await _writer(s, d.workspace_id, p)
        if body.replace:
            await s.execute(delete(EvalCase).where(EvalCase.dataset_id == ds_id))
            start, existing = 0, 0
        else:
            start, existing = await _next_seq(s, ds_id), await _case_count(s, ds_id)
        if existing + len(cases) > MAX_CASES:
            raise HTTPException(409, f"A dataset can hold at most {MAX_CASES} cases ({existing} already).")
        for i, c in enumerate(cases):
            s.add(EvalCase(workspace_id=d.workspace_id, dataset_id=d.id, seq=start + i, **c.model_dump()))
        d.updated_at = func.now()
        await audit(
            s,
            "eval.dataset_import",
            actor=p.user.id,
            target_type="eval_dataset",
            target_id=ds_id,
            workspace_id=d.workspace_id,
            ip=client_ip(request),
            cases=len(cases),
            replaced=body.replace,
        )
    return {"imported": len(cases), "replaced": body.replace}


@router.get("/evals/datasets/{ds_id}/export")
async def export_cases(ds_id: uuid.UUID, p: Principal = Depends(current_principal)) -> Response:
    async with db_session(p.user.id) as s:
        d = await _dataset(s, ds_id)
        rows = (
            await s.scalars(
                select(EvalCase)
                .where(EvalCase.dataset_id == ds_id)
                .order_by(EvalCase.seq, EvalCase.created_at)
            )
        ).all()
        name = (
            # ASCII only: HTTP headers are latin-1, so a name like "Тест" gave a 500.
            "".join(ch if (ch.isascii() and ch.isalnum()) or ch in "-_" else "-" for ch in d.name)[:60].strip(
                "-"
            )
            or "dataset"
        )
        body = to_jsonl(list(rows))
    return Response(
        body,
        media_type="application/x-ndjson",
        headers={"Content-Disposition": f'attachment; filename="{name}.jsonl"'},
    )


# ---------------------------------------------------------------------------- runs


@router.get("/workspaces/{ws_id}/evals/runs")
async def list_runs(
    ws_id: uuid.UUID,
    dataset_id: uuid.UUID | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    p: Principal = Depends(current_principal),
) -> list[dict]:
    async with db_session(p.user.id) as s:
        await my_role(s, ws_id, p.user.id)
        q = (
            select(EvalRun, Job, EvalDataset.name)
            .join(Job, Job.id == EvalRun.job_id, isouter=True)
            .join(EvalDataset, EvalDataset.id == EvalRun.dataset_id)
            .where(EvalRun.workspace_id == ws_id)
        )
        if dataset_id:
            q = q.where(EvalRun.dataset_id == dataset_id)
        rows = (await s.execute(q.order_by(EvalRun.created_at.desc()).limit(limit))).all()
        return [run_out(r, j, n) for r, j, n in rows]


@router.post("/workspaces/{ws_id}/evals/runs", status_code=201)
async def start_run(
    ws_id: uuid.UUID, body: RunIn, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    async with db_session(p.user.id) as s:
        await _writer(s, ws_id, p)
        d = await s.get(EvalDataset, body.dataset_id)
        if d is None or d.workspace_id != ws_id:
            raise HTTPException(404, "Dataset not found in this workspace.")
        if await daily_tokens_left(s, p.user) == 0:
            raise HTTPException(429, "Your daily token allowance on this installation is used up.")
        n = await _case_count(s, d.id)
        if n == 0:
            raise HTTPException(409, "Add at least one case to the dataset first.")
        if n > MAX_RUN_CASES:
            raise HTTPException(409, f"A run can evaluate at most {MAX_RUN_CASES} cases.")
        if body.baseline_run_id:
            b = await s.get(EvalRun, body.baseline_run_id)
            if b is None or b.workspace_id != ws_id or b.dataset_id != d.id:
                raise HTTPException(404, "Baseline run not found for this dataset.")
        if body.target.collection_ids:
            found = await s.scalar(
                select(func.count())
                .select_from(KnowledgeCollection)
                .where(
                    KnowledgeCollection.id.in_(body.target.collection_ids),
                    KnowledgeCollection.workspace_id == ws_id,
                )
            )
            if found != len(set(body.target.collection_ids)):
                raise HTTPException(404, "Knowledge collection not found in this workspace.")
        if body.target.model_id is not None:
            # An external model (docs/EXTERNAL_PROVIDERS.md): it must be usable now, and the user must have
            # acknowledged once that the dataset's prompts then leave the server.
            from virelo.byok.errors import ExternalModelUnavailable
            from virelo.byok.service import has_acknowledged, resolve_model

            try:
                await resolve_model(s, ws_id, body.target.model_id, source="evaluation")
            except ExternalModelUnavailable as e:
                raise HTTPException(409, {"code": "external_model_unavailable", "message": str(e)}) from e
            if not await has_acknowledged(s, p.user.id):
                raise HTTPException(
                    409,
                    {
                        "code": "external_ai_ack_required",
                        "message": "This evaluation uses an external model: the dataset's prompts are sent to "
                        "that provider. Confirm once that you understand this, then start the run again.",
                    },
                )
        if body.target.type == "agent":
            # Read as this user (row-level security): another workspace's agent does not exist for them.
            res = await load_agent(p.user.id, ws_id, body.target.agent or "")
            if res.spec is None:
                missing = res.error.startswith("No ")
                raise HTTPException(404 if missing else 409, res.error or "The agent is not available.")
            if res.spec.model_error and body.target.model_id is None:
                # The agent's own external model: unavailable, or not acknowledged by this user yet.
                from virelo.byok.service import has_acknowledged

                code = (
                    "external_model_unavailable"
                    if await has_acknowledged(s, p.user.id)
                    else "external_ai_ack_required"
                )
                raise HTTPException(409, {"code": code, "message": res.spec.model_error})
        run = EvalRun(
            workspace_id=ws_id,
            dataset_id=d.id,
            name=body.name.strip() or f"{d.name} · {_target_label(body.target.model_dump(mode='json'))}",
            target=body.target.model_dump(mode="json"),
            judge=body.judge,
            status=RunStatus.queued,
            baseline_run_id=body.baseline_run_id,
            config={},
            metrics={},
            case_count=n,
            error="",
            created_by=p.user.id,
        )
        s.add(run)
        await s.flush()
        run_id = run.id
        await audit(
            s,
            "eval.run_start",
            actor=p.user.id,
            target_type="eval_run",
            target_id=run_id,
            workspace_id=ws_id,
            ip=client_ip(request),
            target=run.target,
            judge=body.judge,
        )
    try:
        job = await create_job(p.user, ws_id, "eval.run", {"run_id": str(run_id)})
    except HTTPException:
        async with db_session(p.user.id) as s:
            await s.execute(delete(EvalRun).where(EvalRun.id == run_id))
        raise
    async with db_session(p.user.id) as s:
        r = await s.get(EvalRun, run_id)
        if r.job_id is None:
            r.job_id = job.id
        await s.flush()
        return run_out(r, job, d.name)


@router.get("/evals/runs/{run_id}")
async def get_run(run_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        r = await _run(s, run_id)
        job = await s.get(Job, r.job_id) if r.job_id else None
        d = await s.get(EvalDataset, r.dataset_id)
        return run_out(r, job, d.name if d else None)


@router.get("/evals/runs/{run_id}/results")
async def run_results(
    run_id: uuid.UUID,
    only_failed: bool = False,
    tag: str = Query(default="", max_length=50),
    p: Principal = Depends(current_principal),
) -> list[dict]:
    async with db_session(p.user.id) as s:
        await _run(s, run_id)
        q = select(EvalResult).where(EvalResult.run_id == run_id)
        if only_failed:
            q = q.where(EvalResult.passed.is_(False))
        if tag:
            q = q.where(EvalResult.tags.contains([tag]))
        rows = (await s.scalars(q.order_by(EvalResult.seq))).all()
        return [result_dict(r) for r in rows]


@router.post("/evals/runs/{run_id}/cancel")
async def cancel_run(run_id: uuid.UUID, request: Request, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        r = await _run(s, run_id)
        await _writer(s, r.workspace_id, p)
        if r.status not in ACTIVE:
            raise HTTPException(409, f"The run is already {r.status.value}.")
        job = await s.get(Job, r.job_id) if r.job_id else None
        wf = job.workflow_id if job else ""
        await audit(
            s,
            "eval.run_cancel",
            actor=p.user.id,
            target_type="eval_run",
            target_id=run_id,
            workspace_id=r.workspace_id,
            ip=client_ip(request),
        )
    if not wf:
        raise HTTPException(409, "The run has no job to cancel.")
    try:
        await (await get_client()).get_workflow_handle(wf).cancel()
    except Exception as e:
        raise HTTPException(503, f"Could not cancel: {type(e).__name__}") from e
    return {"ok": True}


@router.delete("/evals/runs/{run_id}", status_code=204)
async def delete_run(run_id: uuid.UUID, request: Request, p: Principal = Depends(current_principal)) -> None:
    async with db_session(p.user.id) as s:
        r = await _run(s, run_id)
        await _writer(s, r.workspace_id, p)
        if r.status in ACTIVE:
            raise HTTPException(409, "Cancel the run before deleting it.")
        await audit(
            s,
            "eval.run_delete",
            actor=p.user.id,
            target_type="eval_run",
            target_id=run_id,
            workspace_id=r.workspace_id,
            ip=client_ip(request),
        )
        await s.delete(r)


@router.get("/evals/runs/{run_id}/compare")
async def compare_runs(
    run_id: uuid.UUID, other: uuid.UUID, p: Principal = Depends(current_principal)
) -> dict:
    """Side-by-side comparison: `other` is the baseline (A), `run_id` the candidate (B)."""
    async with db_session(p.user.id) as s:
        b = await _run(s, run_id)
        a = await _run(s, other)
        if a.workspace_id != b.workspace_id or a.dataset_id != b.dataset_id:
            raise HTTPException(409, "Only runs over the same dataset can be compared.")
        ra = [
            result_dict(x)
            for x in (await s.scalars(select(EvalResult).where(EvalResult.run_id == a.id))).all()
        ]
        rb = [
            result_dict(x)
            for x in (await s.scalars(select(EvalResult).where(EvalResult.run_id == b.id))).all()
        ]
        d = await s.get(EvalDataset, a.dataset_id)
        out_a, out_b = run_out(a, None, d.name if d else None), run_out(b, None, d.name if d else None)
    return {"a": out_a, "b": out_b, **side_by_side(ra, rb)}


def side_by_side(ra: list[dict[str, Any]], rb: list[dict[str, Any]]) -> dict[str, Any]:
    cmp = M.compare(ra, rb)
    keep = ("output", "passed", "score", "checks", "judge", "error", "latency_s")
    by_a = {r["case_id"]: r for r in ra if r.get("case_id")}
    by_b = {r["case_id"]: r for r in rb if r.get("case_id")}
    rows = []
    for cid in sorted(set(by_a) | set(by_b), key=lambda c: (by_b.get(c) or by_a.get(c) or {}).get("seq", 0)):
        x, y = by_a.get(cid), by_b.get(cid)
        ref = y or x or {}
        if x and y:
            change = (
                "newly_failing"
                if x["passed"] and not y["passed"]
                else "newly_passing"
                if y["passed"] and not x["passed"]
                else "same"
            )
        else:
            change = "only_a" if x else "only_b"
        rows.append(
            {
                "case_id": cid,
                "seq": ref.get("seq"),
                "input": ref.get("input"),
                "expected": ref.get("expected"),
                "tags": ref.get("tags"),
                "change": change,
                "a": {k: x[k] for k in keep} if x else None,
                "b": {k: y[k] for k in keep} if y else None,
            }
        )
    return {"comparison": cmp, "metrics_a": M.aggregate(ra), "metrics_b": M.aggregate(rb), "rows": rows}
