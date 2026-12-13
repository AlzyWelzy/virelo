// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import dynamic from "next/dynamic";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent, type ReactNode } from "react";
import { api, ApiError, errorMessage } from "@/lib/api";
import { useApp, useRouteWorkspace } from "@/lib/app-context";
import {
  changeLabel,
  encodePath,
  inSession,
  languageFor,
  type CodeProject,
  type CodeSession,
  type CommandResult,
  type FileContent,
  type GitBranches,
  type GitCommit,
  type GitStatus,
  type SearchResult,
  type Tree,
  type TreeEntry,
} from "@/lib/coding";
import { relativeTime } from "@/lib/format";
import { useJobStream } from "@/lib/jobs";
import { canManage, canWrite, isActiveRun, type Conversation, type Workspace } from "@/lib/types";
import { TopBar } from "../AppShell";
import {
  IconActivity,
  IconChat,
  IconChevronDown,
  IconChevronRight,
  IconCode,
  IconDots,
  IconFile,
  IconFolder,
  IconGitBranch,
  IconPlus,
  IconRefresh,
  IconSearch,
  IconSettings,
  IconStop,
  IconTerminal,
  IconX,
} from "../icons";
import { Alert, ConfirmDialog, Dialog, DropdownMenu, EmptyState, ErrorState, Field, LoadingState, SubmitButton, Tabs } from "../ui";
import { GitHubDialog } from "./GitHubDialog";
import { ProcessesPanel } from "./Processes";
import { TeamsPanel } from "./Teams";
import { ProjectSettingsDialog } from "./ProjectSettingsDialog";
import { ArchivedSession, ideUrl, NewSessionDialog, SessionBar, SessionsPanel } from "./Sessions";

// Monaco and xterm touch the DOM when loaded: client only.
const CodeEditor = dynamic(() => import("./Editor").then((m) => m.CodeEditor), { ssr: false, loading: () => <LoadingState label="Loading editor…" /> });
const CodeDiff = dynamic(() => import("./Editor").then((m) => m.CodeDiff), { ssr: false, loading: () => <LoadingState label="Loading diff…" /> });
const TerminalPane = dynamic(() => import("./TerminalPane").then((m) => m.TerminalPane), { ssr: false });

/* ------------------------------------------------------------------ open tabs */

type FileTab = {
  kind: "file";
  path: string;
  content: string;
  saved: string;
  sha256: string | null;
  binary: boolean;
  truncated: boolean;
  line?: number;
};
type DiffTab = { kind: "diff"; path: string; original: string; modified: string };
type Tab = FileTab | DiffTab;
const tabKey = (t: Tab) => `${t.kind}:${t.path}`;

/* ------------------------------------------------------------------ file tree */

type Node = { name: string; path: string; type: TreeEntry["type"]; collapsed?: boolean; children: Node[] };

function buildTree(entries: TreeEntry[]): Node[] {
  const root: Node = { name: "", path: "", type: "dir", children: [] };
  const index = new Map<string, Node>([["", root]]);
  for (const e of entries) {
    const parentPath = e.path.includes("/") ? e.path.slice(0, e.path.lastIndexOf("/")) : "";
    const parent = index.get(parentPath) ?? root;
    const node: Node = { name: e.path.split("/").pop() ?? e.path, path: e.path, type: e.type, collapsed: e.collapsed, children: [] };
    parent.children.push(node);
    if (e.type === "dir") index.set(e.path, node);
  }
  return root.children;
}

function TreeView({ nodes, depth, open, toggle, onOpen, active, writable, onAction }: {
  nodes: Node[];
  depth: number;
  open: Set<string>;
  toggle: (p: string) => void;
  onOpen: (p: string) => void;
  active: string | null;
  writable: boolean;
  onAction: (a: "rename" | "delete" | "newfile" | "newfolder", n: Node) => void;
}) {
  return (
    <ul role={depth === 0 ? "tree" : "group"} aria-label={depth === 0 ? "Project files" : undefined}>
      {nodes.map((n) => {
        const isDir = n.type === "dir";
        const expanded = isDir && open.has(n.path);
        return (
          <li key={n.path} role="treeitem" aria-expanded={isDir ? expanded : undefined} aria-selected={active === n.path}>
            <div className={`group flex items-center rounded-md pr-1 text-sm ${active === n.path ? "bg-accent-soft text-accent-soft-fg" : "hover:bg-surface-3"}`}>
              <button
                type="button"
                className="flex min-w-0 flex-1 items-center gap-1.5 py-1 text-left"
                style={{ paddingLeft: `${depth * 12 + 6}px` }}
                onClick={() => (isDir ? toggle(n.path) : onOpen(n.path))}
                title={n.path}
              >
                {isDir ? (
                  expanded ? <IconChevronDown size={13} className="shrink-0 text-muted" /> : <IconChevronRight size={13} className="shrink-0 text-muted" />
                ) : (
                  <span className="w-[13px] shrink-0" />
                )}
                {isDir ? <IconFolder size={14} className="shrink-0 text-muted" /> : <IconFile size={14} className="shrink-0 text-muted" />}
                <span className={`truncate ${n.collapsed ? "text-muted" : ""}`}>{n.name}</span>
              </button>
              {writable && !n.collapsed ? (
                <DropdownMenu
                  label={`Actions for ${n.name}`}
                  align="right"
                  triggerClassName="icon-btn size-6 opacity-0 group-hover:opacity-100 focus:opacity-100"
                  trigger={<IconDots size={14} />}
                >
                  {(close) => (
                    <>
                      {isDir ? (
                        <>
                          <button type="button" role="menuitem" className="menu-item" onClick={() => (close(), onAction("newfile", n))}>
                            New file here
                          </button>
                          <button type="button" role="menuitem" className="menu-item" onClick={() => (close(), onAction("newfolder", n))}>
                            New folder here
                          </button>
                        </>
                      ) : null}
                      <button type="button" role="menuitem" className="menu-item" onClick={() => (close(), onAction("rename", n))}>
                        Rename or move
                      </button>
                      <button type="button" role="menuitem" className="menu-item menu-item-danger" onClick={() => (close(), onAction("delete", n))}>
                        Delete
                      </button>
                    </>
                  )}
                </DropdownMenu>
              ) : null}
            </div>
            {expanded && n.children.length ? (
              <TreeView nodes={n.children} depth={depth + 1} open={open} toggle={toggle} onOpen={onOpen} active={active} writable={writable} onAction={onAction} />
            ) : null}
          </li>
        );
      })}
    </ul>
  );
}

/* ------------------------------------------------------------------ small dialogs */

function PathDialog({ open, title, label, initial, submitLabel, onClose, onSubmit }: {
  open: boolean;
  title: string;
  label: string;
  initial: string;
  submitLabel: string;
  onClose: () => void;
  onSubmit: (v: string) => Promise<void>;
}) {
  const [value, setValue] = useState(initial);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (open) {
      setValue(initial);
      setError(null);
      setBusy(false);
    }
  }, [open, initial]);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await onSubmit(value.trim());
      onClose();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog open={open} onClose={() => !busy && onClose()} title={title}>
      <form onSubmit={submit} className="flex flex-col gap-4 pb-1">
        {error ? <Alert kind="danger">{error}</Alert> : null}
        <Field label={label} htmlFor="ide-path">
          <input id="ide-path" className="input font-mono" value={value} onChange={(e) => setValue(e.target.value)} autoFocus required maxLength={1024} />
        </Field>
        <div className="flex justify-end gap-2">
          <button type="button" className="btn btn-secondary" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <SubmitButton busy={busy} disabled={!value.trim()}>
            {submitLabel}
          </SubmitButton>
        </div>
      </form>
    </Dialog>
  );
}

/* ------------------------------------------------------------------ side panels */

function ChangesPanel({ project, session, status, branches, writable, onRefresh, onOpenDiff }: {
  project: CodeProject;
  /** In a session the branch is the session's own: switching or making branches is refused. */
  session: string | null;
  status: GitStatus | null;
  branches: GitBranches | null;
  writable: boolean;
  onRefresh: () => void;
  onOpenDiff: (path: string) => void;
}) {
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [newBranch, setNewBranch] = useState(false);

  const commit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api(inSession(`/code/projects/${project.id}/git/commit`, session), { body: { message } });
      setMessage("");
      onRefresh();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };
  const switchTo = async (b: string) => {
    setError(null);
    try {
      await api(`/code/projects/${project.id}/git/checkout`, { body: { branch: b } });
      onRefresh();
    } catch (err) {
      setError(errorMessage(err));
    }
  };

  if (!status) return <LoadingState label="Reading git status…" />;
  if (!status.is_repo) return <p className="p-3 text-sm text-muted">This project is not a git repository.</p>;
  return (
    <div className="flex flex-col gap-3 p-2">
      <div className="flex items-center gap-2">
        <IconGitBranch size={14} className="text-muted" />
        {writable && branches && !session ? (
          <select className="select select-sm min-w-0 flex-1" aria-label="Current branch" value={branches.current} onChange={(e) => switchTo(e.target.value)}>
            {branches.branches.map((b) => (
              <option key={b} value={b}>
                {b}
              </option>
            ))}
          </select>
        ) : (
          <span className="truncate text-sm font-medium">{status.branch}</span>
        )}
        {writable && !session ? (
          <button type="button" className="icon-btn size-7" onClick={() => setNewBranch(true)} aria-label="New branch" title="New branch">
            <IconPlus size={14} />
          </button>
        ) : null}
      </div>
      {error ? <Alert kind="danger">{error}</Alert> : null}
      {status.files.length === 0 ? (
        <p className="px-1 text-sm text-muted">No uncommitted changes.</p>
      ) : (
        <ul className="flex flex-col" aria-label="Changed files">
          {status.files.map((f) => {
            const { label, tone } = changeLabel(f);
            return (
              <li key={f.path}>
                <button type="button" className="flex w-full items-center gap-2 rounded-md px-1.5 py-1 text-left text-sm hover:bg-surface-3" onClick={() => onOpenDiff(f.path)} title={`Show changes in ${f.path}`}>
                  <span className={`badge badge-${tone} w-6 justify-center px-0`}>{label}</span>
                  <span className="truncate font-mono text-xs">{f.path}</span>
                </button>
              </li>
            );
          })}
        </ul>
      )}
      {writable && status.files.length ? (
        <form onSubmit={commit} className="flex flex-col gap-2">
          <label htmlFor="commit-msg" className="sr-only">
            Commit message
          </label>
          <textarea id="commit-msg" className="textarea min-h-16 text-sm" placeholder="Commit message" value={message} maxLength={5000} onChange={(e) => setMessage(e.target.value)} required />
          <SubmitButton busy={busy} disabled={!message.trim()} className="btn btn-primary btn-sm">
            Commit all changes
          </SubmitButton>
        </form>
      ) : null}
      <PathDialog
        open={newBranch}
        title="New branch"
        label="Branch name"
        initial=""
        submitLabel="Create and switch"
        onClose={() => setNewBranch(false)}
        onSubmit={async (name) => {
          await api(`/code/projects/${project.id}/git/branch`, { body: { name, checkout: true } });
          onRefresh();
        }}
      />
    </div>
  );
}

function SearchPanel({ projectId, session, onOpen }: { projectId: string; session: string | null; onOpen: (path: string, line: number) => void }) {
  const [q, setQ] = useState("");
  const [res, setRes] = useState<SearchResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!q.trim()) return;
    setBusy(true);
    setError(null);
    try {
      setRes(await api<SearchResult>(inSession(`/code/projects/${projectId}/search`, session), { body: { query: q, ignore_case: true } }));
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="flex flex-col gap-2 p-2">
      <form onSubmit={submit} className="flex gap-1.5" role="search">
        <label htmlFor="code-search" className="sr-only">
          Search in files
        </label>
        <input id="code-search" className="input h-8 text-sm" placeholder="Search in files" value={q} onChange={(e) => setQ(e.target.value)} />
        <button type="submit" className="icon-btn" aria-label="Search" disabled={busy}>
          {busy ? <span className="spinner" aria-hidden="true" /> : <IconSearch size={15} />}
        </button>
      </form>
      {error ? <Alert kind="danger">{error}</Alert> : null}
      {res ? (
        res.results.length === 0 ? (
          <p className="text-sm text-muted">No matches.</p>
        ) : (
          <ul className="flex flex-col" aria-label="Search results">
            {res.results.map((r, i) => (
              <li key={`${r.path}:${r.line}:${i}`}>
                <button type="button" className="w-full rounded-md px-1.5 py-1 text-left hover:bg-surface-3" onClick={() => onOpen(r.path, r.line)}>
                  <span className="block truncate font-mono text-xs text-muted">
                    {r.path}:{r.line}
                  </span>
                  <span className="block truncate font-mono text-xs">{r.text.trim()}</span>
                </button>
              </li>
            ))}
            {res.truncated ? <li className="px-1.5 text-xs text-muted">More matches not shown.</li> : null}
          </ul>
        )
      ) : null}
    </div>
  );
}

/* ------------------------------------------------------------------ bottom panels */

function RunPanel({ project, session, writable }: { project: CodeProject; session: string | null; writable: boolean }) {
  const [command, setCommand] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<(CommandResult & { command: string }) | null>(null);
  const run = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const r = await api<CommandResult>(inSession(`/code/projects/${project.id}/run`, session), { body: { command, timeout_s: 300 } });
      setResult({ ...r, command });
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };
  if (!writable) return <p className="p-3 text-sm text-muted">Viewers can't run commands.</p>;
  return (
    <div className="flex h-full min-h-0 flex-col gap-2 p-2">
      <form onSubmit={run} className="flex gap-2">
        <label htmlFor="run-cmd" className="sr-only">
          Command
        </label>
        <input id="run-cmd" className="input h-8 font-mono text-sm" placeholder={project.settings.command_policy === "allowlist" ? `Allowed: ${project.settings.allowed_commands.join(", ")}` : "e.g. pytest -q"} value={command} onChange={(e) => setCommand(e.target.value)} />
        <SubmitButton busy={busy} disabled={!command.trim()} className="btn btn-primary btn-sm">
          Run
        </SubmitButton>
      </form>
      {error ? <Alert kind="danger">{error}</Alert> : null}
      {result ? (
        <div className="min-h-0 flex-1 overflow-auto rounded-md bg-[var(--code-bg)] p-2 font-mono text-xs" aria-live="polite">
          <div className="mb-1 text-muted">
            $ {result.command} — exit {result.exit_code}
            {result.timed_out ? " (timed out)" : ""}
            {result.killed ? ` (sandbox stopped: ${result.killed})` : ""} · {result.duration_s.toFixed(1)} s
          </div>
          <pre className="whitespace-pre-wrap">{result.stdout}</pre>
          {result.stderr ? <pre className="whitespace-pre-wrap text-[var(--danger)]">{result.stderr}</pre> : null}
        </div>
      ) : null}
    </div>
  );
}

function HistoryPanel({ projectId, session, version }: { projectId: string; session: string | null; version: number }) {
  const [log, setLog] = useState<GitCommit[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    api<GitCommit[]>(inSession(`/code/projects/${projectId}/git/log?limit=50`, session))
      .then((l) => live && setLog(l))
      .catch((e) => live && setError(errorMessage(e)));
    return () => {
      live = false;
    };
  }, [projectId, session, version]);
  if (error) return <Alert kind="danger" className="m-2">{error}</Alert>;
  if (!log) return <LoadingState label="Loading history…" />;
  if (!log.length) return <p className="p-3 text-sm text-muted">No commits yet.</p>;
  return (
    <ul className="divide-y divide-border overflow-auto text-sm">
      {log.map((c) => (
        <li key={c.sha} className="flex items-baseline gap-3 px-3 py-1.5">
          <code className="text-xs text-muted">{c.sha.slice(0, 8)}</code>
          <span className="min-w-0 flex-1 truncate">{c.subject}</span>
          <span className="shrink-0 text-xs text-muted">
            {c.author} · {relativeTime(c.date)}
          </span>
        </li>
      ))}
    </ul>
  );
}

/* ------------------------------------------------------------------ the IDE */

function IdeView({ ws, projectId, sessionId }: { ws: Workspace; projectId: string; sessionId: string | null }) {
  const app = useApp();
  const router = useRouter();
  const [project, setProject] = useState<CodeProject | null>(null);
  const [loadError, setLoadError] = useState<{ message: string; status: number } | null>(null);
  const [tree, setTree] = useState<Tree | null>(null);
  const [treeError, setTreeError] = useState<string | null>(null);
  const [openDirs, setOpenDirs] = useState<Set<string>>(new Set());
  const [tabs, setTabs] = useState<Tab[]>([]);
  const [activeKey, setActiveKey] = useState<string | null>(null);
  const [side, setSide] = useState<"files" | "changes" | "search" | "sessions" | "teams">("files");
  const [bottom, setBottom] = useState<"terminal" | "run" | "processes" | "history" | null>(null);
  const [terminalOpened, setTerminalOpened] = useState(false);
  const [status, setStatus] = useState<GitStatus | null>(null);
  const [branches, setBranches] = useState<GitBranches | null>(null);
  const [version, setVersion] = useState(0);
  const [notice, setNotice] = useState<{ kind: "danger" | "warning" | "success"; text: ReactNode } | null>(null);
  const [saving, setSaving] = useState(false);
  const [pathDialog, setPathDialog] = useState<{ mode: "newfile" | "newfolder" | "rename"; initial: string; from?: string } | null>(null);
  const [deleting, setDeleting] = useState<Node | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [githubOpen, setGithubOpen] = useState(false);
  const [session, setSession] = useState<CodeSession | null>(null);
  const [sessionError, setSessionError] = useState<{ message: string; status: number } | null>(null);
  const [newSessionOpen, setNewSessionOpen] = useState(false);
  const S = useCallback((path: string) => inSession(path, sessionId), [sessionId]);

  const role = project?.role ?? ws.role;
  const writable = canWrite(role);
  const ready = project?.status === "ready" && (!sessionId || session?.status === "active");

  const loadProject = useCallback(async () => {
    try {
      setProject(await api<CodeProject>(`/code/projects/${projectId}`));
      setLoadError(null);
    } catch (e) {
      setLoadError({ message: errorMessage(e), status: e instanceof ApiError ? e.status : 0 });
    }
  }, [projectId]);

  const loadTree = useCallback(async () => {
    setTreeError(null);
    try {
      setTree(await api<Tree>(S(`/code/projects/${projectId}/tree?depth=8`)));
    } catch (e) {
      setTreeError(errorMessage(e));
    }
  }, [projectId, S]);

  const loadGit = useCallback(async () => {
    try {
      const [s, b] = await Promise.all([
        api<GitStatus>(S(`/code/projects/${projectId}/git/status`)),
        api<GitBranches>(S(`/code/projects/${projectId}/git/branches`)).catch(() => null),
      ]);
      setStatus(s);
      setBranches(b);
    } catch (e) {
      setNotice({ kind: "danger", text: errorMessage(e) });
    }
  }, [projectId, S]);

  const refreshAll = useCallback(() => {
    loadTree();
    loadGit();
    setVersion((v) => v + 1);
  }, [loadTree, loadGit]);

  useEffect(() => {
    loadProject();
  }, [loadProject]);

  const loadSession = useCallback(
    async (fresh?: CodeSession) => {
      if (!sessionId) return;
      if (fresh) {
        setSession((s) => (s ? { ...s, ...fresh } : fresh));
        return;
      }
      try {
        setSession(await api<CodeSession>(`/code/sessions/${sessionId}`));
        setSessionError(null);
      } catch (e) {
        setSessionError({ message: errorMessage(e), status: e instanceof ApiError ? e.status : 0 });
      }
    },
    [sessionId],
  );
  useEffect(() => {
    loadSession();
  }, [loadSession]);
  // While the agent works, follow its state; when a turn ends, show the files it left.
  const agentWorking = !!session?.latest_run && isActiveRun(session.latest_run.status);
  const wasWorking = useRef(false);
  useEffect(() => {
    if (wasWorking.current && !agentWorking) {
      loadTree();
      loadGit();
      setVersion((v) => v + 1);
    }
    wasWorking.current = agentWorking;
    if (!agentWorking) return;
    const t = window.setInterval(() => loadSession(), 4000);
    return () => window.clearInterval(t);
  }, [agentWorking, loadSession, loadTree, loadGit]);
  useEffect(() => {
    if (ready) refreshAll();
  }, [ready, refreshAll]);

  const initJob = project?.status === "creating" && project.last_job ? project.last_job.id : null;
  const job = useJobStream(initJob, () => loadProject());

  const nodes = useMemo(() => buildTree(tree?.entries ?? []), [tree]);
  const active = tabs.find((t) => tabKey(t) === activeKey) ?? null;
  const dirty = (t: Tab) => t.kind === "file" && t.content !== t.saved;

  const openFile = useCallback(
    async (path: string, line?: number) => {
      const key = `file:${path}`;
      const existing = tabs.find((t) => tabKey(t) === key);
      if (existing) {
        if (line) setTabs((ts) => ts.map((t) => (tabKey(t) === key ? { ...t, line } : t)));
        setActiveKey(key);
        return;
      }
      try {
        const f = await api<FileContent>(S(`/code/projects/${projectId}/file?path=${encodePath(path)}`));
        const content = f.content ?? "";
        setTabs((ts) => [...ts, { kind: "file", path, content, saved: content, sha256: f.sha256, binary: f.binary, truncated: f.truncated, line }]);
        setActiveKey(key);
      } catch (e) {
        setNotice({ kind: "danger", text: errorMessage(e) });
      }
    },
    [tabs, projectId, S],
  );

  const openDiff = useCallback(
    async (path: string) => {
      try {
        const [head, cur] = await Promise.all([
          api<{ exists: boolean; content: string }>(S(`/code/projects/${projectId}/git/show?path=${encodePath(path)}`)),
          api<FileContent>(S(`/code/projects/${projectId}/file?path=${encodePath(path)}`)).catch(() => null),
        ]);
        const tab: DiffTab = { kind: "diff", path, original: head.exists ? head.content : "", modified: cur?.content ?? "" };
        setTabs((ts) => [...ts.filter((t) => tabKey(t) !== tabKey(tab)), tab]);
        setActiveKey(tabKey(tab));
      } catch (e) {
        setNotice({ kind: "danger", text: errorMessage(e) });
      }
    },
    [projectId, S],
  );

  const closeTab = (key: string) => {
    setTabs((ts) => {
      const i = ts.findIndex((t) => tabKey(t) === key);
      const next = ts.filter((t) => tabKey(t) !== key);
      if (activeKey === key) setActiveKey(next.length ? tabKey(next[Math.max(0, i - 1)]) : null);
      return next;
    });
  };

  const save = useCallback(
    // `content`: the editor's text at Ctrl+S, which can be newer than the tab state of the last render.
    async (overwrite = false, content?: string) => {
      const t = active;
      if (!t || t.kind !== "file" || !writable || t.binary || t.truncated) return;
      setSaving(true);
      try {
        const res = await api<{ sha256: string }>(S(`/code/projects/${projectId}/file`), {
          method: "PUT",
          body: { path: t.path, content: content ?? t.content, expect_sha256: overwrite ? "" : (t.sha256 ?? "") },
        });
        setTabs((ts) => ts.map((x) => (tabKey(x) === tabKey(t) && x.kind === "file" ? { ...x, saved: content ?? t.content, sha256: res.sha256 } : x)));
        setNotice(null);
        loadGit();
      } catch (e) {
        if (e instanceof ApiError && e.status === 409) {
          setNotice({
            kind: "warning",
            text: (
              <span>
                {t.path} changed in the sandbox since you opened it (perhaps from the terminal or the assistant).{" "}
                <button type="button" className="btn btn-secondary btn-sm" onClick={() => save(true)}>
                  Overwrite with my version
                </button>
              </span>
            ),
          });
        } else {
          setNotice({ kind: "danger", text: errorMessage(e) });
        }
      } finally {
        setSaving(false);
      }
    },
    [active, writable, projectId, loadGit, S],
  );

  const onTreeAction = (a: "rename" | "delete" | "newfile" | "newfolder", n: Node) => {
    if (a === "delete") setDeleting(n);
    else if (a === "rename") setPathDialog({ mode: "rename", initial: n.path, from: n.path });
    else setPathDialog({ mode: a, initial: `${n.path}/` });
  };

  const submitPath = async (value: string) => {
    if (!pathDialog) return;
    if (pathDialog.mode === "newfile") {
      await api(S(`/code/projects/${projectId}/file`), { method: "PUT", body: { path: value, content: "", create_only: true } });
      await loadTree();
      openFile(value);
    } else if (pathDialog.mode === "newfolder") {
      await api(S(`/code/projects/${projectId}/mkdir`), { body: { path: value } });
      await loadTree();
    } else if (pathDialog.from) {
      await api(S(`/code/projects/${projectId}/move`), { body: { src: pathDialog.from, dst: value } });
      const from = pathDialog.from;
      setTabs((ts) => ts.filter((t) => t.path !== from && !t.path.startsWith(`${from}/`)));
      await loadTree();
    }
    loadGit();
  };

  const askCoder = async () => {
    try {
      const c = await api<Conversation>(`/workspaces/${ws.id}/conversations`, { body: { title: `Code: ${project?.name ?? "project"}` } });
      await api(`/conversations/${c.id}/project`, { method: "PUT", body: { project_id: projectId } });
      app.upsertConversation(c);
      router.push(`/c/${c.id}`);
    } catch (e) {
      setNotice({ kind: "danger", text: errorMessage(e) });
    }
  };

  const stopSandbox = async () => {
    try {
      await api(`/code/projects/${projectId}/sandbox/stop`, { method: "POST" });
      setNotice({ kind: "success", text: "The sandbox was stopped. It starts again the next time it's needed; your files are kept." });
    } catch (e) {
      setNotice({ kind: "danger", text: errorMessage(e) });
    }
  };

  // Warn before leaving with unsaved edits.
  useEffect(() => {
    const anyDirty = tabs.some(dirty);
    if (!anyDirty) return;
    const h = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", h);
    return () => window.removeEventListener("beforeunload", h);
  }, [tabs]);

  if (loadError) {
    return loadError.status === 404 ? (
      <EmptyState className="flex-1" icon={<IconCode size={22} />} title="Project not found" action={<Link href={`/w/${ws.id}/code`} className="btn btn-primary">All projects</Link>}>
        It may have been deleted, or you don&apos;t have access to it.
      </EmptyState>
    ) : (
      <ErrorState title="Couldn't open the project" message={loadError.message} onRetry={loadProject} className="m-6" />
    );
  }
  if (!project) return <LoadingState label="Opening project…" className="flex-1" />;
  if (sessionId && sessionError) {
    return sessionError.status === 404 ? (
      <EmptyState className="flex-1" icon={<IconCode size={22} />} title="Session not found" action={<Link href={ideUrl(ws.id, projectId)} className="btn btn-primary">Back to {project.name}</Link>}>
        It may have been deleted.
      </EmptyState>
    ) : (
      <ErrorState title="Couldn't open the session" message={sessionError.message} onRetry={() => loadSession()} className="m-6" />
    );
  }
  if (sessionId && !session) return <LoadingState label="Opening session…" className="flex-1" />;

  const header = (
    <TopBar
      title={
        <span className="flex items-center gap-2">
          <Link href={`/w/${ws.id}/code`} className="text-muted no-underline hover:underline">Code</Link>
          <span className="text-muted">/</span>
          {session ? <Link href={ideUrl(ws.id, projectId)} className="no-underline hover:underline">{project.name}</Link> : project.name}
        </span>
      }
    >
      {!writable ? <span className="badge">View only</span> : null}
      {ready && writable && !session ? (
        <button type="button" className="btn btn-secondary btn-sm" onClick={() => setNewSessionOpen(true)} title="Give an agent its own branch and copy of the files">
          <IconPlus size={15} /> <span className="hidden sm:inline">New session</span>
        </button>
      ) : null}
      {ready && writable && !session ? (
        <button type="button" className="btn btn-secondary btn-sm" onClick={askCoder} title="Start a conversation with this project attached">
          <IconChat size={15} /> <span className="hidden sm:inline">Ask the coder</span>
        </button>
      ) : null}
      {ready ? (
        <button type="button" className="btn btn-secondary btn-sm" onClick={() => setGithubOpen(true)}>
          <IconGitBranch size={15} /> <span className="hidden sm:inline">GitHub</span>
        </button>
      ) : null}
      <DropdownMenu label="Project actions" align="right" trigger={<IconSettings size={17} />}>
        {(close) => (
          <>
            <button type="button" role="menuitem" className="menu-item" onClick={() => (close(), setSettingsOpen(true))}>
              <IconSettings size={15} /> Project settings
            </button>
            {writable ? (
              <button type="button" role="menuitem" className="menu-item" onClick={() => (close(), stopSandbox())}>
                <IconStop size={15} /> Stop sandbox
              </button>
            ) : null}
          </>
        )}
      </DropdownMenu>
    </TopBar>
  );

  const dialogs = (
    <>
      <ProjectSettingsDialog
        open={settingsOpen}
        project={project}
        canManage={canManage(role)}
        writable={writable}
        onClose={() => setSettingsOpen(false)}
        onSaved={setProject}
        onDeleted={() => router.push(`/w/${ws.id}/code`)}
      />
      <NewSessionDialog
        open={newSessionOpen}
        projectId={projectId}
        branches={session ? null : branches}
        onClose={() => setNewSessionOpen(false)}
        onCreated={(s) => router.push(ideUrl(ws.id, projectId, s.id))}
      />
      <GitHubDialog open={githubOpen} project={project} writable={writable} branch={branches?.current ?? status?.branch ?? ""} onClose={() => setGithubOpen(false)} onProjectChange={setProject} />
    </>
  );

  const sessionBar = session ? (
    <SessionBar
      session={session}
      workspaceId={ws.id}
      writable={writable}
      onChanged={(s) => loadSession(s)}
      onFilesChanged={() => {
        setTabs([]);
        setActiveKey(null);
        refreshAll();
        loadSession();
      }}
      onGone={(to) => router.push(to)}
    />
  ) : null;

  if (session && session.status !== "active") {
    return (
      <>
        {header}
        <ArchivedSession session={session} workspaceId={ws.id} writable={writable} onChanged={() => loadSession()} />
        {dialogs}
      </>
    );
  }

  if (!ready) {
    return (
      <>
        {header}
        <div className="mx-auto flex w-full max-w-xl flex-col gap-4 p-6">
          {project.status === "creating" ? (
            <Alert kind="info" title="Setting up the project…">
              {job?.output?.note ? String(job.output.note) : "Preparing the repository in its sandbox."}
            </Alert>
          ) : (
            <Alert kind="danger" title="Setting up this project failed">
              <pre className="whitespace-pre-wrap text-xs">{project.error || "Unknown error."}</pre>
            </Alert>
          )}
        </div>
        {dialogs}
      </>
    );
  }

  return (
    <>
      {header}
      {sessionBar}
      <div className="flex min-h-0 flex-1 flex-col md:flex-row">
        <aside className="flex max-h-72 w-full shrink-0 flex-col border-b border-border md:max-h-none md:w-64 md:border-b-0 md:border-r" aria-label="Project explorer">
          <div className="flex items-center gap-1 border-b border-border px-2 py-1">
            <Tabs
              idBase="ide-side"
              label="Explorer views"
              value={side}
              onChange={setSide}
              tabs={[
                { value: "files", label: "Files" },
                { value: "changes", label: <>Changes{status?.files.length ? ` (${status.files.length})` : ""}</> },
                { value: "search", label: "Search" },
                { value: "sessions", label: "Sessions" },
                { value: "teams", label: "Teams" },
              ]}
            />
          </div>
          <div id="ide-side-panel" role="tabpanel" className="scroll-thin min-h-0 flex-1 overflow-auto">
            {side === "files" ? (
              <div className="p-1">
                <div className="flex items-center gap-1 px-1 pb-1">
                  {writable ? (
                    <>
                      <button type="button" className="btn btn-ghost btn-sm" onClick={() => setPathDialog({ mode: "newfile", initial: "" })}>
                        <IconPlus size={14} /> File
                      </button>
                      <button type="button" className="btn btn-ghost btn-sm" onClick={() => setPathDialog({ mode: "newfolder", initial: "" })}>
                        <IconPlus size={14} /> Folder
                      </button>
                    </>
                  ) : null}
                  <button type="button" className="icon-btn ml-auto size-7" onClick={refreshAll} aria-label="Refresh files">
                    <IconRefresh size={14} />
                  </button>
                </div>
                {treeError ? (
                  <Alert kind="danger">{treeError}</Alert>
                ) : !tree ? (
                  <LoadingState label="Starting the sandbox…" />
                ) : nodes.length === 0 ? (
                  <p className="p-2 text-sm text-muted">The project is empty.</p>
                ) : (
                  <TreeView
                    nodes={nodes}
                    depth={0}
                    open={openDirs}
                    toggle={(p) =>
                      setOpenDirs((s) => {
                        const n = new Set(s);
                        if (n.has(p)) n.delete(p);
                        else n.add(p);
                        return n;
                      })
                    }
                    onOpen={(p) => openFile(p)}
                    active={active?.path ?? null}
                    writable={writable}
                    onAction={onTreeAction}
                  />
                )}
                {tree?.truncated ? <p className="p-2 text-xs text-muted">Large project: not every file is listed.</p> : null}
              </div>
            ) : side === "changes" ? (
              <ChangesPanel project={project} session={sessionId} status={status} branches={branches} writable={writable} onRefresh={refreshAll} onOpenDiff={openDiff} />
            ) : side === "search" ? (
              <SearchPanel projectId={projectId} session={sessionId} onOpen={(p, l) => openFile(p, l)} />
            ) : side === "sessions" ? (
              <SessionsPanel workspaceId={ws.id} projectId={projectId} current={sessionId} writable={writable} onNew={() => setNewSessionOpen(true)} />
            ) : (
              <TeamsPanel workspaceId={ws.id} projectId={projectId} writable={writable} branches={branches} />
            )}
          </div>
        </aside>

        <section className="flex min-h-0 min-w-0 flex-1 flex-col" aria-label="Editor">
          {notice ? (
            <div className="border-b border-border p-2">
              <Alert kind={notice.kind} action={<button type="button" className="icon-btn size-7" onClick={() => setNotice(null)} aria-label="Dismiss"><IconX size={14} /></button>}>
                {notice.text}
              </Alert>
            </div>
          ) : null}
          <div className="scroll-thin flex shrink-0 items-center overflow-x-auto border-b border-border" role="tablist" aria-label="Open files">
            {tabs.map((t) => {
              const k = tabKey(t);
              const sel = k === activeKey;
              return (
                <div key={k} className={`flex shrink-0 items-center border-r border-border text-sm ${sel ? "bg-surface font-medium" : "text-muted"}`}>
                  <button type="button" role="tab" aria-selected={sel} className="max-w-56 truncate py-1.5 pl-3 pr-1" onClick={() => setActiveKey(k)} title={t.path}>
                    {t.kind === "diff" ? "Δ " : ""}
                    {t.path.split("/").pop()}
                    {dirty(t) ? <span aria-label="unsaved"> ●</span> : null}
                  </button>
                  <button type="button" className="icon-btn mr-1 size-6" onClick={() => closeTab(k)} aria-label={`Close ${t.path}`}>
                    <IconX size={12} />
                  </button>
                </div>
              );
            })}
            {active?.kind === "file" && writable && !active.binary && !active.truncated ? (
              <button type="button" className="btn btn-primary btn-sm ml-auto mr-2 shrink-0" onClick={() => save()} disabled={saving || !dirty(active)} title="Save (Ctrl+S / ⌘S)">
                {saving ? "Saving…" : "Save"}
              </button>
            ) : null}
          </div>
          <div className="min-h-0 flex-1">
            {!active ? (
              <EmptyState className="h-full" icon={<IconFile size={22} />} title="No file open">
                Pick a file on the left{writable ? ", or open a terminal below" : ""}.
              </EmptyState>
            ) : active.kind === "diff" ? (
              <CodeDiff path={active.path} original={active.original} modified={active.modified} language={languageFor(active.path)} />
            ) : active.binary ? (
              <EmptyState className="h-full" icon={<IconFile size={22} />} title="Binary file">
                {active.path} can&apos;t be shown in the editor.
              </EmptyState>
            ) : (
              <div className="flex h-full flex-col">
                {active.truncated ? <Alert kind="warning" className="m-2">This file is larger than 2 MB; only the beginning is shown, read-only.</Alert> : null}
                <div className="min-h-0 flex-1">
                  <CodeEditor
                    path={active.path}
                    value={active.content}
                    language={languageFor(active.path)}
                    readOnly={!writable || active.truncated}
                    line={active.line}
                    onChange={(v) => setTabs((ts) => ts.map((t) => (tabKey(t) === tabKey(active) && t.kind === "file" ? { ...t, content: v } : t)))}
                    onSave={(v) => save(false, v)}
                  />
                </div>
              </div>
            )}
          </div>

          <div className="flex shrink-0 items-center gap-1 border-t border-border px-2 py-1" role="tablist" aria-label="Panels">
            {(
              [
                ["terminal", "Terminal", <IconTerminal key="t" size={14} />],
                ["run", "Run", <IconChevronRight key="r" size={14} />],
                ["processes", "Processes", <IconActivity key="p" size={14} />],
                ["history", "History", <IconGitBranch key="h" size={14} />],
              ] as const
            ).map(([k, label, icon]) => (
              <button
                key={k}
                type="button"
                role="tab"
                aria-selected={bottom === k}
                className={`btn btn-ghost btn-sm ${bottom === k ? "bg-surface-3" : ""}`}
                onClick={() => {
                  if (k === "terminal") setTerminalOpened(true);
                  setBottom((b) => (b === k ? null : k));
                }}
                disabled={k === "terminal" && !writable}
                title={k === "terminal" && !writable ? "Viewers can't open a terminal" : undefined}
              >
                {icon} {label}
              </button>
            ))}
          </div>
          <div className={bottom ? "h-64 shrink-0 border-t border-border" : "hidden"}>
            {terminalOpened && writable ? (
              <div className={bottom === "terminal" ? "h-full" : "hidden"}>
                <TerminalPane projectId={projectId} session={sessionId} visible={bottom === "terminal"} />
              </div>
            ) : null}
            {bottom === "run" ? <RunPanel project={project} session={sessionId} writable={writable} /> : null}
            {bottom === "processes" ? <ProcessesPanel project={project} session={sessionId} writable={writable} visible /> : null}
            {bottom === "history" ? <HistoryPanel projectId={projectId} session={sessionId} version={version} /> : null}
          </div>
        </section>
      </div>

      <PathDialog
        open={!!pathDialog}
        title={pathDialog?.mode === "rename" ? "Rename or move" : pathDialog?.mode === "newfolder" ? "New folder" : "New file"}
        label="Path in the project"
        initial={pathDialog?.initial ?? ""}
        submitLabel={pathDialog?.mode === "rename" ? "Move" : "Create"}
        onClose={() => setPathDialog(null)}
        onSubmit={submitPath}
      />
      <ConfirmDialog
        open={!!deleting}
        onClose={() => setDeleting(null)}
        danger
        title={`Delete ${deleting?.name ?? ""}?`}
        confirmLabel="Delete"
        onConfirm={async () => {
          if (!deleting) return;
          await api(S(`/code/projects/${projectId}/file?path=${encodePath(deleting.path)}&recursive=${deleting.type === "dir"}`), { method: "DELETE" });
          const p = deleting.path;
          setTabs((ts) => ts.filter((t) => t.path !== p && !t.path.startsWith(`${p}/`)));
          refreshAll();
        }}
      >
        {deleting?.type === "dir" ? "The folder and everything in it will be deleted." : "The file will be deleted."} Committed versions stay in the git history.
      </ConfirmDialog>
      {dialogs}
    </>
  );
}

export function Ide({ workspaceId, projectId, sessionId = null }: { workspaceId: string; projectId: string; sessionId?: string | null }) {
  const ws = useRouteWorkspace(workspaceId);
  if (!ws) {
    return (
      <>
        <TopBar title="Code" />
        <EmptyState className="flex-1" icon={<IconCode size={22} />} title="Workspace not found" action={<Link href="/" className="btn btn-primary">Back to chat</Link>}>
          It may have been deleted, or you&apos;re no longer a member.
        </EmptyState>
      </>
    );
  }
  return <IdeView key={`${ws.id}:${projectId}:${sessionId ?? ""}`} ws={ws} projectId={projectId} sessionId={sessionId} />;
}
