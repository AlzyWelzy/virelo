# SPDX-License-Identifier: AGPL-3.0-or-later
"""Runs a coding team (docs/CODING_TEAMS.md): one step at a time, from the state in the database.

`step()` looks at the team and its tasks and moves each one forward:

- it starts the tasks whose dependencies are merged, up to the team's parallel limit;
- it checks the tasks whose agent finished: commit, ownership, review;
- it merges approved tasks into the integration branch, or hands a conflict to the integration agent;
- once everything is merged, it asks the QA agent and runs the QA command.

The `coding.team` job calls it every few seconds until the team stops running. Every step reads the state again
and writes each change as it is made, so a worker restart, a lost job attempt or an API restart only repeats the
step that was under way. A merge that already happened is seen as merged; a session that was created is found
again by its branch. Agents' turns are ordinary chat runs in their sessions (durable Temporal workflows), so they
survive restarts on their own.

The team works with the rights of the person who started it, checked on every step.
"""

from __future__ import annotations

import logging
import secrets
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select

from virelo.api.deps import Principal
from virelo.api.routers.workspaces import WRITERS, my_role
from virelo.db import db_session
from virelo.db.models import Message, Run, RunStatus, User, UserStatus
from virelo.db.models_coding import CodeProject, CodeSession, CodeTeam, CodeTeamTask
from virelo.services import coding as ops
from virelo.services import coding_env
from virelo.services import coding_teams as teams
from virelo.services.audit import audit
from virelo.services.coding_sessions import session_target
from virelo.services.sandbox import SandboxClient, SandboxError, target_for

log = logging.getLogger("virelo.coding.teams")

ACTIVE_RUN = (RunStatus.queued, RunStatus.running)
BUSY = ("running", "reviewing", "merging")
OPEN = ("pending", "running", "reviewing", "approved", "merging")

Reviewer = Callable[..., Awaitable[Any]]
Chooser = Callable[..., Awaitable[Any]]


class Halt(Exception):
    """The team cannot go on (the person who started it lost access, the project is gone)."""


def _now():
    return func.now()


# ---------------------------------------------------------------------------- database helpers


async def _actor(user_id: uuid.UUID) -> Principal:
    async with db_session(user_id) as s:
        user = await s.get(User, user_id)
    if user is None or user.status != UserStatus.active:
        raise Halt("The person who started the team can no longer use Virelo.")
    return Principal(user=user, session=None, via_api_key=True)


async def _load(user_id: uuid.UUID, team_id: uuid.UUID):
    async with db_session(user_id) as s:
        team = await s.get(CodeTeam, team_id)
        if team is None:
            return None, [], None
        tasks = (
            await s.scalars(
                select(CodeTeamTask).where(CodeTeamTask.team_id == team_id).order_by(CodeTeamTask.position)
            )
        ).all()
        proj = await s.get(CodeProject, team.project_id)
        if proj is None or proj.status != "ready":
            raise Halt("The project is gone or not ready.")
        try:
            role = await my_role(s, proj.workspace_id, user_id)
        except HTTPException:
            role = None
        if role not in WRITERS:
            raise Halt("The person who started the team can no longer change the project.")
        s.expunge_all()
    return team, list(tasks), proj


async def _update_task(user_id: uuid.UUID, task_id: uuid.UUID, **values: Any) -> None:
    async with db_session(user_id) as s:
        t = await s.get(CodeTeamTask, task_id)
        if t is None:
            return
        for k, v in values.items():
            setattr(t, k, v)
        t.updated_at = _now()


async def _update_team(user_id: uuid.UUID, team_id: uuid.UUID, **values: Any) -> None:
    async with db_session(user_id) as s:
        t = await s.get(CodeTeam, team_id)
        if t is None:
            return
        for k, v in values.items():
            setattr(t, k, v)
        t.updated_at = _now()


async def _session(user_id: uuid.UUID, session_id: uuid.UUID | None) -> CodeSession | None:
    if session_id is None:
        return None
    async with db_session(user_id) as s:
        cs = await s.get(CodeSession, session_id)
        if cs is not None:
            s.expunge(cs)
        return cs


async def _session_by_branch(user_id: uuid.UUID, project_id: uuid.UUID, branch: str) -> CodeSession | None:
    async with db_session(user_id) as s:
        cs = await s.scalar(
            select(CodeSession).where(
                CodeSession.project_id == project_id,
                CodeSession.branch == branch,
                CodeSession.status == "active",
            )
        )
        if cs is not None:
            s.expunge(cs)
        return cs


async def _latest(user_id: uuid.UUID, conversation_id: uuid.UUID) -> tuple[Run | None, str]:
    """The conversation's latest run and its answer."""
    async with db_session(user_id) as s:
        run = await s.scalar(
            select(Run).where(Run.conversation_id == conversation_id).order_by(Run.created_at.desc()).limit(1)
        )
        answer = ""
        if run is not None and run.status not in ACTIVE_RUN:
            answer = (
                await s.scalar(
                    select(Message.content)
                    .where(Message.run_id == run.id, Message.role == "assistant")
                    .order_by(Message.created_at.desc())
                    .limit(1)
                )
                or ""
            )
        if run is not None:
            s.expunge(run)
    return run, answer


async def _audit(user_id: uuid.UUID, team: CodeTeam, action: str, **details: Any) -> None:
    async with db_session(user_id) as s:
        await audit(
            s,
            action,
            actor=user_id,
            target_type="code_team",
            target_id=team.id,
            workspace_id=team.workspace_id,
            project=str(team.project_id),
            **details,
        )


# ---------------------------------------------------------------------------- models per role


async def _use_model(user_id: uuid.UUID, team: CodeTeam, cs: CodeSession, key: str) -> None:
    """Give a session's conversation the model the team chose for `key` (a role, or "integration")."""
    value = (team.models or {}).get(key)
    if not value:
        return
    from virelo.db.models_byok import ExternalAIConversationModel

    async with db_session(user_id) as s:
        row = await s.get(ExternalAIConversationModel, cs.conversation_id)
        if row is None:
            row = ExternalAIConversationModel(
                conversation_id=cs.conversation_id, workspace_id=team.workspace_id
            )
            s.add(row)
        row.model_id = None if value == "local" else uuid.UUID(str(value))
        row.updated_by, row.updated_at = user_id, _now()


async def _agent_model(user_id: uuid.UUID, team: CodeTeam, key: str) -> Any:
    """The model for the reviewer or the chooser: None for the local model, else the workspace's external one."""
    value = (team.models or {}).get(key)
    if not value or value == "local":
        return None
    from virelo.byok.errors import ExternalModelUnavailable
    from virelo.byok.service import open_model, resolve_model

    try:
        async with db_session(user_id) as s:
            choice = await resolve_model(s, team.workspace_id, value, source="agent")
        return await open_model(str(user_id), str(team.workspace_id), choice.ref)
    except ExternalModelUnavailable as e:
        raise Halt(f"The {key}'s model cannot be used: {e}") from e


def _with_model(model: Any) -> dict[str, Any]:
    return {"model": model} if model is not None else {}


# ---------------------------------------------------------------------------- talking to agents


async def _send(p: Principal, cs: CodeSession, text: str) -> uuid.UUID | None:
    """Start a turn in a session. None when it cannot start right now (a turn is running, the daily allowance is
    used up, the job system is busy): the next step tries again."""
    from virelo.api.routers import chat

    try:
        out = await chat.send_message(cs.conversation_id, chat.MessageIn(content=text), p)
    except HTTPException as e:
        code = e.detail.get("code") if isinstance(e.detail, dict) else None
        if code in ("external_model_unavailable", "external_ai_ack_required"):  # waiting would not help
            raise Halt(f"An agent could not be started: {e.detail.get('message')}") from e
        if e.status_code in (409, 429, 503):
            log.info("team turn not started yet (%s): %s", e.status_code, e.detail)
            return None
        raise Halt(f"An agent could not be started: {e.detail}") from e
    return uuid.UUID(out["run"]["id"])


async def _open_session(p: Principal, proj: CodeProject, team: CodeTeam, title: str, base: str, branch: str):
    from virelo.api.routers.coding_sessions import open_session

    found = await _session_by_branch(p.user.id, proj.id, branch)
    if found is not None:  # made by a step that did not get to record it
        return found
    try:
        return await open_session(p, proj, title=title, base_branch=base, branch=branch, team=str(team.id))
    except HTTPException as e:
        raise Halt(f"Could not create a session: {e.detail}") from e


def _views(tasks: list[CodeTeamTask]) -> dict[str, teams.TaskView]:
    return {
        t.key: teams.TaskView(t.key, t.role, t.title, list(t.owns), list(t.depends_on), t.result, t.status)
        for t in tasks
    }


def _task_text(t: CodeTeamTask, views: dict | None = None) -> str:
    text = (
        f"Task {t.key} ({t.role}): {t.title}\n\n{t.instructions}\n\nDone when: {t.acceptance or '(not stated)'}"
        f"\n\nFiles it owns: {', '.join(t.owns)}"
    )
    deps = [views[d] for d in t.depends_on if views and d in views]
    if deps:  # their code is already on this branch but not in the diff
        text += "\n\nAlready merged before it (not in the diff; what their agents reported):\n" + "\n".join(
            f"- {d.key}: {d.title}. {teams.clip(d.result or 'no summary', 1500)}" for d in deps
        )
    return text


# ---------------------------------------------------------------------------- the step


async def step(
    team_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    sb: SandboxClient | None = None,
    reviewer: Reviewer | None = None,
    chooser: Chooser | None = None,
) -> bool:
    """Move the team forward once. True when it no longer runs (done, needs attention, cancelled, failed)."""
    sb = sb or SandboxClient()
    if reviewer is None:
        from virelo.agents.team_agents import review as reviewer
    if chooser is None:
        from virelo.agents.team_agents import choose as chooser
    try:
        team, tasks, proj = await _load(user_id, team_id)
        if team is None or team.status != "running":
            return True
        p = await _actor(user_id)
        return await _step(team, tasks, proj, p, sb, reviewer, chooser)
    except Halt as e:
        await _update_team(user_id, team_id, status="failed", error=str(e)[:2000], finished_at=_now())
        return True


async def _step(
    team: CodeTeam,
    tasks: list[CodeTeamTask],
    proj: CodeProject,
    p: Principal,
    sb: SandboxClient,
    reviewer,
    chooser=None,
) -> bool:
    from virelo.jobs.handlers.coding import git_identity

    uid = p.user.id
    identity = git_identity(p.user)
    main = target_for(proj)

    # The integration session: the team's branch, where merges, conflict resolution and QA happen.
    integ = await _session(uid, team.integration_session_id)
    if integ is None or integ.status != "active":
        integ = await _open_session(
            p, proj, team, f"{team.title} · integration", team.base_branch, team.branch
        )
        team.integration_session_id, team.base_commit = integ.id, integ.base_commit
        await _update_team(uid, team.id, integration_session_id=integ.id, base_commit=integ.base_commit)
        await _use_model(uid, team, integ, "integration")
    integ_t = session_target(main, integ.id)
    integ_run, integ_answer = await _latest(uid, integ.conversation_id)
    integ_busy = integ_run is not None and integ_run.status in ACTIVE_RUN
    views = _views(tasks)

    # 1. Tasks whose agent may have finished.
    for t in tasks:
        if t.status in ("running", "reviewing"):
            await _check(team, t, tasks, views, p, sb, main, identity, reviewer, chooser)

    # 2. A conflict the integration agent was resolving.
    for t in tasks:
        if t.status == "merging" and not integ_busy:
            cs = await _session(uid, t.session_id)
            merged = cs is not None and await teams.is_merged(sb, main, cs.branch, team.branch)
            clean = await teams.worktree_clean(sb, integ_t)
            if merged and clean:
                sha = await teams.head(sb, main, team.branch)
                await _update_task(uid, t.id, status="merged", merged_commit=sha, finished_at=_now())
                t.status = "merged"
                await _audit(
                    uid, team, "coding.team.merge", task=t.key, commit=sha, resolved_by="integration agent"
                )
            else:
                if not clean:
                    await teams._git(
                        sb, integ_t, "git merge --abort 2>/dev/null; git reset -q --merge 2>/dev/null; true"
                    )
                why = teams.clip(integ_answer, 1500) or "no answer"
                await _update_task(
                    uid,
                    t.id,
                    status="failed",
                    error=f"The integration agent did not merge it cleanly. Its answer: {why}",
                    finished_at=_now(),
                )
                t.status = "failed"

    # 3. Merge approved tasks, in plan order, while the integration session is free and has nothing uncommitted
    # (someone may be editing it by hand: their changes are never merged over).
    can_merge = not integ_busy and not any(t.status == "merging" for t in tasks)
    if (
        can_merge
        and any(t.status == "approved" for t in tasks)
        and not await teams.worktree_clean(sb, integ_t)
    ):
        can_merge = False
        await _update_team(
            uid,
            team.id,
            note="Waiting: the integration session has uncommitted changes. Commit or discard them.",
        )
    elif can_merge and team.note.startswith("Waiting: the integration session"):
        await _update_team(uid, team.id, note="")
    if can_merge:
        for key in teams.order(tasks):
            t = next(x for x in tasks if x.key == key)
            if t.status != "approved":
                continue
            cs = await _session(uid, t.session_id)
            if cs is None:
                await _update_task(
                    uid, t.id, status="failed", error="Its session is gone.", finished_at=_now()
                )
                t.status = "failed"
                continue
            if await teams.is_merged(sb, main, cs.branch, team.branch):  # merged by a step that was cut short
                sha = await teams.head(sb, main, team.branch)
                await _update_task(uid, t.id, status="merged", merged_commit=sha, finished_at=_now())
                t.status = "merged"
                continue
            conflicts = await teams.merge_conflicts(sb, main, team.branch, cs.branch)
            if conflicts is None:
                await _update_task(
                    uid, t.id, status="failed", error="git could not check the merge.", finished_at=_now()
                )
                t.status = "failed"
                continue
            if not conflicts:
                try:
                    sha = await teams.merge(
                        sb, integ_t, cs.branch, f"Merge task {t.key}: {t.title}", identity
                    )
                except SandboxError as e:
                    await _update_task(uid, t.id, status="failed", error=e.message, finished_at=_now())
                    t.status = "failed"
                    continue
                await _update_task(uid, t.id, status="merged", merged_commit=sha, finished_at=_now())
                t.status = "merged"
                await _audit(uid, team, "coding.team.merge", task=t.key, commit=sha)
                continue
            prompt = teams.conflict_prompt(
                task=t,
                task_branch=cs.branch,
                team_branch=team.branch,
                files=conflicts,
                tasks=list(views.values()),
            )
            run_id = await _send(p, integ, prompt)
            if run_id is None:
                break
            await _update_task(
                uid,
                t.id,
                status="merging",
                run_id=run_id,
                review={**(t.review or {}), "conflicts": conflicts},
            )
            t.status = "merging"
            integ_busy = True
            await _audit(uid, team, "coding.team.conflict", task=t.key, files=conflicts[:20])
            break

    # 4. Tasks that can no longer start, then tasks that can.
    status = {t.key: t.status for t in tasks}
    for t in tasks:
        if t.status == "pending":
            bad = [d for d in t.depends_on if status.get(d) in ("failed", "cancelled", "blocked")]
            if bad:
                await _update_task(
                    uid, t.id, status="blocked", error=f"Waits for {', '.join(bad)}, which did not finish."
                )
                t.status = status[t.key] = "blocked"
    # Each attempt is an agent at work. A task with more attempts than the limit still starts when nothing else runs.
    busy = sum(_agents(t) for t in tasks if t.status in BUSY)
    for key in teams.order(tasks):
        t = next(x for x in tasks if x.key == key)
        if t.status != "pending" or (busy and busy + _agents(t) > team.max_parallel):
            continue
        if not all(status.get(d) == "merged" for d in t.depends_on):
            continue
        if await _start(team, t, tasks, views, p, proj):
            busy += _agents(t)

    # 5. The end: QA when everything is merged; otherwise wait, or stop for the user.
    if any(t.status in OPEN for t in tasks):
        return False
    if all(t.status == "merged" for t in tasks):
        return await _qa(
            team, tasks, views, proj, p, sb, integ, integ_t, integ_run, integ_answer, integ_busy, identity
        )
    failed = [t.key for t in tasks if t.status in ("failed", "blocked", "cancelled")]
    await _update_team(
        uid,
        team.id,
        status="needs_attention",
        note=f"{len(failed)} task(s) did not finish ({', '.join(failed)}). Retry or approve them, or cancel the team.",
        finished_at=_now(),
    )
    return True


def _agents(t: CodeTeamTask) -> int:
    """Agents working on the task now: its attempts until one is chosen, then one."""
    if any(c.get("status") == "chosen" for c in (getattr(t, "candidates", None) or [])):
        return 1
    return max(1, getattr(t, "attempts", 1) or 1)


async def _start(team, t: CodeTeamTask, tasks, views, p: Principal, proj) -> bool:
    if (getattr(t, "attempts", 1) or 1) > 1:
        return await _start_attempts(team, t, views, p, proj)
    uid = p.user.id
    cs = await _session(uid, t.session_id)
    if cs is None or cs.status != "active":
        branch = f"virelo/team-{team.id.hex[:6]}-{t.key}-{secrets.token_hex(2)}"
        cs = await _open_session(p, proj, team, f"{team.title} · {t.key}", team.branch, branch)
        await _update_task(uid, t.id, session_id=cs.id)
        t.session_id = cs.id
        await _use_model(uid, team, cs, t.role)
    prompt = teams.task_prompt(
        goal=team.goal,
        task=t,
        branch=cs.branch,
        team_branch=team.branch,
        others=[v for k, v in views.items() if k != t.key],
        done_deps=[views[d] for d in t.depends_on if d in views],
    )
    run_id = await _send(p, cs, prompt)
    if run_id is None:
        return False
    await _update_task(uid, t.id, status="running", run_id=run_id, started_at=_now(), error="")
    t.status = "running"
    return True


async def _start_attempts(team, t: CodeTeamTask, views, p: Principal, proj) -> bool:
    """Start every attempt of a task: a session and branch each, the same instructions. Resumes where a step that
    was cut short (or a turn that could not start yet) left off."""
    uid = p.user.id
    cands = [dict(c) for c in (t.candidates or [])]
    for i in range(t.attempts):
        c = cands[i] if i < len(cands) else None
        cs = await _session(uid, uuid.UUID(c["session_id"])) if c and c.get("session_id") else None
        if cs is not None and cs.status == "active":
            continue
        branch = f"virelo/team-{team.id.hex[:6]}-{t.key}-a{i + 1}-{secrets.token_hex(2)}"
        cs = await _open_session(p, proj, team, f"{team.title} · {t.key} · {i + 1}", team.branch, branch)
        await _use_model(uid, team, cs, t.role)
        c = {"n": i + 1, "session_id": str(cs.id), "branch": cs.branch, "status": "pending"}
        if i < len(cands):
            cands[i] = c
        else:
            cands.append(c)
        await _update_task(uid, t.id, candidates=cands, session_id=uuid.UUID(cands[0]["session_id"]))
    t.candidates, t.session_id = cands, uuid.UUID(cands[0]["session_id"])
    for c in cands:
        if c["status"] != "pending":
            continue
        cs = await _session(uid, uuid.UUID(c["session_id"]))
        prompt = teams.task_prompt(
            goal=team.goal,
            task=t,
            branch=cs.branch,
            team_branch=team.branch,
            others=[v for k, v in views.items() if k != t.key],
            done_deps=[views[d] for d in t.depends_on if d in views],
        )
        run_id = await _send(p, cs, prompt)
        if run_id is None:
            await _update_task(uid, t.id, candidates=cands)
            return False
        c.update(status="running", run_id=str(run_id))
    await _update_task(uid, t.id, candidates=cands, status="running", started_at=_now(), error="")
    t.status = "running"
    return True


async def _compare(team, t: CodeTeamTask, views, p: Principal, sb, main, identity, chooser) -> bool:
    """With several attempts: once every agent finished, drop the attempts that changed files the task does not
    own, changed nothing or whose turn failed, and keep the best of the rest (the chooser compares them). True
    when an attempt is chosen and `t.session_id` is it; False to wait."""
    uid = p.user.id
    cands = [dict(c) for c in (t.candidates or [])]
    if not cands or any(c.get("status") == "chosen" for c in cands):
        return True
    live = []
    for c in cands:
        if c["status"] in ("dropped", "pending"):
            continue
        cs = await _session(uid, uuid.UUID(c["session_id"]))
        if cs is None or cs.status != "active":
            c.update(status="dropped", reason="Its session was archived or deleted.")
            continue
        run, answer = await _latest(uid, cs.conversation_id)
        if run is None or run.status in ACTIVE_RUN:
            return False  # wait for every attempt
        live.append((c, cs, run, answer))
    usable = []
    for c, cs, run, answer in live:
        if run.status != RunStatus.succeeded:
            c.update(status="dropped", reason=f"Its turn {run.status.value}.")
            continue
        tt = session_target(main, cs.id)
        if c["status"] == "running":
            await teams.commit_all(sb, tt, f"{t.title} ({t.key}, attempt {c['n']})", identity)
        changed = await teams.changed_files(sb, tt, cs.base_commit)
        bad = teams.outside(changed, list(t.owns))
        c.update(status="done", changed=changed[:200], result=teams.clip(answer, 1500))
        if bad:
            c.update(
                status="dropped", reason=f"It changed files the task does not own: {', '.join(bad[:10])}"
            )
        elif not changed:
            c.update(status="dropped", reason="It changed nothing.")
        else:
            usable.append((c, cs, tt, answer))
    reason = ""
    if not usable:
        # No attempt is usable as it is: carry on with the first one that is still there, as with one agent
        # (it is asked to put back files it does not own, or to make its changes).
        first = next(((c, cs) for c, cs, run, _ in live if run.status == RunStatus.succeeded), None)
        if first is None:
            await _update_task(
                uid, t.id, candidates=cands, status="failed", finished_at=_now(),
                error="None of the attempts finished: " + "; ".join(
                    f"{c['n']}: {c.get('reason', '')}" for c in cands),
            )  # fmt: skip
            t.status = "failed"
            return False
        keep, keep_cs = first
        reason = "No attempt was usable as it was; carrying on with this one."
    elif len(usable) == 1:
        keep, keep_cs = usable[0][0], usable[0][1]
        reason = "The only usable attempt."
    else:
        attempts = []
        for c, cs, tt, answer in usable:
            diff, truncated = await teams.diff_text(sb, tt, cs.base_commit)
            attempts.append({"diff": diff, "truncated": truncated, "summary": teams.clip(answer)})
        try:
            choice = await chooser(
                task=_task_text(t, views),
                attempts=attempts,
                **_with_model(await _agent_model(uid, team, "reviewer")),
            )
        except Halt:
            raise
        except Exception as e:  # the model is down or gave no valid answer: try again on the next step
            log.warning("team %s task %s: choosing an attempt failed: %s", team.id, t.key, e)
            await _update_task(uid, t.id, candidates=cands)
            t.candidates = cands
            return False
        keep, keep_cs = usable[choice.best - 1][0], usable[choice.best - 1][1]
        reason = teams.clip(choice.reason or "", 2000)
    for c in cands:
        if c is keep:
            c.update(status="chosen", reason=reason)
        elif c["status"] == "done":
            c.update(status="not_chosen")
    await _update_task(uid, t.id, candidates=cands, session_id=keep_cs.id)
    t.candidates, t.session_id = cands, keep_cs.id
    await _audit(uid, team, "coding.team.attempt.chosen", task=t.key, attempt=keep["n"], of=len(cands))
    return True


async def _check(
    team, t: CodeTeamTask, tasks, views, p: Principal, sb, main, identity, reviewer, chooser=None
) -> None:
    uid = p.user.id
    several = t.status == "running" and (getattr(t, "attempts", 1) or 1) > 1
    if several and not await _compare(team, t, views, p, sb, main, identity, chooser):
        return
    cs = await _session(uid, t.session_id)
    if cs is None or cs.status != "active":
        await _update_task(
            uid, t.id, status="failed", error="Its session was archived or deleted.", finished_at=_now()
        )
        t.status = "failed"
        return
    run, answer = await _latest(uid, cs.conversation_id)
    if run is None:  # the first message never went out
        await _update_task(uid, t.id, status="pending")
        t.status = "pending"
        return
    if run.status in ACTIVE_RUN:
        return
    if t.status == "running" and run.status != RunStatus.succeeded:
        if t.retries < teams.MAX_RETRIES:
            run_id = await _send(p, cs, teams.continue_prompt(run.status.value))
            if run_id is not None:
                await _update_task(uid, t.id, retries=t.retries + 1, run_id=run_id)
            return
        await _update_task(
            uid,
            t.id,
            status="failed",
            error=f"The agent's turn {run.status.value}: {(run.error or '')[:500]}",
            finished_at=_now(),
        )
        t.status = "failed"
        return

    tt = session_target(main, cs.id)
    if t.status == "running":
        await teams.commit_all(sb, tt, f"{t.title} ({t.key})", identity)
    changed = await teams.changed_files(sb, tt, cs.base_commit)
    violations = teams.outside(changed, list(t.owns))
    restored = list(t.violations) if t.status == "reviewing" else []  # files put back on an earlier step
    result = teams.clip(answer) if t.status == "running" else t.result
    views[t.key].result = result
    if violations:
        if t.rounds < teams.MAX_ROUNDS:
            run_id = await _send(p, cs, teams.ownership_fix_prompt(violations, list(t.owns), cs.base_commit))
            if run_id is not None:
                await _update_task(
                    uid,
                    t.id,
                    status="running",
                    violations=violations,
                    rounds=t.rounds + 1,
                    run_id=run_id,
                    result=result,
                )
            return
        # Asked enough: put those files back ourselves, and review what is left. The task keeps the list.
        try:
            await teams.restore(
                sb, tt, cs.base_commit, violations, f"Put back files {t.key} does not own", identity
            )
            changed = await teams.changed_files(sb, tt, cs.base_commit)
        except SandboxError as e:
            await _update_task(
                uid,
                t.id,
                status="failed",
                violations=violations,
                changed=changed,
                result=result,
                error=f"It changed files it does not own ({', '.join(violations[:10])}), and they could not be "
                f"put back: {e.message}",
                finished_at=_now(),
            )
            t.status = "failed"
            return
        restored = violations
        await _audit(uid, team, "coding.team.restore", task=t.key, files=violations[:20])
    if changed and t.status == "running" and await _claims_check(t, p, sb, cs, tt, result, changed, restored):
        return
    if not changed and t.rounds < teams.MAX_ROUNDS and not (t.review or {}).get("no_changes_asked"):
        # Models sometimes answer with the code instead of writing it: say so once before taking "no changes".
        run_id = await _send(p, cs, teams.no_changes_prompt())
        if run_id is not None:
            await _update_task(
                uid, t.id, status="running", result=result, rounds=t.rounds + 1, run_id=run_id,
                review={**(t.review or {}), "no_changes_asked": True},
            )  # fmt: skip
            t.status = "running"
            return
    if not changed:
        await _update_task(
            uid, t.id, status="merged", changed=[], violations=restored, result=result, finished_at=_now(),
            review={"skipped": "no changes"},
        )  # fmt: skip
        t.status = "merged"
        return
    if not team.review:
        await _update_task(uid, t.id, status="approved", changed=changed, violations=restored, result=result)
        t.status = "approved"
        return
    await _update_task(uid, t.id, status="reviewing", changed=changed, violations=restored, result=result)
    diff, truncated = await teams.diff_text(sb, tt, cs.base_commit)
    try:
        verdict = await reviewer(
            task=_task_text(t, views), diff=diff, truncated=truncated, summary=result,
            **_with_model(await _agent_model(uid, team, "reviewer")),
        )  # fmt: skip
    except Halt:
        raise
    except Exception as e:  # the model is down or gave no valid answer: try again on the next step
        log.warning("team %s task %s: review failed: %s", team.id, t.key, e)
        return
    review = {  # keeps what was asked before (claims, no changes): each is asked once
        **(t.review or {}),
        "approve": bool(verdict.approve),
        "notes": teams.clip(verdict.notes, 3000),
        "round": t.rounds,
    }
    if verdict.approve:
        await _update_task(uid, t.id, status="approved", review=review)
        t.status = "approved"
    elif t.rounds < teams.MAX_ROUNDS:
        shown = await teams.read_files(sb, tt, changed[:4])
        run_id = await _send(p, cs, teams.review_fix_prompt(verdict.notes or "Improve the changes.", shown))
        if run_id is not None:
            await _update_task(uid, t.id, status="running", review=review, rounds=t.rounds + 1, run_id=run_id)
            t.status = "running"
    else:
        await _update_task(
            uid,
            t.id,
            status="failed",
            review=review,
            error="The reviewer did not approve it. Read the notes, then retry the task or approve it yourself.",
            finished_at=_now(),
        )
        t.status = "failed"


async def _claims_check(
    t, p: Principal, sb, cs, tt, result: str, changed: list[str], restored: list[str]
) -> bool:
    """Once per task: when the agent's summary claims files or names its branch does not have, show it the files
    as they are and ask it to make the changes. True when it was asked (wait for its turn)."""
    if t.rounds >= teams.MAX_ROUNDS or (t.review or {}).get("claims_asked"):
        return False
    diff, truncated = await teams.diff_text(sb, tt, cs.base_commit)
    gaps = teams.claim_gaps(result, list(t.owns), changed, None if truncated else diff)
    if not gaps["paths"] and not gaps["names"]:
        return False
    files = await teams.read_files(sb, tt, list(dict.fromkeys(gaps["paths"] + changed))[:4])
    run_id = await _send(p, cs, teams.claims_prompt(gaps, files))
    if run_id is None:
        return True  # try again on the next step
    await _update_task(
        p.user.id, t.id, status="running", result=result, changed=changed, violations=restored,
        rounds=t.rounds + 1, run_id=run_id, review={**(t.review or {}), "claims_asked": True, "claims": gaps},
    )  # fmt: skip
    t.status = "running"
    return True


async def _qa(
    team, tasks, views, proj, p, sb, integ, integ_t, integ_run, integ_answer, integ_busy, identity
) -> bool:
    uid = p.user.id
    qa = dict(team.qa or {})
    if not qa:
        prompt = teams.qa_prompt(
            goal=team.goal, team_branch=team.branch, qa_command=team.qa_command, tasks=list(views.values())
        )
        run_id = await _send(p, integ, prompt)
        if run_id is not None:
            await _update_team(uid, team.id, qa={"status": "running", "run_id": str(run_id)})
        return False
    if qa.get("status") != "running" or integ_busy:
        return False
    if integ_run is None or str(integ_run.id) != qa.get("run_id"):
        return False
    verdict = teams.qa_verdict(integ_answer) if integ_run.status == RunStatus.succeeded else None
    await teams.commit_all(sb, integ_t, "QA fixes", identity)
    qa.update(
        status="done",
        verdict=verdict or "NONE",
        run_status=integ_run.status.value,
        summary=teams.clip(integ_answer, 4000),
    )
    passed = verdict == "PASS"
    if team.qa_command:
        qa["command"] = await _qa_command(uid, team, proj, sb, integ_t)
        earlier = qa.get("earlier") or {}
        if not _command_ok(qa["command"]) and _command_ok(earlier.get("command")) and earlier.get("commit"):
            # The fix round broke a command that passed before it: put the branch back to where it passed.
            await teams.reset_to(sb, integ_t, earlier["commit"])
            qa["undone"] = qa["command"]
            qa["command"] = await _qa_command(uid, team, proj, sb, integ_t)
            await _audit(uid, team, "coding.team.qa.undo", commit=earlier["commit"])
            passed = verdict == "PASS" or earlier.get("verdict") == "PASS"
        passed = passed and _command_ok(qa["command"])
    qa["passed"] = passed
    sha = await teams.head(sb, integ_t)
    fixable = not (qa.get("command") or {}).get("refused")  # a refused command stays refused
    if not passed and fixable and qa.get("round", 0) < teams.QA_FIX_ROUNDS:
        # Once more: the QA agent gets what failed and fixes it, then QA runs again.
        if qa["verdict"] == "NONE" and _command_ok(qa.get("command")):
            # The QA agent stopped before a verdict, but nothing is known to be broken: check again, not "fix".
            prompt = teams.qa_retry_prompt(team_branch=team.branch, qa_command=team.qa_command)
        else:
            prompt = teams.qa_fix_prompt(
                team_branch=team.branch,
                qa_command=team.qa_command,
                verdict=qa["verdict"],
                report=integ_answer,
                command=qa.get("command"),
            )
        run_id = await _send(p, integ, prompt)
        if run_id is not None:
            earlier = {k: qa[k] for k in ("verdict", "summary", "command", "run_status") if k in qa}
            earlier["commit"] = sha
            await _update_team(
                uid,
                team.id,
                qa={
                    "status": "running",
                    "run_id": str(run_id),
                    "round": qa.get("round", 0) + 1,
                    "earlier": earlier,
                },
                note="QA found problems; the QA agent is fixing them, then QA runs again.",
            )
            await _audit(uid, team, "coding.team.qa", passed=False, commit=sha, fixing=True)
            return False
    await _update_team(
        uid,
        team.id,
        qa=qa,
        status="done" if passed else "needs_attention",
        note=""
        if passed
        else "QA did not pass: read its report, fix it in the integration session, then run QA again.",
        finished_at=_now(),
    )
    await _audit(uid, team, "coding.team.qa", passed=passed, commit=sha)
    return True


def _command_ok(command: dict | None) -> bool:
    """True when there is no QA command result to hold against the branch, or it passed."""
    return not command or (command.get("exit_code") == 0 and not command.get("refused"))


async def _qa_command(uid, team, proj, sb, integ_t) -> dict:
    async with db_session(uid) as s:
        env = await coding_env.load(s, proj.id)
    try:
        res = await ops.run_command(
            sb, integ_t, proj.settings, team.qa_command, timeout_s=900, env=env.values, mask=env.mask
        )
    except SandboxError as e:
        return {"command": team.qa_command, "exit_code": -1, "refused": "", "output": e.message}
    out = (res.stdout + ("\n" + res.stderr if res.stderr else "")).strip()
    return {
        "command": team.qa_command,
        "exit_code": res.exit_code,
        "refused": res.refused or "",
        "output": out[-6000:],
        "timed_out": res.timed_out,
    }
