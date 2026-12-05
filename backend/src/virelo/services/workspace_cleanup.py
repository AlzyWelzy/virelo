# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a deleted workspace leaves outside the database: code project sandboxes and their files (sandboxd),
uploaded Hub packages waiting to be imported (object storage), and jobs still queued or running (Temporal).

The rows go with the workspace (foreign keys cascade), so collect first, delete the workspace, then release:

    left = await workspace_cleanup.collect(ws_id)
    ... delete the workspace and commit ...
    await workspace_cleanup.release(left)

`release` is best effort and never raises: a failure leaves something behind (logged), never a row that points
at something missing.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field

from sqlalchemy import select

from virelo.db import db_session
from virelo.db.models import Job, RunStatus
from virelo.db.models_coding import CodeProject
from virelo.db.models_hub import HubImport

log = logging.getLogger(__name__)


@dataclass
class Leftovers:
    workspace_id: uuid.UUID
    projects: list[uuid.UUID] = field(default_factory=list)
    storage_keys: list[str] = field(default_factory=list)
    workflows: list[str] = field(default_factory=list)


async def collect(ws_id: uuid.UUID) -> Leftovers:
    async with db_session(is_admin=True) as s:
        projects = list(
            (await s.scalars(select(CodeProject.id).where(CodeProject.workspace_id == ws_id))).all()
        )
        keys = [
            k
            for k in (
                await s.scalars(select(HubImport.storage_key).where(HubImport.workspace_id == ws_id))
            ).all()
            if k
        ]
        workflows = [
            w
            for w in (
                await s.scalars(
                    select(Job.workflow_id).where(
                        Job.workspace_id == ws_id, Job.status.in_((RunStatus.queued, RunStatus.running))
                    )
                )
            ).all()
            if w
        ]
    return Leftovers(ws_id, projects, keys, workflows)


async def release(left: Leftovers) -> None:
    from virelo.services import storage
    from virelo.services.sandbox import SandboxClient

    for wf in left.workflows:  # a cancelled job finds its row gone and simply ends
        try:
            from virelo.temporal_client import get_client

            await (await get_client()).get_workflow_handle(wf).cancel()
        except Exception:
            log.info("job workflow %s of a deleted workspace could not be cancelled", wf, exc_info=True)
    sb = SandboxClient()
    for pid in left.projects:
        try:
            await sb.delete_project(pid)
        except Exception:
            log.warning(
                "sandbox files of project %s (deleted workspace) were not removed", pid, exc_info=True
            )
    for key in left.storage_keys:
        try:
            await storage.delete(key)
        except Exception:
            log.warning("hub package %s of a deleted workspace was not removed", key, exc_info=True)
