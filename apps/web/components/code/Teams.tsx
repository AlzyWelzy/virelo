// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

// Coding teams in the IDE (docs/CODING_TEAMS.md): several agents on one goal. Each task runs in its own coding
// session and branch; its changes are checked against the files it owns, reviewed, and merged into the team's
// branch, where QA runs at the end. The team works on the server: closing the page does not stop it.
import Link from "next/link";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, errorMessage } from "@/lib/api";
import {
  parsePlan,
  planText,
  TASK_STATUS_LABEL,
  TEAM_STATUS_LABEL,
  teamBadge,
  teamLive,
  type Team,
  type TeamTask,
} from "@/lib/coding";
import { relativeTime } from "@/lib/format";
import { IconGitBranch, IconPlus, IconRefresh, IconUsers } from "../icons";
import { Markdown } from "../Markdown";
import { Alert, ConfirmDialog, Dialog, Field, LoadingState, SubmitButton } from "../ui";

const sessionUrl = (workspaceId: string, projectId: string, session: string) =>
  `/w/${workspaceId}/code/${projectId}?session=${encodeURIComponent(session)}`;

function counts(t: Team): string {
  const c = t.task_counts ?? {};
  const total = Object.values(c).reduce((a, b) => a + (b ?? 0), 0);
  if (!total) return t.status === "planning" ? "planning the tasks" : "no tasks";
  return `${c.merged ?? 0} of ${total} merged`;
}

/* ------------------------------------------------------------------ the list (IDE side panel) */

export function TeamsPanel({ workspaceId, projectId, writable, branches }: {
  workspaceId: string;
  projectId: string;
  writable: boolean;
  branches: { current: string; branches: string[] } | null;
}) {
  const [rows, setRows] = useState<Team[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [newOpen, setNewOpen] = useState(false);
  const [open, setOpen] = useState<string | null>(null);
  const load = useCallback(async () => {
    setError(null);
    try {
      setRows(await api<Team[]>(`/code/projects/${projectId}/teams`));
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [projectId]);
  useEffect(() => {
    load();
  }, [load]);
  useEffect(() => {
    if (!rows?.some((t) => teamLive(t.status))) return;
    const t = window.setInterval(load, 5000);
    return () => window.clearInterval(t);
  }, [rows, load]);

  return (
    <div className="flex flex-col gap-2 p-2">
      <div className="flex items-center gap-1">
        {writable ? (
          <button type="button" className="btn btn-primary btn-sm" onClick={() => setNewOpen(true)}>
            <IconPlus size={14} /> New team
          </button>
        ) : null}
        <button type="button" className="icon-btn ml-auto size-7" onClick={load} aria-label="Refresh teams">
          <IconRefresh size={14} />
        </button>
      </div>
      {error ? <Alert kind="danger">{error}</Alert> : null}
      {!rows ? (
        <LoadingState label="Loading teams…" />
      ) : rows.length === 0 ? (
        <p className="px-1 text-sm text-muted">
          No teams yet. A team splits a goal into tasks and gives each to its own agent, on its own branch. Their work is reviewed and merged into one branch, then checked as a whole.
        </p>
      ) : (
        <ul className="flex flex-col gap-0.5" aria-label="Teams">
          {rows.map((t) => (
            <li key={t.id}>
              <button type="button" className="block w-full rounded-md px-2 py-1.5 text-left hover:bg-surface-3" onClick={() => setOpen(t.id)}>
                <span className="flex items-center gap-2">
                  <span className="min-w-0 flex-1 truncate text-sm font-medium">{t.title}</span>
                  <span className={teamBadge(t.status)}>{TEAM_STATUS_LABEL[t.status]}</span>
                </span>
                <span className="flex items-center gap-1 truncate text-xs text-muted">
                  <IconUsers size={11} className="shrink-0" />
                  <span className="truncate">{counts(t)}</span>
                  <span className="shrink-0">· {relativeTime(t.updated_at)}</span>
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
      <NewTeamDialog
        open={newOpen}
        projectId={projectId}
        branches={branches}
        onClose={() => setNewOpen(false)}
        onCreated={(t) => {
          load();
          setOpen(t.id);
        }}
      />
      {open ? (
        <TeamDialog workspaceId={workspaceId} projectId={projectId} teamId={open} writable={writable} onClose={() => setOpen(null)} onChanged={load} />
      ) : null}
    </div>
  );
}

/* ------------------------------------------------------------------ new team */

const PLAN_EXAMPLE = `[
  {"key": "api", "role": "backend", "title": "Items API", "instructions": "Add GET/POST /items backed by SQLite.",
   "owns": ["app/"]},
  {"key": "ui", "role": "frontend", "title": "Items page", "instructions": "List and add items using the API.",
   "owns": ["web/"], "depends_on": ["api"]}
]`;

export function NewTeamDialog({ open, projectId, branches, onClose, onCreated }: {
  open: boolean;
  projectId: string;
  branches: { current: string; branches: string[] } | null;
  onClose: () => void;
  onCreated: (t: Team) => void;
}) {
  const [title, setTitle] = useState("");
  const [goal, setGoal] = useState("");
  const [base, setBase] = useState("");
  const [parallel, setParallel] = useState(2);
  const [review, setReview] = useState(true);
  const [qa, setQa] = useState("");
  const [planFirst, setPlanFirst] = useState(true);
  const [ownPlan, setOwnPlan] = useState(false);
  const [plan, setPlan] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!open) return;
    setTitle("");
    setGoal("");
    setBase(branches?.current ?? "");
    setParallel(2);
    setReview(true);
    setQa("");
    setPlanFirst(true);
    setOwnPlan(false);
    setPlan("");
    setError(null);
    setBusy(false);
  }, [open, branches]);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    const body: Record<string, unknown> = { title: title.trim(), goal: goal.trim(), max_parallel: parallel, review, qa_command: qa.trim(), start: !planFirst };
    if (base) body.base_branch = base;
    if (ownPlan) {
      try {
        body.tasks = parsePlan(plan);
      } catch (err) {
        setError(errorMessage(err));
        return;
      }
    }
    setBusy(true);
    try {
      const t = await api<Team>(`/code/projects/${projectId}/teams`, { body });
      onCreated(t);
      onClose();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog open={open} onClose={() => !busy && onClose()} title="New team" description="Agents split the goal between them, each on its own branch. Their work is merged into a new branch: the project's checkout is not touched." wide>
      <form onSubmit={submit} className="flex flex-col gap-4 pb-1">
        {error ? <Alert kind="danger">{error}</Alert> : null}
        <Field label="Name" htmlFor="nt-title">
          <input id="nt-title" className="input" value={title} maxLength={300} onChange={(e) => setTitle(e.target.value)} placeholder="e.g. Items feature" required autoFocus />
        </Field>
        <Field label="Goal" htmlFor="nt-goal" hint="What the finished work should do. The planner reads the project's files to split it into tasks.">
          <textarea id="nt-goal" className="textarea min-h-24" value={goal} maxLength={50000} onChange={(e) => setGoal(e.target.value)} required />
        </Field>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Start from branch" htmlFor="nt-base">
            {branches?.branches.length ? (
              <select id="nt-base" className="select" value={base} onChange={(e) => setBase(e.target.value)}>
                {branches.branches.map((b) => (
                  <option key={b} value={b}>
                    {b}
                    {b === branches.current ? " (checked out)" : ""}
                  </option>
                ))}
              </select>
            ) : (
              <input id="nt-base" className="input font-mono" value={base} onChange={(e) => setBase(e.target.value)} placeholder="the checked-out branch" />
            )}
          </Field>
          <Field label="Agents at work at once" htmlFor="nt-parallel" hint="Also limited by your concurrent-run allowance.">
            <select id="nt-parallel" className="select" value={parallel} onChange={(e) => setParallel(Number(e.target.value))}>
              {[1, 2, 3, 4].map((n) => (
                <option key={n} value={n}>
                  {n}
                </option>
              ))}
            </select>
          </Field>
        </div>
        <Field label="QA command (optional)" htmlFor="nt-qa" hint="Run on the merged branch at the end, e.g. the tests. It must pass for the team to be done.">
          <input id="nt-qa" className="input font-mono" value={qa} maxLength={2000} onChange={(e) => setQa(e.target.value)} placeholder="e.g. pytest -q" />
        </Field>
        <div className="flex flex-col gap-2 text-sm">
          <label className="flex items-center gap-2">
            <input type="checkbox" checked={review} onChange={(e) => setReview(e.target.checked)} />
            Review each task&apos;s changes before merging them
          </label>
          <label className="flex items-center gap-2">
            <input type="checkbox" checked={planFirst} onChange={(e) => setPlanFirst(e.target.checked)} />
            Let me read the plan before the agents start
          </label>
          <label className="flex items-center gap-2">
            <input type="checkbox" checked={ownPlan} onChange={(e) => setOwnPlan(e.target.checked)} />
            I&apos;ll give the tasks myself
          </label>
        </div>
        {ownPlan ? (
          <Field label="Tasks (JSON)" htmlFor="nt-plan" hint="Each task: key, role, title, instructions, owns (path patterns of the files it may change), and optionally acceptance and depends_on.">
            <textarea id="nt-plan" className="textarea min-h-48 font-mono text-xs" value={plan} onChange={(e) => setPlan(e.target.value)} placeholder={PLAN_EXAMPLE} spellCheck={false} />
          </Field>
        ) : null}
        <div className="flex justify-end gap-2">
          <button type="button" className="btn btn-secondary" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <SubmitButton busy={busy} disabled={!title.trim() || !goal.trim() || (ownPlan && !plan.trim())}>
            {planFirst ? (ownPlan ? "Save plan" : "Plan") : "Start team"}
          </SubmitButton>
        </div>
      </form>
    </Dialog>
  );
}

/* ------------------------------------------------------------------ one team */

function TaskRow({ task, team, workspaceId, projectId, writable, act }: {
  task: TeamTask;
  team: Team;
  workspaceId: string;
  projectId: string;
  writable: boolean;
  act: (path: string, body?: unknown) => Promise<void>;
}) {
  const stopped = task.status === "failed" || task.status === "blocked" || task.status === "cancelled";
  const notes = task.review?.notes;
  return (
    <li className="rounded-md border border-border p-2">
      <details>
        <summary className="flex cursor-pointer list-none items-center gap-2">
          <span className="font-mono text-xs text-muted">{task.key}</span>
          <span className="min-w-0 flex-1 truncate text-sm font-medium">{task.title}</span>
          <span className="badge">{task.role}</span>
          <span className={teamBadge(task.status)}>
            {TASK_STATUS_LABEL[task.status]}
            {task.rounds ? ` · round ${task.rounds + 1}` : ""}
          </span>
        </summary>
        <div className="mt-2 flex flex-col gap-2 text-sm">
          <p className="whitespace-pre-wrap">{task.instructions}</p>
          {task.acceptance ? <p className="text-muted">Done when: {task.acceptance}</p> : null}
          <p className="text-xs text-muted">
            Owns <span className="font-mono">{task.owns.join(", ")}</span>
            {task.depends_on.length ? <> · waits for {task.depends_on.join(", ")}</> : null}
          </p>
          {task.error ? <Alert kind="danger">{task.error}</Alert> : null}
          {task.violations.length ? (
            <Alert
              kind="warning"
              title={
                task.status === "running" || (task.status === "failed" && task.error.includes("could not be put back"))
                  ? "Changed files it does not own"
                  : "Changed files it does not own, put back as they were"
              }
            >
              <span className="font-mono text-xs">{task.violations.join(", ")}</span>
            </Alert>
          ) : null}
          {notes ? (
            <Alert kind={task.review.approve ? "success" : "warning"} title={task.review.approve ? "Approved by the reviewer" : "Reviewer's notes"}>
              <Markdown text={notes} />
            </Alert>
          ) : null}
          {task.review?.conflicts?.length ? (
            <p className="text-xs text-muted">
              Merge conflicts resolved by the integration agent in <span className="font-mono">{task.review.conflicts.join(", ")}</span>
            </p>
          ) : null}
          {task.changed.length ? (
            <p className="text-xs text-muted">
              Changed <span className="font-mono">{task.changed.slice(0, 20).join(", ")}{task.changed.length > 20 ? ` and ${task.changed.length - 20} more` : ""}</span>
            </p>
          ) : null}
          {task.result ? (
            <div>
              <p className="text-xs font-semibold">The agent&apos;s summary</p>
              <div className="text-xs">
                <Markdown text={task.result} />
              </div>
            </div>
          ) : null}
          <div className="flex flex-wrap items-center gap-2">
            {task.session_id ? (
              <Link className="btn btn-secondary btn-sm" href={sessionUrl(workspaceId, projectId, task.session_id)}>
                <IconGitBranch size={14} /> Open its session
              </Link>
            ) : null}
            {task.branch ? <span className="truncate font-mono text-xs text-muted">{task.branch}</span> : null}
            {writable && stopped && team.status !== "cancelled" ? (
              <button type="button" className="btn btn-secondary btn-sm" onClick={() => act(`tasks/${task.key}/retry`, {})}>
                Retry
              </button>
            ) : null}
            {writable && task.status === "failed" && task.session_id && team.status !== "cancelled" ? (
              <button type="button" className="btn btn-secondary btn-sm" onClick={() => act(`tasks/${task.key}/approve`, {})} title="Merge its changes as they are">
                Approve anyway
              </button>
            ) : null}
          </div>
        </div>
      </details>
    </li>
  );
}

function TeamDialog({ workspaceId, projectId, teamId, writable, onClose, onChanged }: {
  workspaceId: string;
  projectId: string;
  teamId: string;
  writable: boolean;
  onClose: () => void;
  onChanged: () => void;
}) {
  const [team, setTeam] = useState<Team | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState<string | null>(null);
  const [confirm, setConfirm] = useState<"cancel" | "delete" | null>(null);
  const load = useCallback(async () => {
    try {
      setTeam(await api<Team>(`/code/teams/${teamId}`));
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [teamId]);
  useEffect(() => {
    load();
  }, [load]);
  useEffect(() => {
    if (!team || !teamLive(team.status)) return;
    const t = window.setInterval(load, 4000);
    return () => window.clearInterval(t);
  }, [team, load]);
  const act = useCallback(
    async (path: string, body?: unknown, method?: "PUT" | "DELETE") => {
      setBusy(true);
      setError(null);
      try {
        const out = await api<Team | null>(`/code/teams/${teamId}${path ? `/${path}` : ""}`, { method: method ?? "POST", body: method === "DELETE" ? undefined : body ?? {} });
        if (method === "DELETE") {
          onChanged();
          onClose();
          return;
        }
        if (out) setTeam(out);
        onChanged();
      } catch (e) {
        setError(errorMessage(e));
      } finally {
        setBusy(false);
      }
    },
    [teamId, onChanged, onClose],
  );
  const savePlan = async () => {
    if (editing === null) return;
    try {
      await act("tasks", { tasks: parsePlan(editing) }, "PUT");
      setEditing(null);
    } catch (e) {
      setError(errorMessage(e));
    }
  };

  const tasks = team?.tasks ?? [];
  const allMerged = tasks.length > 0 && tasks.every((t) => t.status === "merged");
  const live = team ? teamLive(team.status) : false;
  return (
    <Dialog open onClose={onClose} title={team?.title ?? "Team"} description={team ? <span className="font-mono text-xs">{team.branch}</span> : undefined} wide>
      {!team && !error ? <LoadingState label="Loading the team…" /> : null}
      {error ? <Alert kind="danger" className="mb-3">{error}</Alert> : null}
      {team ? (
        <div className="flex flex-col gap-3">
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <span className={teamBadge(team.status)}>{TEAM_STATUS_LABEL[team.status]}</span>
            <span className="text-muted">
              from {team.base_branch} · {team.max_parallel} at once · {team.review ? "reviewed" : "not reviewed"}
            </span>
            {team.integration_session_id ? (
              <Link className="btn btn-ghost btn-sm ml-auto" href={sessionUrl(workspaceId, projectId, team.integration_session_id)}>
                <IconGitBranch size={14} /> Open the team&apos;s branch
              </Link>
            ) : null}
          </div>
          <p className="whitespace-pre-wrap text-sm">{team.goal}</p>
          {team.error ? <Alert kind="danger">{team.error}</Alert> : null}
          {team.note ? <Alert kind={team.status === "needs_attention" ? "warning" : "info"}>{team.note}</Alert> : null}
          {team.warnings.length ? (
            <Alert kind="warning" title="The plan may lead to conflicts">
              <ul className="list-disc pl-4">
                {team.warnings.map((w) => (
                  <li key={w}>{w}</li>
                ))}
              </ul>
            </Alert>
          ) : null}
          {team.status === "planning" ? <LoadingState label="Planning the tasks…" /> : null}
          {editing !== null ? (
            <Field label="Tasks (JSON)" htmlFor="team-plan">
              <textarea id="team-plan" className="textarea min-h-64 font-mono text-xs" value={editing} onChange={(e) => setEditing(e.target.value)} spellCheck={false} />
            </Field>
          ) : tasks.length ? (
            <ul className="flex flex-col gap-1.5" aria-label="Tasks">
              {tasks.map((t) => (
                <TaskRow key={t.id} task={t} team={team} workspaceId={workspaceId} projectId={projectId} writable={writable && !busy} act={act} />
              ))}
            </ul>
          ) : null}
          {team.qa?.status ? (
            <Alert kind={team.qa.status === "running" ? "info" : team.qa.passed ? "success" : "danger"} title={team.qa.status === "running" ? "QA is checking the merged work…" : team.qa.passed ? "QA passed" : "QA did not pass"}>
              {team.qa.summary ? (
                <div className="text-xs">
                  <Markdown text={team.qa.summary} />
                </div>
              ) : null}
              {team.qa.command ? (
                <details className="mt-1">
                  <summary className="cursor-pointer text-xs">
                    <span className="font-mono">{team.qa.command.command}</span>: {team.qa.command.refused || `exit ${team.qa.command.exit_code}`}
                  </summary>
                  <pre className="scroll-thin mt-1 max-h-60 overflow-auto rounded-md bg-[var(--code-bg)] p-2 font-mono text-xs">{team.qa.command.output || "(no output)"}</pre>
                </details>
              ) : null}
              {team.qa.earlier ? (
                <details className="mt-1">
                  <summary className="cursor-pointer text-xs">
                    The first QA run did not pass ({team.qa.earlier.command && team.qa.earlier.command.exit_code !== 0 ? `${team.qa.earlier.command.command}: exit ${team.qa.earlier.command.exit_code}` : `verdict ${team.qa.earlier.verdict ?? "none"}`}), so the QA agent was asked to fix it
                  </summary>
                  {team.qa.earlier.summary ? (
                    <div className="mt-1 text-xs">
                      <Markdown text={team.qa.earlier.summary} />
                    </div>
                  ) : null}
                  {team.qa.earlier.command ? (
                    <pre className="scroll-thin mt-1 max-h-60 overflow-auto rounded-md bg-[var(--code-bg)] p-2 font-mono text-xs">{team.qa.earlier.command.output || "(no output)"}</pre>
                  ) : null}
                </details>
              ) : null}
            </Alert>
          ) : null}
          {writable ? (
            <div className="flex flex-wrap justify-end gap-2 border-t border-border pt-3">
              {editing !== null ? (
                <>
                  <button type="button" className="btn btn-secondary" onClick={() => setEditing(null)} disabled={busy}>
                    Discard changes
                  </button>
                  <button type="button" className="btn btn-primary" onClick={savePlan} disabled={busy}>
                    Save plan
                  </button>
                </>
              ) : (
                <>
                  {!live ? (
                    <button type="button" className="btn btn-ghost" onClick={() => setConfirm("delete")} disabled={busy}>
                      Delete
                    </button>
                  ) : null}
                  {team.status !== "done" && team.status !== "cancelled" ? (
                    <button type="button" className="btn btn-secondary" onClick={() => setConfirm("cancel")} disabled={busy}>
                      Cancel team
                    </button>
                  ) : null}
                  {team.status === "planned" || (team.status === "failed" && !tasks.some((t) => t.session_id)) ? (
                    <button type="button" className="btn btn-secondary" onClick={() => setEditing(planText(tasks))} disabled={busy}>
                      Edit plan
                    </button>
                  ) : null}
                  {allMerged && !live ? (
                    <button type="button" className="btn btn-secondary" onClick={() => act("qa")} disabled={busy}>
                      Run QA again
                    </button>
                  ) : null}
                  {(team.status === "planned" || team.status === "needs_attention" || team.status === "failed") && tasks.length && !allMerged ? (
                    <button type="button" className="btn btn-primary" onClick={() => act("start")} disabled={busy}>
                      {team.status === "planned" ? "Start" : "Carry on"}
                    </button>
                  ) : null}
                </>
              )}
            </div>
          ) : null}
        </div>
      ) : null}
      <ConfirmDialog
        open={confirm === "cancel"}
        onClose={() => setConfirm(null)}
        onConfirm={() => act("cancel")}
        title="Cancel this team?"
        confirmLabel="Cancel team"
        danger
      >
        The agents stop, and tasks that have not finished are cancelled. Branches, sessions and merged work stay.
      </ConfirmDialog>
      <ConfirmDialog
        open={confirm === "delete"}
        onClose={() => setConfirm(null)}
        onConfirm={() => act("", undefined, "DELETE")}
        title="Delete this team?"
        confirmLabel="Delete"
        danger
      >
        The team and its plan are deleted. Its sessions and branches stay: archive or delete them on their own.
      </ConfirmDialog>
    </Dialog>
  );
}
