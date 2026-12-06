// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

// Coding sessions in the IDE (docs/CODING_SESSIONS.md): each is an agent with its own conversation, branch and
// worktree. The IDE opens one with ?session=<id>; everything in it then works on that worktree.
import Link from "next/link";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, errorMessage } from "@/lib/api";
import type { Checkpoint, CodeSession, SessionChanges } from "@/lib/coding";
import { relativeTime } from "@/lib/format";
import { isActiveRun, type Run } from "@/lib/types";
import { IconChat, IconClock, IconDots, IconGitBranch, IconPlus, IconRefresh, IconStop } from "../icons";
import { Alert, ConfirmDialog, Dialog, DropdownMenu, Field, LoadingState, SubmitButton } from "../ui";

const ideUrl = (workspaceId: string, projectId: string, session?: string | null) =>
  `/w/${workspaceId}/code/${projectId}${session ? `?session=${encodeURIComponent(session)}` : ""}`;

function RunBadge({ run }: { run: Run | null }) {
  if (!run) return <span className="badge">No turns yet</span>;
  if (isActiveRun(run.status)) return <span className="badge badge-info">{run.status === "queued" ? "Queued" : "Working…"}</span>;
  if (run.status === "succeeded") return <span className="badge badge-success">Done</span>;
  if (run.status === "cancelled") return <span className="badge">Stopped</span>;
  return <span className="badge badge-danger" title={run.error ?? undefined}>Failed</span>;
}

/* ------------------------------------------------------------------ the list (IDE side panel) */

export function SessionsPanel({ workspaceId, projectId, current, writable, onNew }: {
  workspaceId: string;
  projectId: string;
  current: string | null;
  writable: boolean;
  onNew: () => void;
}) {
  const [status, setStatus] = useState<"active" | "archived">("active");
  const [rows, setRows] = useState<CodeSession[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(async () => {
    setError(null);
    try {
      setRows(await api<CodeSession[]>(`/code/projects/${projectId}/sessions?status=${status}`));
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [projectId, status]);
  useEffect(() => {
    setRows(null);
    load();
  }, [load]);
  // Keep the states fresh while an agent is working.
  useEffect(() => {
    if (!rows?.some((r) => r.latest_run && isActiveRun(r.latest_run.status))) return;
    const t = window.setInterval(load, 5000);
    return () => window.clearInterval(t);
  }, [rows, load]);

  return (
    <div className="flex flex-col gap-2 p-2">
      <div className="flex items-center gap-1">
        {writable ? (
          <button type="button" className="btn btn-primary btn-sm" onClick={onNew}>
            <IconPlus size={14} /> New session
          </button>
        ) : null}
        <select className="select select-sm ml-auto w-auto" aria-label="Which sessions" value={status} onChange={(e) => setStatus(e.target.value as "active" | "archived")}>
          <option value="active">Active</option>
          <option value="archived">Archived</option>
        </select>
        <button type="button" className="icon-btn size-7" onClick={load} aria-label="Refresh sessions">
          <IconRefresh size={14} />
        </button>
      </div>
      {current ? (
        <Link href={ideUrl(workspaceId, projectId)} className="btn btn-ghost btn-sm justify-start">
          ← Back to the project&apos;s checkout
        </Link>
      ) : null}
      {error ? <Alert kind="danger">{error}</Alert> : null}
      {!rows ? (
        <LoadingState label="Loading sessions…" />
      ) : rows.length === 0 ? (
        <p className="px-1 text-sm text-muted">
          {status === "active"
            ? "No sessions yet. A session gives the agent its own branch and copy of the files, so several can work at once without getting in each other's way."
            : "No archived sessions."}
        </p>
      ) : (
        <ul className="flex flex-col gap-0.5" aria-label="Sessions">
          {rows.map((s) => (
            <li key={s.id}>
              <Link
                href={ideUrl(workspaceId, projectId, s.id)}
                aria-current={s.id === current ? "page" : undefined}
                className={`block rounded-md px-2 py-1.5 no-underline ${s.id === current ? "bg-accent-soft text-accent-soft-fg" : "hover:bg-surface-3"}`}
              >
                <span className="flex items-center gap-2">
                  <span className="min-w-0 flex-1 truncate text-sm font-medium">{s.title}</span>
                  {s.status === "active" ? <RunBadge run={s.latest_run} /> : <span className="badge">Archived</span>}
                </span>
                <span className="flex items-center gap-1 truncate text-xs text-muted">
                  <IconGitBranch size={11} className="shrink-0" />
                  <span className="truncate font-mono">{s.branch}</span>
                  <span className="shrink-0">· {relativeTime(s.updated_at)}</span>
                </span>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/* ------------------------------------------------------------------ new session */

export function NewSessionDialog({ open, projectId, branches, onClose, onCreated }: {
  open: boolean;
  projectId: string;
  /** The project's branches, and the one checked out (the default base). */
  branches: { current: string; branches: string[] } | null;
  onClose: () => void;
  onCreated: (s: CodeSession) => void;
}) {
  const [title, setTitle] = useState("");
  const [base, setBase] = useState("");
  const [prompt, setPrompt] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!open) return;
    setTitle("");
    setPrompt("");
    setBase(branches?.current ?? "");
    setError(null);
    setBusy(false);
  }, [open, branches]);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const body: Record<string, string> = { title: title.trim() };
      if (base) body.base_branch = base;
      if (prompt.trim()) body.prompt = prompt;
      const r = await api<{ session: CodeSession }>(`/code/projects/${projectId}/sessions`, { body });
      onCreated(r.session);
      onClose();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog open={open} onClose={() => !busy && onClose()} title="New session" description="The agent gets its own branch and copy of the files; the project's checkout is not touched." wide>
      <form onSubmit={submit} className="flex flex-col gap-4 pb-1">
        {error ? <Alert kind="danger">{error}</Alert> : null}
        <Field label="What is it for?" htmlFor="ns-title">
          <input id="ns-title" className="input" value={title} maxLength={300} onChange={(e) => setTitle(e.target.value)} placeholder="e.g. Fix the date parsing bug" required autoFocus />
        </Field>
        <Field label="Start from branch" htmlFor="ns-base" hint="A new branch named after the title is made from it.">
          {branches?.branches.length ? (
            <select id="ns-base" className="select" value={base} onChange={(e) => setBase(e.target.value)}>
              {branches.branches.map((b) => (
                <option key={b} value={b}>
                  {b}
                  {b === branches.current ? " (checked out)" : ""}
                </option>
              ))}
            </select>
          ) : (
            <input id="ns-base" className="input font-mono" value={base} onChange={(e) => setBase(e.target.value)} placeholder="the checked-out branch" />
          )}
        </Field>
        <Field label="First instruction (optional)" htmlFor="ns-prompt" hint="The agent starts on it at once. You can also start it later from the session's chat.">
          <textarea id="ns-prompt" className="textarea min-h-24" value={prompt} maxLength={100000} onChange={(e) => setPrompt(e.target.value)} />
        </Field>
        <div className="flex justify-end gap-2">
          <button type="button" className="btn btn-secondary" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <SubmitButton busy={busy} disabled={!title.trim()}>
            Start session
          </SubmitButton>
        </div>
      </form>
    </Dialog>
  );
}

/* ------------------------------------------------------------------ changes since the start */

function patchLineClass(l: string): string {
  if (l.startsWith("+++") || l.startsWith("---") || l.startsWith("diff --git")) return "font-semibold";
  if (l.startsWith("+")) return "text-[var(--success)]";
  if (l.startsWith("-")) return "text-[var(--danger)]";
  if (l.startsWith("@@")) return "text-muted";
  return "";
}

function ChangesDialog({ open, session, onClose }: { open: boolean; session: CodeSession; onClose: () => void }) {
  const [ch, setCh] = useState<SessionChanges | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!open) return;
    setCh(null);
    setError(null);
    api<SessionChanges>(`/code/sessions/${session.id}/changes?patch=true`).then(setCh, (e) => setError(errorMessage(e)));
  }, [open, session.id]);
  return (
    <Dialog open={open} onClose={onClose} title="Changes in this session" description={`Since it started from ${session.base_branch}: commits and uncommitted work together.`} wide>
      {error ? <Alert kind="danger">{error}</Alert> : null}
      {!ch && !error ? <LoadingState label="Comparing…" /> : null}
      {ch ? (
        <div className="flex flex-col gap-3">
          <p className="text-sm">
            {ch.summary || "No changes yet."} {ch.commits ? `${ch.commits} commit(s) on ${ch.branch}.` : ""}
          </p>
          {ch.conflicts === null ? (
            <Alert kind="warning">The base branch {ch.base_branch} no longer exists.</Alert>
          ) : ch.conflicts.length ? (
            <Alert kind="warning" title={`Merging into ${ch.base_branch} as it is now would conflict`}>
              <span className="font-mono text-xs">{ch.conflicts.join(", ")}</span>
            </Alert>
          ) : ch.files.length ? (
            <p className="text-xs text-muted">Merges into {ch.base_branch} without conflicts.</p>
          ) : null}
          {ch.files.length ? (
            <ul className="flex flex-col text-sm" aria-label="Changed files">
              {ch.files.map((f) => (
                <li key={`${f.status}:${f.path}`} className="flex items-center gap-2">
                  <span className={`badge w-6 justify-center px-0 ${f.status === "A" ? "badge-success" : f.status === "D" ? "badge-danger" : f.status === "R" ? "badge-info" : "badge-warning"}`}>{f.status}</span>
                  <span className="truncate font-mono text-xs">
                    {f.from ? `${f.from} → ` : ""}
                    {f.path}
                  </span>
                </li>
              ))}
            </ul>
          ) : null}
          {ch.patch ? (
            <pre className="scroll-thin max-h-[50vh] overflow-auto rounded-md bg-[var(--code-bg)] p-2 font-mono text-xs" aria-label="Diff">
              {ch.patch.split("\n").map((l, i) => (
                <div key={i} className={patchLineClass(l)}>
                  {l || " "}
                </div>
              ))}
            </pre>
          ) : null}
          {ch.patch_truncated ? <p className="text-xs text-muted">The diff is too long to show in full.</p> : null}
        </div>
      ) : null}
    </Dialog>
  );
}

/* ------------------------------------------------------------------ checkpoints */

function CheckpointsDialog({ open, session, writable, onClose, onRestored }: {
  open: boolean;
  session: CodeSession;
  writable: boolean;
  onClose: () => void;
  onRestored: () => void;
}) {
  const [rows, setRows] = useState<Checkpoint[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [restoring, setRestoring] = useState<Checkpoint | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const load = useCallback(() => {
    api<Checkpoint[]>(`/code/sessions/${session.id}/checkpoints`).then(setRows, (e) => setError(errorMessage(e)));
  }, [session.id]);
  useEffect(() => {
    if (!open) return;
    setRows(null);
    setError(null);
    setNotice(null);
    load();
  }, [open, load]);
  const save = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const cp = await api<Checkpoint>(`/code/sessions/${session.id}/checkpoints`, { body: { message: message.trim() || "Checkpoint" } });
      setNotice(cp.unchanged ? "Nothing changed since the last checkpoint." : "Saved.");
      setMessage("");
      load();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      <Dialog open={open} onClose={onClose} title="Checkpoints" description="Saved states of this session's files. Virelo saves one before and after each of the agent's turns." wide>
        <div className="flex flex-col gap-3">
          {error ? <Alert kind="danger">{error}</Alert> : null}
          {notice ? <Alert kind="success">{notice}</Alert> : null}
          {writable && session.status === "active" ? (
            <form onSubmit={save} className="flex gap-2">
              <label htmlFor="cp-msg" className="sr-only">
                Checkpoint name
              </label>
              <input id="cp-msg" className="input h-8 text-sm" placeholder="Name (optional)" value={message} maxLength={500} onChange={(e) => setMessage(e.target.value)} />
              <SubmitButton busy={busy} className="btn btn-secondary btn-sm shrink-0">
                Save checkpoint
              </SubmitButton>
            </form>
          ) : null}
          {!rows ? (
            !error ? <LoadingState label="Loading checkpoints…" /> : null
          ) : rows.length === 0 ? (
            <p className="text-sm text-muted">No checkpoints yet.</p>
          ) : (
            <ul className="scroll-thin flex max-h-[50vh] flex-col divide-y divide-border overflow-auto" aria-label="Checkpoints">
              {rows.map((c) => (
                <li key={c.id} className="flex items-center gap-3 py-1.5 text-sm">
                  <IconClock size={14} className="shrink-0 text-muted" />
                  <span className="min-w-0 flex-1 truncate" title={c.message}>
                    {c.message}
                  </span>
                  <span className="shrink-0 text-xs text-muted" title={c.at}>
                    {relativeTime(c.at)}
                  </span>
                  {writable && session.status === "active" ? (
                    <button type="button" className="btn btn-ghost btn-sm shrink-0" onClick={() => setRestoring(c)}>
                      Restore
                    </button>
                  ) : null}
                </li>
              ))}
            </ul>
          )}
        </div>
      </Dialog>
      <ConfirmDialog
        open={!!restoring}
        onClose={() => setRestoring(null)}
        title="Restore this checkpoint?"
        confirmLabel="Restore"
        onConfirm={async () => {
          if (!restoring) return;
          await api(`/code/sessions/${session.id}/checkpoints/${encodeURIComponent(restoring.id)}/restore`, { method: "POST" });
          load();
          setNotice(`Restored "${restoring.message}". The state before it was saved as a checkpoint, so this can be undone.`);
          onRestored();
        }}
      >
        The session&apos;s files and branch go back to how they were at &quot;{restoring?.message}&quot;. Files open in the editor are closed; the current state is saved as a checkpoint first.
      </ConfirmDialog>
    </>
  );
}

/* ------------------------------------------------------------------ the bar above an open session */

export function SessionBar({ session, workspaceId, writable, onChanged, onFilesChanged, onGone }: {
  session: CodeSession;
  workspaceId: string;
  writable: boolean;
  /** The session was renamed, archived, forked… (reload it). */
  onChanged: (s?: CodeSession) => void;
  /** Files changed under the editor (a restore, or the agent finished a turn). */
  onFilesChanged: () => void;
  onGone: (to: string) => void;
}) {
  const [dialog, setDialog] = useState<"changes" | "checkpoints" | "rename" | "fork" | "delete" | "archive" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [text, setText] = useState("");
  const [keepBranch, setKeepBranch] = useState(false);
  const run = session.latest_run;
  const working = !!run && isActiveRun(run.status);
  const chatUrl = `/c/${session.conversation_id}`;

  const act = async (fn: () => Promise<unknown>) => {
    setError(null);
    try {
      await fn();
    } catch (e) {
      setError(errorMessage(e));
    }
  };

  return (
    <div className="flex flex-col gap-2 border-b border-border bg-surface-2 px-3 py-2">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
        <span className="badge badge-accent">Session</span>
        <span className="min-w-0 truncate text-sm font-semibold" title={session.title}>
          {session.title}
        </span>
        <span className="flex min-w-0 items-center gap-1 text-xs text-muted" title={`Started from ${session.base_branch} at ${session.base_commit.slice(0, 12)}`}>
          <IconGitBranch size={12} className="shrink-0" />
          <span className="truncate font-mono">{session.branch}</span>
          <span className="shrink-0">from {session.base_branch}</span>
        </span>
        <RunBadge run={run} />
        {session.worktree?.dirty ? <span className="text-xs text-muted">uncommitted changes</span> : null}
        <span className="ml-auto flex flex-wrap items-center gap-1.5">
          <Link href={chatUrl} className="btn btn-primary btn-sm no-underline">
            <IconChat size={14} /> {working ? "Follow the agent" : "Chat"}
          </Link>
          {working && writable ? (
            <button type="button" className="btn btn-secondary btn-sm" onClick={() => act(async () => (await api(`/code/sessions/${session.id}/cancel`, { method: "POST" }), onChanged()))}>
              <IconStop size={14} /> Stop
            </button>
          ) : null}
          <button type="button" className="btn btn-secondary btn-sm" onClick={() => setDialog("changes")}>
            Changes
          </button>
          <button type="button" className="btn btn-secondary btn-sm" onClick={() => setDialog("checkpoints")}>
            Checkpoints
          </button>
          {writable ? (
            <DropdownMenu label="Session actions" align="right" triggerClassName="icon-btn size-8" trigger={<IconDots size={16} />}>
              {(close) => (
                <>
                  <button type="button" role="menuitem" className="menu-item" onClick={() => (close(), setText(session.title), setDialog("rename"))}>
                    Rename
                  </button>
                  <button type="button" role="menuitem" className="menu-item" onClick={() => (close(), setText(`${session.title} (fork)`), setDialog("fork"))}>
                    Fork into a new session
                  </button>
                  <button type="button" role="menuitem" className="menu-item" onClick={() => (close(), setDialog("archive"))}>
                    Archive
                  </button>
                  <div className="menu-sep" />
                  <button type="button" role="menuitem" className="menu-item menu-item-danger" onClick={() => (close(), setKeepBranch(false), setDialog("delete"))}>
                    Delete session
                  </button>
                </>
              )}
            </DropdownMenu>
          ) : null}
        </span>
      </div>
      {error ? <Alert kind="danger">{error}</Alert> : null}

      <ChangesDialog open={dialog === "changes"} session={session} onClose={() => setDialog(null)} />
      <CheckpointsDialog open={dialog === "checkpoints"} session={session} writable={writable} onClose={() => setDialog(null)} onRestored={onFilesChanged} />
      <TextDialog
        open={dialog === "rename" || dialog === "fork"}
        title={dialog === "fork" ? "Fork this session" : "Rename session"}
        description={dialog === "fork" ? "A new session with this one's files as they are now, on a new branch, and a copy of its conversation so the agent knows what was done." : undefined}
        label="Title"
        value={text}
        submitLabel={dialog === "fork" ? "Fork" : "Rename"}
        onClose={() => setDialog(null)}
        onSubmit={async (v) => {
          if (dialog === "fork") {
            const s = await api<CodeSession>(`/code/sessions/${session.id}/fork`, { body: { title: v } });
            onGone(ideUrl(workspaceId, session.project_id, s.id));
          } else {
            onChanged(await api<CodeSession>(`/code/sessions/${session.id}`, { method: "PATCH", body: { title: v } }));
          }
        }}
      />
      <ConfirmDialog
        open={dialog === "archive"}
        onClose={() => setDialog(null)}
        title="Archive this session?"
        confirmLabel="Archive"
        onConfirm={async () => {
          await api(`/code/sessions/${session.id}/archive`, { method: "POST" });
          onChanged();
        }}
      >
        {working ? "Stop the agent first: a session can't be archived while it works. " : ""}A checkpoint is saved and the session&apos;s copy of the files is removed to free space. The branch, the checkpoints and the conversation stay; unarchive it to carry on. Sessions nobody touched for a while are archived the same way automatically.
      </ConfirmDialog>
      <ConfirmDialog
        open={dialog === "delete"}
        onClose={() => setDialog(null)}
        danger
        title={`Delete "${session.title}"?`}
        confirmLabel="Delete session"
        onConfirm={async () => {
          await api(`/code/sessions/${session.id}${keepBranch ? "?keep_branch=true" : ""}`, { method: "DELETE" });
          onGone(ideUrl(workspaceId, session.project_id));
        }}
      >
        <span className="flex flex-col gap-3">
          <span>The session&apos;s files, checkpoints and conversation are deleted. This cannot be undone.</span>
          <label className="flex items-start gap-2 text-sm text-fg">
            <input type="checkbox" className="mt-1" checked={keepBranch} onChange={(e) => setKeepBranch(e.target.checked)} />
            <span>
              Keep the branch <code className="text-xs">{session.branch}</code>
              <span className="block text-xs text-muted">Keep it if you merged or pushed the work, or want to look at it later.</span>
            </span>
          </label>
        </span>
      </ConfirmDialog>
    </div>
  );
}

function TextDialog({ open, title, description, label, value, submitLabel, onClose, onSubmit }: {
  open: boolean;
  title: string;
  description?: string;
  label: string;
  value: string;
  submitLabel: string;
  onClose: () => void;
  onSubmit: (v: string) => Promise<void>;
}) {
  const [v, setV] = useState(value);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (open) {
      setV(value);
      setBusy(false);
      setError(null);
    }
  }, [open, value]);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await onSubmit(v.trim());
      onClose();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog open={open} onClose={() => !busy && onClose()} title={title} description={description}>
      <form onSubmit={submit} className="flex flex-col gap-4 pb-1">
        {error ? <Alert kind="danger">{error}</Alert> : null}
        <Field label={label} htmlFor="session-text">
          <input id="session-text" className="input" value={v} maxLength={300} onChange={(e) => setV(e.target.value)} required autoFocus />
        </Field>
        <div className="flex justify-end gap-2">
          <button type="button" className="btn btn-secondary" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <SubmitButton busy={busy} disabled={!v.trim()}>
            {submitLabel}
          </SubmitButton>
        </div>
      </form>
    </Dialog>
  );
}

/* ------------------------------------------------------------------ an archived session */

export function ArchivedSession({ session, workspaceId, writable, onChanged }: {
  session: CodeSession;
  workspaceId: string;
  writable: boolean;
  onChanged: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const unarchive = async () => {
    setBusy(true);
    setError(null);
    try {
      await api(`/code/sessions/${session.id}/unarchive`, { method: "POST" });
      onChanged();
    } catch (e) {
      setError(errorMessage(e));
      setBusy(false);
    }
  };
  return (
    <div className="mx-auto flex w-full max-w-xl flex-col gap-4 p-6">
      <Alert kind="info" title={`"${session.title}" is archived`}>
        Its branch <code className="text-xs">{session.branch}</code>, checkpoints and conversation are kept; its copy of the files was removed
        {session.archived_at ? ` ${relativeTime(session.archived_at)}` : ""}. Unarchive it to carry on where it stopped.
      </Alert>
      {error ? <Alert kind="danger">{error}</Alert> : null}
      <div className="flex flex-wrap gap-2">
        {writable ? (
          <button type="button" className="btn btn-primary" onClick={unarchive} disabled={busy}>
            {busy ? <span className="spinner" aria-hidden="true" /> : null} Unarchive
          </button>
        ) : null}
        <Link href={`/c/${session.conversation_id}`} className="btn btn-secondary no-underline">
          <IconChat size={15} /> Read the conversation
        </Link>
        <Link href={ideUrl(workspaceId, session.project_id)} className="btn btn-ghost no-underline">
          Back to the project
        </Link>
      </div>
    </div>
  );
}

export { ideUrl };
