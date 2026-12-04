# SPDX-License-Identifier: AGPL-3.0-or-later
"""The durable interpreter of an automation graph.

`AutomationRun` walks the DAG (engine.DagState): ready nodes start in parallel (up to limits.max_parallel),
each with its own timeout and retries; conditions and approvals choose branches; agent nodes run the agent
durably inside this workflow (each model and tool call is an activity); job nodes run the job as a child
workflow; approvals wait for a signal with a timeout; delays are durable timers. Node outputs live in the
database (see activities.py). A crashed worker resumes the run where it was; cancelling the workflow cancels
what is in flight and records the run as cancelled.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, CancelledError, ChildWorkflowError

with workflow.unsafe.imports_passed_through():
    from pydantic_ai import UsageLimits
    from pydantic_ai.durable_exec.temporal import PydanticAIWorkflow

    from virelo.agents.deps import ChatDeps
    from virelo.agents.specialists import SPECIALIST_AGENTS
    from virelo.automation import graph
    from virelo.automation.activities import (
        ApprovalCloseIn,
        EngineLimits,
        ExecIn,
        FinishIn,
        JobCreateIn,
        NodeResult,
        RunEnd,
        RunInput,
        SkipIn,
        StepUpdate,
        automation_approval_close,
        automation_approval_open,
        automation_begin,
        automation_end,
        automation_execute,
        automation_finish_agent,
        automation_finish_job,
        automation_job_create,
        automation_prepare,
        automation_skip,
        automation_step,
    )
    from virelo.automation.agent import AGENTS, automation_agent
    from virelo.automation.engine import DagState
    from virelo.jobs.runtime import JobWorkflow

DB = dict(
    start_to_close_timeout=timedelta(seconds=60),
    retry_policy=RetryPolicy(maximum_attempts=10, initial_interval=timedelta(seconds=1)),
)


def _cause(e: BaseException) -> str:
    while isinstance(e, (ActivityError, ChildWorkflowError)) and e.cause is not None:
        e = e.cause
    return getattr(e, "message", None) or str(e) or type(e).__name__


class RunTimedOut(Exception):
    pass


@dataclass
class Outcome:
    ok: bool
    branch: str | None = None
    error: str = ""
    executions: int = 1


@workflow.defn(name="AutomationRun")
class AutomationRunWorkflow(PydanticAIWorkflow):
    __pydantic_ai_agents__ = [automation_agent, *SPECIALIST_AGENTS.values()]

    @workflow.init
    def __init__(self, inp: RunInput) -> None:
        self.decided: set[str] = set()
        self.status: dict[str, str] = {}
        self.run_id = inp.run_id
        self.actor_id = ""
        self.workspace_id = ""
        # Replaced by the values automation_begin recorded in history (see activities.EngineLimits).
        self.lim = EngineLimits()
        self.budget = self.lim.max_step_executions

    @workflow.signal
    def approval_decided(self, node_id: str) -> None:
        self.decided.add(node_id)

    @workflow.query
    def node_status(self) -> dict[str, str]:
        return dict(self.status)

    # ------------------------------------------------------------------ main loop

    @workflow.run
    async def run(self, inp: RunInput) -> str:
        plan = await workflow.execute_activity(automation_begin, inp, **DB)
        if plan.skip:
            return plan.reason
        self.run_id, self.actor_id, self.workspace_id = plan.run_id, plan.actor_id, plan.workspace_id
        self.lim = lim = plan.limits
        self.budget = lim.max_step_executions
        g = graph.Graph.model_validate(plan.graph)
        state = DagState(g, plan.trigger_node_id)
        state.succeed(plan.trigger_node_id)
        self.status = state.status
        deadline = workflow.now() + timedelta(seconds=plan.seconds_left)
        tasks: dict[asyncio.Task, str] = {}
        failure = ""
        try:
            reported: set[str] = set()
            while True:
                ready = state.advance()
                skipped = sorted(k for k, v in state.status.items() if v == "skipped" and k not in reported)
                if skipped:
                    reported.update(skipped)
                    await workflow.execute_activity(automation_skip, SkipIn(self.run_id, skipped), **DB)
                for nid in ready:
                    if len(tasks) >= lim.max_parallel:
                        break
                    state.start(nid)
                    tasks[asyncio.ensure_future(self._node(g.node(nid), deadline))] = nid
                if not tasks:
                    break
                left = (deadline - workflow.now()).total_seconds()
                if left <= 0:
                    raise RunTimedOut
                done, _ = await workflow.wait(list(tasks), timeout=left, return_when=asyncio.FIRST_COMPLETED)
                if not done:
                    raise RunTimedOut
                for t in sorted(done, key=lambda x: tasks[x]):
                    nid = tasks.pop(t)
                    out: Outcome = t.result()
                    self.budget -= max(0, out.executions)
                    if out.ok:
                        state.succeed(nid, out.branch)
                    elif not state.fail(nid) and not failure:
                        failure = f"{g.node(nid).label or nid}: {out.error}"
                if failure or self.budget < 0:
                    failure = failure or "The run used up its step budget."
                    await self._cancel(tasks)
                    break
        except RunTimedOut:
            await self._cancel(tasks)
            await workflow.execute_activity(
                automation_end, RunEnd(self.run_id, "failed", "The run exceeded its maximum run time."), **DB
            )
            return self.run_id
        except (asyncio.CancelledError, CancelledError):
            await asyncio.shield(self._cancel(tasks))
            await asyncio.shield(
                workflow.execute_activity(automation_end, RunEnd(self.run_id, "cancelled", "Cancelled"), **DB)
            )
            raise
        await workflow.execute_activity(
            automation_end, RunEnd(self.run_id, "failed" if failure else "succeeded", failure), **DB
        )
        return self.run_id

    async def _cancel(self, tasks: dict[asyncio.Task, str]) -> None:
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        tasks.clear()

    async def _record_failure(self, node_id: str, error: str) -> Outcome:
        await workflow.execute_activity(
            automation_step, StepUpdate(self.run_id, node_id, "failed", error), **DB
        )
        return Outcome(False, error=error)

    # ------------------------------------------------------------------ nodes

    def _timeout(self, node: graph.NodeIn) -> int:
        return graph.timeout_s(node, self.lim.max_node_timeout_s)

    def _retries(self, node: graph.NodeIn) -> int:
        return graph.retries(node, self.lim.max_retries)

    async def _node(self, node: graph.NodeIn, deadline) -> Outcome:
        spec = graph.NODE_TYPES[node.type]
        try:
            if node.type == "agent.run":
                return await self._agent(node)
            if node.type == "job.submit":
                return await self._job(node)
            if node.type == "approval":
                return await self._approval(node, deadline)
            if node.type == "delay":
                return await self._delay(node, deadline)
            assert not spec.in_workflow
            loops = self.lim.max_loop_items if node.for_each.strip() else 1
            res: NodeResult = await workflow.execute_activity(
                automation_execute,
                ExecIn(self.run_id, node.id, max(0, self.budget)),
                start_to_close_timeout=timedelta(seconds=self._timeout(node) * loops + 30),
                retry_policy=RetryPolicy(
                    maximum_attempts=self._retries(node) + 1,
                    initial_interval=timedelta(seconds=2),
                    backoff_coefficient=2.0,
                    maximum_interval=timedelta(minutes=2),
                ),
            )
            return Outcome(res.ok, res.branch, res.error, res.executions)
        except ActivityError as e:
            if isinstance(e.cause, CancelledError):
                raise asyncio.CancelledError from e
            return await self._record_failure(node.id, _cause(e))

    async def _agent(self, node: graph.NodeIn) -> Outcome:
        prep = await workflow.execute_activity(
            automation_prepare,
            ExecIn(self.run_id, node.id, max(0, self.budget)),
            **DB,
        )
        if prep.done:
            return Outcome(True, prep.branch, executions=0)
        agent = AGENTS[prep.agent]
        attempts = self._retries(node) + 1
        texts: list[str] = []
        usage = {"input_tokens": 0, "output_tokens": 0, "requests": 0}
        for prompt in prep.items:
            last = ""
            for attempt in range(attempts):
                deps = ChatDeps(user_id=self.actor_id, workspace_id=self.workspace_id)
                try:
                    result = await asyncio.wait_for(
                        agent.run(
                            prompt,
                            deps=deps,
                            usage_limits=UsageLimits(
                                request_limit=self.lim.agent_request_limit,
                                tool_calls_limit=self.lim.agent_max_tool_calls,
                            ),
                        ),
                        timeout=self._timeout(node),
                    )
                except (asyncio.CancelledError, CancelledError):
                    raise
                except TimeoutError:
                    last = f"The agent did not finish within {self._timeout(node)} s."
                except Exception as e:
                    last = f"{type(e).__name__}: {_cause(e)}"
                else:
                    u = result.usage()
                    usage["input_tokens"] += u.input_tokens + deps.sub_input_tokens
                    usage["output_tokens"] += u.output_tokens + deps.sub_output_tokens
                    usage["requests"] += u.requests + deps.sub_requests
                    texts.append(result.output)
                    last = ""
                    break
                if attempt + 1 < attempts:
                    await workflow.sleep(timedelta(seconds=min(60, 5 * 2**attempt)))
            if last:
                return await self._record_failure(node.id, last)
        res = await workflow.execute_activity(
            automation_finish_agent,
            FinishIn(self.run_id, node.id, texts, usage, prep.looped),
            **DB,
        )
        return Outcome(res.ok, None, res.error, res.executions)

    async def _job(self, node: graph.NodeIn) -> Outcome:
        try:
            prep = await workflow.execute_activity(
                automation_prepare, ExecIn(self.run_id, node.id, max(0, self.budget)), **DB
            )
        except ActivityError as e:
            return await self._record_failure(node.id, _cause(e))
        if prep.done:
            return Outcome(True, executions=0)
        job_ids: list[str] = []
        for i, item in enumerate(prep.items):
            try:
                job_id = await workflow.execute_activity(
                    automation_job_create,
                    JobCreateIn(self.run_id, node.id, i, item),
                    start_to_close_timeout=timedelta(seconds=60),
                    retry_policy=RetryPolicy(
                        maximum_attempts=6, initial_interval=timedelta(seconds=10), backoff_coefficient=2.0
                    ),
                )
            except ActivityError as e:
                return await self._record_failure(node.id, _cause(e))
            job_ids.append(job_id)
            try:
                await asyncio.wait_for(
                    workflow.execute_child_workflow(
                        JobWorkflow.run,
                        job_id,
                        id=f"job-{job_id}",
                        task_queue=self.lim.task_queue,
                        parent_close_policy=workflow.ParentClosePolicy.REQUEST_CANCEL,
                    ),
                    timeout=self._timeout(node),
                )
            except TimeoutError:
                return await self._record_failure(node.id, f"Job {job_id} did not finish in time.")
            except ChildWorkflowError:
                pass  # the outcome is read from the job row below
        res = await workflow.execute_activity(
            automation_finish_job, FinishIn(self.run_id, node.id, job_ids, {}, prep.looped), **DB
        )
        return Outcome(res.ok, None, res.error, res.executions)

    async def _approval(self, node: graph.NodeIn, deadline) -> Outcome:
        try:
            opened = await workflow.execute_activity(
                automation_approval_open, ExecIn(self.run_id, node.id), **DB
            )
        except ActivityError as e:
            return await self._record_failure(node.id, _cause(e))
        timeout = min(opened.timeout_s, max(0.0, (deadline - workflow.now()).total_seconds()))
        expires = workflow.now() + timedelta(seconds=timeout)
        while True:
            timed_out = False
            if not opened.already_decided:
                try:
                    await workflow.wait_condition(
                        lambda: node.id in self.decided, timeout=timedelta(seconds=timeout)
                    )
                except TimeoutError:
                    timed_out = True
            res = await workflow.execute_activity(
                automation_approval_close, ApprovalCloseIn(self.run_id, node.id, timed_out), **DB
            )
            if res.error == "pending" and not timed_out:
                # A signal arrived but the decision is not visible yet; wait for the next one or the timeout.
                self.decided.discard(node.id)
                opened.already_decided = False
                timeout = max(1.0, (expires - workflow.now()).total_seconds())
                continue
            return Outcome(res.ok, res.branch, res.error)

    async def _delay(self, node: graph.NodeIn, deadline) -> Outcome:
        cfg = graph.Delay.model_validate(node.config)
        await workflow.execute_activity(automation_step, StepUpdate(self.run_id, node.id, "waiting"), **DB)
        # Not capped at the run deadline: a delay that outlives the run is cancelled by the deadline itself.
        # Capping it made the delay's timer and the deadline fire at the same instant, a race that could
        # leave the run hanging.
        seconds = min(cfg.seconds(), self.lim.max_delay_seconds)
        await workflow.sleep(timedelta(seconds=seconds))
        await workflow.execute_activity(
            automation_step,
            StepUpdate(self.run_id, node.id, "succeeded", output={"waited_seconds": round(seconds, 3)}),
            **DB,
        )
        return Outcome(True)


WORKFLOWS = [AutomationRunWorkflow]
