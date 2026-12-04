// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, errorMessage } from "@/lib/api";
import { useRouteWorkspace } from "@/lib/app-context";
import type { CodeProject, CodingConfig, GitHubStatus } from "@/lib/coding";
import { relativeTime } from "@/lib/format";
import { useJobStream } from "@/lib/jobs";
import { canWrite, type Workspace } from "@/lib/types";
import { TopBar } from "../AppShell";
import { IconCode, IconGitBranch, IconLock, IconPlus } from "../icons";
import { Alert, Dialog, EmptyState, ErrorState, Field, PageHeader, ProgressBar, SubmitButton } from "../ui";

type SourceKind = "template" | "empty" | "git";

function CreateDialog({ open, ws, config, github, onClose, onCreated }: {
  open: boolean;
  ws: Workspace;
  config: CodingConfig | null;
  github: GitHubStatus | null;
  onClose: () => void;
  onCreated: (p: CodeProject) => void;
}) {
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [kind, setKind] = useState<SourceKind>("template");
  const [template, setTemplate] = useState("python");
  const [url, setUrl] = useState("");
  const [branch, setBranch] = useState("");
  const [useToken, setUseToken] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (open) {
      setName("");
      setDescription("");
      setKind("template");
      setTemplate(config?.templates[0]?.name ?? "python");
      setUrl("");
      setBranch("");
      setUseToken(false);
      setError(null);
      setBusy(false);
    }
  }, [open, config]);

  const githubReady = !!github?.enabled && !!github?.connected;

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    const source =
      kind === "template"
        ? { type: "template", template }
        : kind === "git"
          ? { type: "git", url: url.trim(), branch: branch.trim() || undefined, github: useToken }
          : { type: "empty" };
    try {
      const p = await api<CodeProject>(`/workspaces/${ws.id}/code/projects`, {
        body: { name: name.trim(), description: description.trim(), source },
      });
      onCreated(p);
      onClose();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog open={open} onClose={() => !busy && onClose()} title="New code project" description="Each project is a git repository with its own isolated sandbox." wide>
      <form onSubmit={submit} className="flex flex-col gap-4 pb-1">
        {error ? <Alert kind="danger">{error}</Alert> : null}
        <Field label="Name" htmlFor="cp-name">
          <input id="cp-name" className="input" value={name} maxLength={200} onChange={(e) => setName(e.target.value)} required autoFocus placeholder="e.g. invoice-parser" />
        </Field>
        <Field label="Description (optional)" htmlFor="cp-desc">
          <input id="cp-desc" className="input" value={description} maxLength={4000} onChange={(e) => setDescription(e.target.value)} />
        </Field>
        <fieldset className="flex flex-col gap-2">
          <legend className="label mb-1">Start from</legend>
          <div className="grid gap-2 sm:grid-cols-3">
            {(
              [
                ["template", "A template", "Starter code you can run right away."],
                ["empty", "Empty", "A new repository with a README."],
                ["git", "Git repository", "Clone a public https repository or your own GitHub repository."],
              ] as const
            ).map(([k, title, about]) => (
              <label key={k} className={`card flex cursor-pointer flex-col gap-1 p-3 text-sm ${kind === k ? "ring-2 ring-[var(--ring)]" : ""}`}>
                <span className="flex items-center gap-2 font-semibold">
                  <input type="radio" name="cp-kind" value={k} checked={kind === k} onChange={() => setKind(k)} />
                  {title}
                </span>
                <span className="text-xs text-muted">{about}</span>
              </label>
            ))}
          </div>
        </fieldset>
        {kind === "template" ? (
          <Field label="Template" htmlFor="cp-template">
            <select id="cp-template" className="select" value={template} onChange={(e) => setTemplate(e.target.value)}>
              {(config?.templates ?? []).map((t) => (
                <option key={t.name} value={t.name}>
                  {t.title} — {t.about}
                </option>
              ))}
            </select>
          </Field>
        ) : null}
        {kind === "git" ? (
          <>
            <Field label="Repository URL" htmlFor="cp-url" hint="https only. Cloning uses a short-lived container with internet access; no project code runs there.">
              <input id="cp-url" className="input" type="url" value={url} onChange={(e) => setUrl(e.target.value)} required placeholder="https://github.com/owner/repo.git" />
            </Field>
            <Field label="Branch (optional)" htmlFor="cp-branch">
              <input id="cp-branch" className="input" value={branch} maxLength={200} onChange={(e) => setBranch(e.target.value)} placeholder="default branch" />
            </Field>
            <label className="flex items-start gap-2 text-sm">
              <input type="checkbox" className="mt-1" checked={useToken} disabled={!githubReady} onChange={(e) => setUseToken(e.target.checked)} />
              <span>
                Use my GitHub token (private repositories)
                <span className="block text-xs text-muted">
                  {github?.enabled
                    ? github.connected
                      ? `Connected as ${github.login}.`
                      : "Connect GitHub under Settings first."
                    : "The GitHub integration is switched off on this installation."}
                </span>
              </span>
            </label>
          </>
        ) : null}
        <div className="flex justify-end gap-2">
          <button type="button" className="btn btn-secondary" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <SubmitButton busy={busy} disabled={!name.trim() || (kind === "git" && !url.trim())}>
            Create project
          </SubmitButton>
        </div>
      </form>
    </Dialog>
  );
}

function StatusBadge({ p }: { p: CodeProject }) {
  if (p.status === "ready") return <span className="badge badge-success">Ready</span>;
  if (p.status === "failed") return <span className="badge badge-danger">Failed</span>;
  return <span className="badge badge-info">Setting up…</span>;
}

function CreatingProgress({ jobId, onDone }: { jobId: string; onDone: () => void }) {
  const job = useJobStream(jobId, onDone);
  if (!job) return <ProgressBar value={null} label="Setting up" />;
  return <ProgressBar value={job.progress} label={job.output?.note ? String(job.output.note) : "Setting up"} />;
}

function ProjectsView({ ws }: { ws: Workspace }) {
  const writable = canWrite(ws.role);
  const [projects, setProjects] = useState<CodeProject[] | null>(null);
  const [config, setConfig] = useState<CodingConfig | null>(null);
  const [github, setGithub] = useState<GitHubStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [jobs, setJobs] = useState<Record<string, string>>({});

  const load = useCallback(async () => {
    setError(null);
    try {
      const [ps, cfg, gh] = await Promise.all([
        api<CodeProject[]>(`/workspaces/${ws.id}/code/projects`),
        api<CodingConfig>("/code/config"),
        api<GitHubStatus>("/code/github"),
      ]);
      setProjects(ps);
      setConfig(cfg);
      setGithub(gh);
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [ws.id]);

  useEffect(() => {
    load();
  }, [load]);

  const newButton = writable ? (
    <button type="button" className="btn btn-primary" onClick={() => setCreating(true)}>
      <IconPlus size={16} /> New project
    </button>
  ) : null;

  return (
    <div className="scroll-thin min-h-0 flex-1 overflow-y-auto">
      <div className="mx-auto flex w-full max-w-5xl flex-col gap-5 px-4 py-6 sm:px-6 sm:py-8">
        <PageHeader
          title="Code"
          description={
            writable
              ? "Git projects with a browser IDE, a terminal and a coding assistant. Code runs in an isolated sandbox with no internet access unless a project allows it."
              : "Code projects in this workspace. You have read-only access."
          }
          actions={newButton}
        />
        {error ? (
          <ErrorState title="Couldn't load projects" message={error} onRetry={load} className="card" />
        ) : projects === null ? (
          <div className="grid gap-3 sm:grid-cols-2" role="status" aria-label="Loading projects">
            <div className="skeleton h-28" />
            <div className="skeleton h-28" />
          </div>
        ) : projects.length === 0 ? (
          <EmptyState className="card" icon={<IconCode size={22} />} title="No projects yet" action={newButton ?? undefined}>
            {writable ? "Start from a template, an empty repository or a git clone." : "Nobody has created a project in this workspace yet."}
          </EmptyState>
        ) : (
          <ul className="grid gap-3 sm:grid-cols-2">
            {projects.map((p) => (
              <li key={p.id} className="card flex flex-col gap-2 p-4">
                <div className="flex items-start justify-between gap-2">
                  <Link href={`/w/${ws.id}/code/${p.id}`} className="min-w-0 truncate text-base font-semibold">
                    {p.name}
                  </Link>
                  <StatusBadge p={p} />
                </div>
                {p.description ? <p className="line-clamp-2 text-sm text-muted">{p.description}</p> : null}
                <div className="flex flex-wrap items-center gap-2 text-xs text-muted">
                  <span className="inline-flex items-center gap-1">
                    <IconGitBranch size={13} /> {p.default_branch}
                  </span>
                  {p.github_repo ? <span>· {p.github_repo}</span> : null}
                  <span>· {p.network_effective ? "internet on" : "no internet"}</span>
                  <span>· updated {relativeTime(p.updated_at)}</span>
                </div>
                {p.status === "creating" && jobs[p.id] ? <CreatingProgress jobId={jobs[p.id]} onDone={load} /> : null}
                {p.status === "failed" ? <Alert kind="danger">{p.error || "Setting up the project failed."}</Alert> : null}
              </li>
            ))}
          </ul>
        )}
        {!writable ? (
          <p className="flex items-center gap-1.5 text-xs text-muted">
            <IconLock size={12} /> Viewers can browse files and history but not change them.
          </p>
        ) : null}
      </div>
      <CreateDialog
        open={creating}
        ws={ws}
        config={config}
        github={github}
        onClose={() => setCreating(false)}
        onCreated={(p) => {
          setProjects((ps) => [p, ...(ps ?? [])]);
          if (p.job) setJobs((j) => ({ ...j, [p.id]: p.job!.id }));
        }}
      />
    </div>
  );
}

export function ProjectsPage({ workspaceId }: { workspaceId: string }) {
  const ws = useRouteWorkspace(workspaceId);
  return (
    <>
      <TopBar title={ws ? `${ws.name} · Code` : "Code"} />
      {ws ? (
        <ProjectsView key={ws.id} ws={ws} />
      ) : (
        <EmptyState
          className="flex-1"
          icon={<IconCode size={22} />}
          title="Workspace not found"
          action={
            <Link href="/" className="btn btn-primary">
              Back to chat
            </Link>
          }
        >
          It may have been deleted, or you&apos;re no longer a member.
        </EmptyState>
      )}
    </>
  );
}
