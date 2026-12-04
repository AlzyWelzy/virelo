// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, errorMessage } from "@/lib/api";
import type { CodeProject, GitHubStatus, PullRequest } from "@/lib/coding";
import { relativeTime } from "@/lib/format";
import { useJobStream } from "@/lib/jobs";
import type { Job } from "@/lib/types";
import { IconExternal } from "../icons";
import { Alert, Dialog, Field, LoadingState, SubmitButton } from "../ui";

function PushStatus({ jobId, onDone }: { jobId: string; onDone: (j: Job | null) => void }) {
  const job = useJobStream(jobId, onDone);
  if (!job || job.status === "queued" || job.status === "running") return <Alert kind="info">Pushing…</Alert>;
  if (job.status === "succeeded") return <Alert kind="success">Pushed.</Alert>;
  return (
    <Alert kind="danger" title="The push failed">
      <pre className="whitespace-pre-wrap text-xs">{job.error}</pre>
    </Alert>
  );
}

/** Link a project to a GitHub repository, push the current branch and open or list pull requests. */
export function GitHubDialog({ open, project, writable, branch, onClose, onProjectChange }: {
  open: boolean;
  project: CodeProject;
  writable: boolean;
  branch: string;
  onClose: () => void;
  onProjectChange: (p: CodeProject) => void;
}) {
  const [gh, setGh] = useState<GitHubStatus | null>(null);
  const [repo, setRepo] = useState(project.github_repo);
  const [pulls, setPulls] = useState<PullRequest[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [pushJob, setPushJob] = useState<string | null>(null);
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const [base, setBase] = useState("");
  const [created, setCreated] = useState<PullRequest | null>(null);

  const loadPulls = useCallback(async () => {
    if (!project.github_repo) return;
    try {
      setPulls(await api<PullRequest[]>(`/code/projects/${project.id}/github/pulls`));
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [project.id, project.github_repo]);

  useEffect(() => {
    if (!open) return;
    setError(null);
    setRepo(project.github_repo);
    setPushJob(null);
    setCreated(null);
    setTitle("");
    setBody("");
    setBase("");
    api<GitHubStatus>("/code/github").then(
      (s) => {
        setGh(s);
        if (s.enabled && s.connected) loadPulls();
      },
      (e) => setError(errorMessage(e)),
    );
  }, [open, project.github_repo, loadPulls]);

  const saveRepo = async (e: FormEvent) => {
    e.preventDefault();
    setBusy("repo");
    setError(null);
    try {
      onProjectChange(await api<CodeProject>(`/code/projects/${project.id}`, { method: "PATCH", body: { github_repo: repo.trim() } }));
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  const push = async () => {
    setBusy("push");
    setError(null);
    try {
      const r = await api<{ job: Job }>(`/code/projects/${project.id}/github/push`, { body: { branch } });
      setPushJob(r.job.id);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  const openPr = async (e: FormEvent) => {
    e.preventDefault();
    setBusy("pr");
    setError(null);
    try {
      const pr = await api<PullRequest>(`/code/projects/${project.id}/github/pulls`, {
        body: { title, body, head: branch, base: base.trim() || undefined },
      });
      setCreated(pr);
      loadPulls();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };

  let content;
  if (!gh) content = <LoadingState label="Checking GitHub…" />;
  else if (!gh.enabled)
    content = <Alert kind="info">The GitHub integration is switched off on this installation. An administrator can enable it (VIRELO_GITHUB_ENABLED).</Alert>;
  else if (!gh.connected)
    content = (
      <Alert kind="info" action={<Link href="/settings#github" className="btn btn-primary btn-sm">Connect GitHub</Link>}>
        Connect your GitHub account with a fine-grained personal access token first.
      </Alert>
    );
  else
    content = (
      <div className="flex flex-col gap-5">
        <p className="text-sm text-muted">Connected as {gh.login}.</p>
        <form onSubmit={saveRepo} className="flex items-end gap-2">
          <Field label="Repository" htmlFor="gh-repo" className="flex-1" hint="owner/name on github.com">
            <input id="gh-repo" className="input font-mono" value={repo} maxLength={200} onChange={(e) => setRepo(e.target.value)} placeholder="owner/repo" disabled={!writable} />
          </Field>
          {writable ? (
            <SubmitButton busy={busy === "repo"} className="btn btn-secondary" disabled={repo.trim() === project.github_repo}>
              Link
            </SubmitButton>
          ) : null}
        </form>
        {project.github_repo && writable ? (
          <div className="flex flex-col gap-2">
            <div className="flex items-center gap-2">
              <button type="button" className="btn btn-primary" onClick={push} disabled={!!busy || !branch}>
                Push branch {branch ? <code>{branch}</code> : null}
              </button>
            </div>
            {pushJob ? <PushStatus jobId={pushJob} onDone={() => loadPulls()} /> : null}
          </div>
        ) : null}
        {project.github_repo && writable ? (
          <form onSubmit={openPr} className="card flex flex-col gap-3 p-4">
            <h3 className="text-sm font-semibold">Open a pull request from {branch || "this branch"}</h3>
            {created ? (
              <Alert kind="success">
                Opened{" "}
                <a href={created.url} target="_blank" rel="noreferrer noopener">
                  #{created.number} {created.title}
                </a>
                .
              </Alert>
            ) : null}
            <Field label="Title" htmlFor="pr-title">
              <input id="pr-title" className="input" value={title} maxLength={256} onChange={(e) => setTitle(e.target.value)} required />
            </Field>
            <Field label="Description" htmlFor="pr-body">
              <textarea id="pr-body" className="textarea min-h-20" value={body} maxLength={60000} onChange={(e) => setBody(e.target.value)} />
            </Field>
            <Field label="Base branch (optional)" htmlFor="pr-base" hint="Defaults to the repository's default branch.">
              <input id="pr-base" className="input" value={base} maxLength={200} onChange={(e) => setBase(e.target.value)} />
            </Field>
            <div className="flex justify-end">
              <SubmitButton busy={busy === "pr"} disabled={!title.trim() || !branch}>
                Open pull request
              </SubmitButton>
            </div>
          </form>
        ) : null}
        {project.github_repo ? (
          <div>
            <h3 className="mb-2 text-sm font-semibold">Open pull requests</h3>
            {pulls === null ? (
              <LoadingState label="Loading pull requests…" />
            ) : pulls.length === 0 ? (
              <p className="text-sm text-muted">None.</p>
            ) : (
              <ul className="divide-y divide-border text-sm">
                {pulls.map((p) => (
                  <li key={p.number} className="flex items-center gap-2 py-1.5">
                    <a href={p.url} target="_blank" rel="noreferrer noopener" className="min-w-0 flex-1 truncate">
                      #{p.number} {p.title} <IconExternal size={12} />
                    </a>
                    <span className="shrink-0 text-xs text-muted">
                      {p.head} → {p.base} · {relativeTime(p.created_at)}
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </div>
        ) : null}
      </div>
    );

  return (
    <Dialog open={open} onClose={onClose} title="GitHub" wide footer={<button type="button" className="btn btn-secondary" onClick={onClose}>Close</button>}>
      <div className="flex flex-col gap-4 pb-1">
        {error ? <Alert kind="danger">{error}</Alert> : null}
        {content}
      </div>
    </Dialog>
  );
}
