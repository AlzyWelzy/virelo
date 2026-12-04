# SPDX-License-Identifier: AGPL-3.0-or-later
"""Starting automation runs (API, webhooks, re-runs): admission limits, the run row, the durable workflow."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select

from virelo.automation.limits import limits
from virelo.config import get_settings
from virelo.db import db_session
from virelo.db.models_automation import Automation, AutomationRun

ACTIVE = ("queued", "running", "waiting")


def check_payload(payload: dict[str, Any]) -> None:
    size = len(json.dumps(payload, default=str).encode())
    if size > limits().max_trigger_payload_bytes:
        raise HTTPException(
            413, f"Input is too large ({size} bytes; limit {limits().max_trigger_payload_bytes})."
        )


async def create_run(
    s,
    auto: Automation,
    *,
    trigger: str,
    payload: dict[str, Any],
    actor_id: uuid.UUID,
    created_by: uuid.UUID | None,
    trigger_node_id: str = "",
    version: int | None = None,
    rerun_of: uuid.UUID | None = None,
) -> AutomationRun:
    """Admission checks and the run row, in the caller's transaction (row-level security applies)."""
    lim = limits()
    check_payload(payload)
    per_auto = await s.scalar(
        select(func.count())
        .select_from(AutomationRun)
        .where(AutomationRun.automation_id == auto.id, AutomationRun.status.in_(ACTIVE))
    )
    if per_auto >= lim.max_active_runs_per_automation:
        raise HTTPException(429, f"This automation already has {per_auto} runs in progress.")
    per_ws = await s.scalar(
        select(func.count())
        .select_from(AutomationRun)
        .where(AutomationRun.workspace_id == auto.workspace_id, AutomationRun.status.in_(ACTIVE))
    )
    if per_ws >= lim.max_active_runs_per_workspace:
        raise HTTPException(429, f"This workspace already has {per_ws} automation runs in progress.")
    run_id = uuid.uuid4()
    run = AutomationRun(
        id=run_id,
        workspace_id=auto.workspace_id,
        automation_id=auto.id,
        version=version or auto.version,
        status="queued",
        trigger=trigger,
        trigger_node_id=trigger_node_id,
        trigger_payload=payload,
        actor_id=actor_id,
        workflow_id=f"automation-run-{run_id}",
        rerun_of=rerun_of,
        created_by=created_by,
        error="",
    )
    s.add(run)
    await s.flush()
    await s.refresh(run)
    return run


async def launch(run: AutomationRun) -> None:
    """Start the run's workflow (after its row is committed). Marks the run failed if Temporal is down."""
    from virelo.automation.activities import RunInput
    from virelo.automation.workflow import AutomationRunWorkflow
    from virelo.temporal_client import get_client

    try:
        client = await get_client()
        await client.start_workflow(
            AutomationRunWorkflow.run,
            RunInput(run_id=str(run.id)),
            id=run.workflow_id,
            task_queue=get_settings().temporal_task_queue,
            execution_timeout=timedelta(seconds=limits().max_run_seconds + 3600),
        )
    except Exception as e:
        async with db_session(is_admin=True) as s:
            r = await s.get(AutomationRun, run.id)
            if r is not None and r.status == "queued":
                r.status, r.error, r.finished_at = (
                    "failed",
                    f"Could not start: {type(e).__name__}",
                    func.now(),
                )
        raise HTTPException(503, "The workflow engine is unavailable right now; try again shortly.") from e


def manual_payload(data: dict[str, Any] | None) -> dict[str, Any]:
    """Manual and test runs: the input is `trigger.input`, and also `trigger.body` so a webhook workflow can
    be test-run with a sample body."""
    data = data or {}
    return {"input": data, "body": data, "headers": {}, "query": {}}
