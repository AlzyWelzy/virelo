// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useMemo, useState } from "react";
import { RunStatusBadge } from "@/components/badges";
import { IconLayers, IconRefresh, IconSearch } from "@/components/icons";
import { Alert, ConfirmDialog, CopyButton, Dialog, EmptyState, ErrorState, PageHeader, ProgressBar } from "@/components/ui";
import { api } from "@/lib/api";
import { formatDateTime, formatDuration, relativeTime } from "@/lib/format";
import { useApi, useDebounced, useInterval } from "@/lib/hooks";
import type { AdminJob, JobList, JobStatus } from "@/lib/types";

const PAGE = 100;
const STATUSES: JobStatus[] = ["queued", "running", "succeeded", "failed", "cancelled"];
const isActive = (s: JobStatus) => s === "queued" || s === "running";

function Json({ value }: { value: unknown }) {
  const text = JSON.stringify(value ?? {}, null, 2);
  return <pre className="scroll-thin max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-md bg-surface-2 p-3 font-mono text-xs">{text}</pre>;
}

function JobDetails({ job, onClose }: { job: AdminJob | null; onClose: () => void }) {
  return (
    <Dialog open={job !== null} onClose={onClose} wide title={job ? `Job · ${job.kind}` : "Job"} description={job ? <code className="text-xs">{job.id}</code> : null}>
      {job ? (
        <div className="flex flex-col gap-4 pb-2 text-sm">
          <dl className="grid grid-cols-[8rem_minmax(0,1fr)] gap-x-4 gap-y-1.5">
            <dt className="text-muted">Status</dt>
            <dd className="m-0">
              <RunStatusBadge status={job.status} />
            </dd>
            <dt className="text-muted">User</dt>
            <dd className="m-0 truncate">{job.user_email ?? "—"}</dd>
            <dt className="text-muted">Workspace</dt>
            <dd className="m-0 truncate">{job.workspace_name ?? job.workspace_id}</dd>
            <dt className="text-muted">Queue · priority</dt>
            <dd className="m-0">
              {job.queue} · {job.priority}
            </dd>
            <dt className="text-muted">Created</dt>
            <dd className="m-0">{formatDateTime(job.created_at)}</dd>
            <dt className="text-muted">Waited · ran</dt>
            <dd className="m-0">
              {formatDuration(job.wait_s)} · {formatDuration(job.run_s)}
            </dd>
            <dt className="text-muted">Workflow</dt>
            <dd className="m-0 flex items-center gap-1">
              <code className="truncate text-xs">{job.workflow_id || "—"}</code>
              {job.workflow_id ? <CopyButton text={job.workflow_id} iconOnly className="icon-btn" label="Copy workflow ID" /> : null}
            </dd>
          </dl>
          {isActive(job.status) ? <ProgressBar value={job.status === "queued" ? null : job.progress} label="Job progress" /> : null}
          {job.error ? (
            <Alert kind="danger" title="Error">
              <span className="whitespace-pre-wrap break-words">{job.error}</span>
            </Alert>
          ) : null}
          <div>
            <h3 className="mb-1 text-xs font-semibold uppercase tracking-wider text-subtle">Input</h3>
            <Json value={job.input} />
          </div>
          <div>
            <h3 className="mb-1 text-xs font-semibold uppercase tracking-wider text-subtle">Output</h3>
            <Json value={job.output} />
          </div>
        </div>
      ) : null}
    </Dialog>
  );
}

export function JobsPage() {
  const [status, setStatus] = useState<"" | JobStatus>("");
  const [kind, setKind] = useState("");
  const [queue, setQueue] = useState("");
  const [search, setSearch] = useState("");
  const [offset, setOffset] = useState(0);
  const q = useDebounced(search.trim(), 300);
  const path = useMemo(() => {
    const p = new URLSearchParams({ limit: String(PAGE), offset: String(offset) });
    if (status) p.set("status", status);
    if (kind) p.set("kind", kind);
    if (queue) p.set("queue", queue);
    if (q) p.set("q", q);
    return `/api/admin/jobs?${p}`;
  }, [status, kind, queue, q, offset]);
  const { data, error, loading, reload } = useApi<JobList>(path);
  useInterval(() => void reload(true), 10_000);
  const [details, setDetails] = useState<AdminJob | null>(null);
  const [cancelling, setCancelling] = useState<AdminJob | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const kindInfo = data?.kind_info;
  const kindGroups = useMemo(() => {
    const g = new Map<string, NonNullable<typeof kindInfo>>();
    for (const k of kindInfo ?? []) g.set(k.queue, [...(g.get(k.queue) ?? []), k]);
    return Array.from(g.entries());
  }, [kindInfo]);
  const families = useMemo(() => {
    const all = (kindInfo ?? []).map((k) => k.kind.split(".")[0]);
    return Array.from(new Set(all.filter((f, i) => all.indexOf(f) !== all.lastIndexOf(f)))).sort();
  }, [kindInfo]);

  const setFilter = <T,>(fn: (v: T) => void) => (v: T) => {
    fn(v);
    setOffset(0);
  };

  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        title="Jobs"
        description="Background work across every workspace: indexing, model installs, benchmarks, evaluations, images, video and speech (gpu1-media and gpu1-speech queues). Refreshes every 10 seconds."
        actions={
          <button type="button" className="btn btn-secondary" onClick={() => void reload(true)} disabled={loading}>
            {loading ? <span className="spinner" aria-hidden="true" /> : <IconRefresh size={14} />}
            Refresh
          </button>
        }
      />

      <div className="flex flex-wrap items-end gap-2">
        <div className="relative min-w-[14rem] flex-1">
          <label htmlFor="job-q" className="sr-only">
            Search by user email or workspace
          </label>
          <IconSearch size={16} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-subtle" />
          <input id="job-q" className="input pl-9" placeholder="User email or workspace" value={search} onChange={(e) => setFilter(setSearch)(e.target.value)} />
        </div>
        <label htmlFor="job-status" className="sr-only">
          Status
        </label>
        <select id="job-status" className="select w-40" value={status} onChange={(e) => setFilter(setStatus)(e.target.value as "" | JobStatus)}>
          <option value="">All statuses</option>
          {STATUSES.map((s) => (
            <option key={s} value={s}>
              {s.charAt(0).toUpperCase() + s.slice(1)}
              {data?.counts?.[s] !== undefined ? ` (${data.counts[s]})` : ""}
            </option>
          ))}
        </select>
        <label htmlFor="job-kind" className="sr-only">
          Kind
        </label>
        <select id="job-kind" className="select w-56" value={kind} onChange={(e) => setFilter(setKind)(e.target.value)}>
          <option value="">All kinds</option>
          {families.length ? (
            <optgroup label="Families">
              {families.map((f) => (
                <option key={f} value={`${f}.`}>
                  All {f} jobs
                </option>
              ))}
            </optgroup>
          ) : null}
          {kindGroups.map(([q, kinds]) => (
            <optgroup key={q} label={`Queue ${q}`}>
              {kinds.map((k) => (
                <option key={k.kind} value={k.kind}>
                  {k.kind}
                  {k.available ? "" : " (needs a GPU)"}
                </option>
              ))}
            </optgroup>
          ))}
        </select>
        <label htmlFor="job-queue" className="sr-only">
          Queue
        </label>
        <select id="job-queue" className="select w-44" value={queue} onChange={(e) => setFilter(setQueue)(e.target.value)}>
          <option value="">All queues</option>
          {(data?.queues ?? []).map((k) => (
            <option key={k} value={k}>
              {k}
            </option>
          ))}
        </select>
      </div>

      {notice ? (
        <Alert kind="success" action={<button type="button" className="btn btn-ghost btn-sm" onClick={() => setNotice(null)}>Dismiss</button>}>
          {notice}
        </Alert>
      ) : null}

      <div className="card overflow-hidden">
        {error && !data ? (
          <ErrorState title="Couldn't load jobs" message={error} onRetry={() => void reload()} />
        ) : !data ? (
          <div className="flex flex-col gap-3 p-4" aria-hidden="true">
            {Array.from({ length: 8 }, (_, i) => (
              <div key={i} className="skeleton h-9 w-full" />
            ))}
          </div>
        ) : data.items.length === 0 ? (
          <EmptyState icon={<IconLayers size={22} />} title="No jobs match">
            {status || kind || queue || q ? "Try other filters." : "Jobs appear here when someone indexes a document, installs a model or runs an evaluation."}
          </EmptyState>
        ) : (
          <div className="scroll-thin overflow-x-auto">
            <table className="table min-w-[68rem]">
              <thead>
                <tr>
                  <th scope="col">Created</th>
                  <th scope="col">Kind</th>
                  <th scope="col">Status</th>
                  <th scope="col">User</th>
                  <th scope="col">Workspace</th>
                  <th scope="col">Queue</th>
                  <th scope="col" className="text-right">
                    Waited
                  </th>
                  <th scope="col" className="text-right">
                    Ran
                  </th>
                  <th scope="col" className="text-right">
                    <span className="sr-only">Actions</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {data.items.map((j) => (
                  <tr key={j.id}>
                    <td className="whitespace-nowrap" title={formatDateTime(j.created_at)}>
                      {relativeTime(j.created_at)}
                    </td>
                    <td>
                      <code className="text-xs">{j.kind}</code>
                    </td>
                    <td className="min-w-[10rem]">
                      <RunStatusBadge status={j.status} />
                      {isActive(j.status) ? (
                        <div className="mt-1.5">
                          <ProgressBar value={j.status === "queued" ? null : j.progress} label={`Progress of ${j.kind}`} />
                          {j.output?.note ? <div className="mt-0.5 truncate text-xs text-muted">{j.output.note}</div> : null}
                        </div>
                      ) : j.error ? (
                        <div className="mt-1 max-w-[16rem] truncate text-xs text-danger" title={j.error}>
                          {j.error}
                        </div>
                      ) : null}
                    </td>
                    <td className="max-w-[12rem] truncate" title={j.user_email ?? undefined}>
                      {j.user_email ?? <span className="text-subtle">deleted user</span>}
                    </td>
                    <td className="max-w-[10rem] truncate" title={j.workspace_name ?? undefined}>
                      {j.workspace_name ?? "—"}
                    </td>
                    <td>
                      <span className="badge">{j.queue}</span>
                    </td>
                    <td className="whitespace-nowrap text-right tabular-nums">{formatDuration(j.wait_s)}</td>
                    <td className="whitespace-nowrap text-right tabular-nums">{formatDuration(j.run_s)}</td>
                    <td className="whitespace-nowrap text-right">
                      <button type="button" className="btn btn-ghost btn-sm" onClick={() => setDetails(j)}>
                        Details
                      </button>
                      {isActive(j.status) ? (
                        <button type="button" className="btn btn-danger-ghost btn-sm" onClick={() => setCancelling(j)}>
                          Cancel
                        </button>
                      ) : null}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {data && data.total > PAGE ? (
          <div className="flex items-center justify-between gap-3 border-t border-border px-4 py-3 text-sm">
            <span className="text-muted">
              {offset + 1}–{Math.min(offset + PAGE, data.total)} of {data.total}
            </span>
            <span className="flex gap-2">
              <button type="button" className="btn btn-secondary btn-sm" disabled={offset === 0} onClick={() => setOffset((o) => Math.max(0, o - PAGE))}>
                Previous
              </button>
              <button type="button" className="btn btn-secondary btn-sm" disabled={offset + PAGE >= data.total} onClick={() => setOffset((o) => o + PAGE)}>
                Next
              </button>
            </span>
          </div>
        ) : null}
      </div>

      <JobDetails job={details} onClose={() => setDetails(null)} />
      <ConfirmDialog
        open={cancelling !== null}
        onClose={() => setCancelling(null)}
        danger
        title="Cancel this job?"
        confirmLabel="Cancel job"
        onConfirm={async () => {
          if (!cancelling) return;
          await api(`/api/admin/jobs/${cancelling.id}/cancel`, { method: "POST" });
          setNotice(`Cancellation requested for ${cancelling.kind}. It stops at its next checkpoint.`);
          void reload(true);
        }}
      >
        The <code>{cancelling?.kind}</code> job of {cancelling?.user_email ?? "a deleted user"} stops and is recorded as cancelled. This is
        written to the audit log.
      </ConfirmDialog>
    </div>
  );
}
