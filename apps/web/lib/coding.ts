// SPDX-License-Identifier: AGPL-3.0-or-later
// Shapes and helpers for the coding platform (backend/src/virelo/api/routers/coding.py).

import type { Job, Role } from "./types";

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
