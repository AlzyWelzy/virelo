// SPDX-License-Identifier: AGPL-3.0-or-later
// Shapes and helpers for the coding platform (backend/src/virelo/api/routers/coding.py).

import type { Job, Role, Run } from "./types";

export type CommandPolicy = "open" | "allowlist" | "off";

export type ProjectSettings = {
  network: boolean;
  command_policy: CommandPolicy;
  allowed_commands: string[];
};

export type ProjectStatus = "creating" | "ready" | "failed";

export type CodeProject = {
  id: string;
  workspace_id: string;
  name: string;
  description: string;
  source: { type?: "empty" | "template" | "git"; template?: string; url?: string; branch?: string; github?: boolean };
  status: ProjectStatus;
  error: string;
  default_branch: string;
  github_repo: string;
  settings: ProjectSettings;
  network_effective: boolean;
  created_by: string | null;
  created_at: string | null;
  updated_at: string | null;
  /** Only on GET /code/projects/{id}. */
  role?: Role;
  last_job?: Job | null;
  /** Only on create. */
  job?: Job;
};

export type Template = { name: string; title: string; about: string };

export type CodingConfig = {
  network_allowed: boolean;
  github_enabled: boolean;
  templates: Template[];
  command_policies: CommandPolicy[];
  default_settings: ProjectSettings;
};

export type TreeEntry = { path: string; type: "file" | "dir" | "symlink"; size: number; collapsed?: boolean };
export type Tree = { path: string; entries: TreeEntry[]; truncated: boolean };

export type FileContent = {
  path: string;
  size: number;
  binary: boolean;
  truncated: boolean;
  content: string | null;
  sha256: string | null;
};

export type GitFile = { path: string; index: string; worktree: string; from?: string };
export type GitStatus = {
  is_repo: boolean;
  branch: string;
  upstream: string;
  ahead: number;
  behind: number;
  files: GitFile[];
};
export type GitCommit = { sha: string; author: string; email: string; date: string; subject: string };
export type GitBranches = { current: string; branches: string[] };

export type CommandResult = {
  exit_code: number;
  stdout: string;
  stderr: string;
  truncated: boolean;
  timed_out: boolean;
  duration_s: number;
  killed: string;
};

export type SearchResult = { query: string; results: { path: string; line: number; text: string }[]; truncated: boolean };

export type GitHubStatus = {
  enabled: boolean;
  connected: boolean;
  login: string | null;
  token_hint: string | null;
  connected_at: string | null;
  last_used_at: string | null;
};

export type GitHubRepo = { full_name: string; private: boolean; default_branch: string; clone_url: string; description: string };

export type PullRequest = {
  number: number;
  title: string;
  state: string;
  draft: boolean;
  url: string;
  head: string;
  base: string;
  user: string;
  created_at: string;
};

/** A coding session (backend/src/virelo/api/routers/coding_sessions.py): an agent on its own branch and worktree. */
export type CodeSession = {
  id: string;
  workspace_id: string;
  project_id: string;
  conversation_id: string;
  title: string;
  branch: string;
  base_branch: string;
  base_commit: string;
  status: "active" | "archived";
  forked_from: string | null;
  created_by: string | null;
  created_at: string | null;
  updated_at: string | null;
  archived_at: string | null;
  latest_run: Run | null;
  /** Only on GET /code/sessions/{id}. */
  worktree?: { present: boolean; head?: string; dirty?: boolean; error?: string } | null;
  project?: CodeProject;
};

export type Checkpoint = { id: string; sha: string; at: string; message: string; unchanged?: boolean };

export type SessionChanges = {
  branch: string;
  base_branch: string;
  base_commit: string;
  files: { status: string; path: string; from?: string }[];
  summary: string;
  commits: number;
  /** null when the base branch no longer exists. */
  conflicts: string[] | null;
  patch?: string;
  patch_truncated?: boolean;
};

export type EnvVar = { name: string; secret: boolean; updated_at: string | null; updated_by: string | null };

/** Add the session to an IDE API path, so it works on the session's worktree instead of the project's checkout. */
export function inSession(path: string, session: string | null): string {
  if (!session) return path;
  return `${path}${path.includes("?") ? "&" : "?"}session=${encodeURIComponent(session)}`;
}

/** Short label for a porcelain status pair. */
export function changeLabel(f: GitFile): { label: string; tone: "success" | "warning" | "danger" | "info" } {
  const x = f.index;
  const y = f.worktree;
  if (x === "?" && y === "?") return { label: "U", tone: "success" };
  if (x === "A" || y === "A") return { label: "A", tone: "success" };
  if (x === "D" || y === "D") return { label: "D", tone: "danger" };
  if (x === "R") return { label: "R", tone: "info" };
  return { label: "M", tone: "warning" };
}

const EXT_LANG: Record<string, string> = {
  py: "python",
  js: "javascript",
  mjs: "javascript",
  cjs: "javascript",
  jsx: "javascript",
  ts: "typescript",
  tsx: "typescript",
  json: "json",
  md: "markdown",
  html: "html",
  htm: "html",
  css: "css",
  scss: "scss",
  yml: "yaml",
  yaml: "yaml",
  toml: "ini",
  ini: "ini",
  sh: "shell",
  bash: "shell",
  go: "go",
  rs: "rust",
  java: "java",
  kt: "kotlin",
  c: "c",
  h: "c",
  cpp: "cpp",
  hpp: "cpp",
  cs: "csharp",
  rb: "ruby",
  php: "php",
  sql: "sql",
  xml: "xml",
  svg: "xml",
  dockerfile: "dockerfile",
};

export function languageFor(path: string): string {
  const base = path.split("/").pop()?.toLowerCase() ?? "";
  if (base === "dockerfile") return "dockerfile";
  if (base === "makefile") return "makefile";
  const ext = base.includes(".") ? base.split(".").pop()! : "";
  return EXT_LANG[ext] ?? "plaintext";
}

export const encodePath = (p: string) => encodeURIComponent(p);

/** A background process (docs/PREVIEWS.md). */
export type Process = {
  id: string;
  name: string;
  command: string;
  cwd: string;
  running: boolean;
  exit_code: number | null;
  stopped: boolean;
  started_at: string | null;
  ended_at: string | null;
  log_bytes: number;
};

export type ProcessLog = { log: string; truncated: boolean; process: Process };

/** A TCP port something listens on in the project's sandbox. */
export type ListeningPort = {
  port: number;
  addresses: string[];
  reachable: boolean;
  process: { id: string; name: string } | null;
  mine: boolean;
};

export function processState(p: Process): string {
  if (p.running) return "running";
  if (p.stopped) return "stopped";
  return p.exit_code === null ? "ended" : `exit ${p.exit_code}`;
}

/** The command that opens a sandbox port on the developer's computer. */
export function previewCommand(projectId: string, port: number, session: string | null): string {
  return `virelo preview ${projectId} ${port}${session ? ` --session ${session}` : ""}`;
}

/* ------------------------------------------------------------------ coding teams (docs/CODING_TEAMS.md) */

export type TeamStatus = "planning" | "planned" | "running" | "needs_attention" | "done" | "failed" | "cancelled";
export type TeamTaskStatus =
  | "pending"
  | "running"
  | "reviewing"
  | "approved"
  | "merging"
  | "merged"
  | "blocked"
  | "failed"
  | "cancelled";

export const TEAM_ROLES = ["backend", "frontend", "database", "testing", "security", "docs", "devops", "general"] as const;

/** Who can have a model of their own: the planner, the reviewer (who also picks between attempts), the
 * integration session (conflicts and QA) and each task role. A value is "local" or an external model id. */
export const TEAM_MODEL_KEYS = ["planner", "reviewer", "integration", ...TEAM_ROLES] as const;
export const TEAM_MODEL_LABEL: Record<string, string> = {
  planner: "Planner",
  reviewer: "Reviewer (and choosing between attempts)",
  integration: "Integration and QA",
};

/** A task as given to the API (the plan). */
export type TeamTaskIn = {
  key: string;
  role: string;
  title: string;
  instructions: string;
  acceptance?: string;
  owns: string[];
  depends_on?: string[];
  /** Agents that try the task at once (1-3); the best attempt is kept. */
  attempts?: number;
};

/** One attempt at a task with several. */
export type TeamCandidate = {
  n: number;
  session_id: string;
  branch: string;
  status: "pending" | "running" | "done" | "dropped" | "chosen" | "not_chosen";
  reason?: string;
  changed?: string[];
  result?: string;
};

export type TeamTask = TeamTaskIn & {
  id: string;
  position: number;
  acceptance: string;
  depends_on: string[];
  status: TeamTaskStatus;
  session_id: string | null;
  branch?: string | null;
  run_id: string | null;
  latest_run: Run | null;
  rounds: number;
  retries: number;
  attempts: number;
  candidates: TeamCandidate[];
  changed: string[];
  violations: string[];
  review: { approve?: boolean; notes?: string; round?: number; conflicts?: string[]; skipped?: string; approved_by?: string };
  result: string;
  merged_commit: string;
  error: string;
  started_at: string | null;
  finished_at: string | null;
};

type TeamQaCommand = { command: string; exit_code: number; refused: string; output: string; timed_out?: boolean };

export type TeamQa = {
  status?: "running" | "done";
  run_id?: string;
  verdict?: "PASS" | "FAIL" | "NONE";
  run_status?: string;
  summary?: string;
  passed?: boolean;
  command?: TeamQaCommand;
  /** Fix rounds so far: QA found problems and the QA agent was asked to fix them. */
  round?: number;
  /** The report of the QA run before the fix round. */
  earlier?: { verdict?: "PASS" | "FAIL" | "NONE"; summary?: string; command?: TeamQaCommand; run_status?: string };
};

export type Team = {
  id: string;
  workspace_id: string;
  project_id: string;
  title: string;
  goal: string;
  base_branch: string;
  branch: string;
  base_commit: string;
  status: TeamStatus;
  max_parallel: number;
  review: boolean;
  qa_command: string;
  integration_session_id: string | null;
  job_id: string | null;
  warnings: string[];
  qa: TeamQa;
  models: Record<string, string>;
  merge: { into?: string; strategy?: "merge" | "squash"; commit?: string; team_commit?: string; by?: string; at?: string; forced?: boolean };
  note: string;
  error: string;
  task_counts?: Partial<Record<TeamTaskStatus, number>>;
  created_by: string | null;
  created_at: string | null;
  updated_at: string | null;
  finished_at: string | null;
  /** Only on GET /code/teams/{id}. */
  tasks?: TeamTask[];
  integration_run?: Run | null;
};

/** The team is at work: its state changes on its own. */
export const teamLive = (s: TeamStatus) => s === "planning" || s === "running";

export const TEAM_STATUS_LABEL: Record<TeamStatus, string> = {
  planning: "Planning",
  planned: "Planned",
  running: "Working",
  needs_attention: "Needs attention",
  done: "Done",
  failed: "Failed",
  cancelled: "Cancelled",
};

export const TASK_STATUS_LABEL: Record<TeamTaskStatus, string> = {
  pending: "Waiting",
  running: "Working",
  reviewing: "In review",
  approved: "Approved",
  merging: "Merging",
  merged: "Merged",
  blocked: "Blocked",
  failed: "Failed",
  cancelled: "Cancelled",
};

export function teamBadge(s: TeamStatus | TeamTaskStatus): string {
  if (s === "done" || s === "merged") return "badge badge-success";
  if (s === "failed" || s === "blocked") return "badge badge-danger";
  if (s === "needs_attention") return "badge badge-warning";
  if (s === "cancelled" || s === "pending" || s === "planned") return "badge";
  return "badge badge-info";
}

/** Read a plan pasted as JSON: a list of tasks, or an object with a "tasks" list. Throws a readable error. */
export function parsePlan(text: string): TeamTaskIn[] {
  let data: unknown;
  try {
    data = JSON.parse(text);
  } catch {
    throw new Error("The tasks are not valid JSON.");
  }
  const tasks = Array.isArray(data) ? data : (data as { tasks?: unknown })?.tasks;
  if (!Array.isArray(tasks) || tasks.length === 0) throw new Error("Give a list of tasks, or an object with a \"tasks\" list.");
  return tasks.map((t, i) => {
    const x = t as Partial<TeamTaskIn>;
    if (!x || typeof x.key !== "string" || typeof x.title !== "string" || typeof x.instructions !== "string" || !Array.isArray(x.owns))
      throw new Error(`Task ${i + 1}: give key, role, title, instructions and owns.`);
    return { ...x, role: x.role ?? "general" } as TeamTaskIn;
  });
}

/** The plan as editable JSON. */
export const planText = (tasks: TeamTask[]): string =>
  JSON.stringify(
    tasks.map(({ key, role, title, instructions, acceptance, owns, depends_on, attempts }) => ({ key, role, title, instructions, acceptance, owns, depends_on, ...(attempts && attempts > 1 ? { attempts } : {}) })),
    null,
    2,
  );
