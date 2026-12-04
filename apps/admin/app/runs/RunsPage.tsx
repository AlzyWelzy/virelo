// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useState } from "react";
import { RunStatusBadge } from "@/components/badges";
import { IconActivity, IconRefresh } from "@/components/icons";
import { CopyButton, EmptyState, ErrorState, PageHeader } from "@/components/ui";
import { formatDateTime, formatDuration, formatNumber, relativeTime } from "@/lib/format";
import { useApi, useInterval } from "@/lib/hooks";
import type { AdminRun, RunStatus } from "@/lib/types";

const FILTERS: { value: "" | RunStatus; label: string }[] = [
  { value: "", label: "All statuses" },
  { value: "queued", label: "Queued" },
  { value: "running", label: "Running" },
  { value: "succeeded", label: "Succeeded" },
  { value: "failed", label: "Failed" },
  { value: "cancelled", label: "Cancelled" },
];

function ErrorCell({ error }: { error: string }) {
  if (!error) return <span className="text-subtle">—</span>;
  const short = error.length <= 80;
  if (short) return <span className="text-sm text-danger">{error}</span>;
  return (
    <details className="max-w-sm text-sm">
      <summary className="cursor-pointer text-danger">{error.slice(0, 80)}…</summary>
      <pre className="mt-2 max-h-60 overflow-auto whitespace-pre-wrap rounded-md bg-surface-2 p-2 font-mono text-xs text-fg">{error}</pre>
    </details>
  );
}

export function RunsPage() {
  const [status, setStatus] = useState<"" | RunStatus>("");
  const { data, error, loading, reload } = useApi<AdminRun[]>(`/api/admin/runs?limit=200${status ? `&status=${status}` : ""}`);
  useInterval(() => void reload(true), 15_000);

  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        title="Runs"
        description="Recent agent runs across all workspaces. Refreshes every 15 seconds."
        actions={
          <>
            <label htmlFor="run-status" className="sr-only">
              Filter by status
            </label>
            <select id="run-status" className="select w-44" value={status} onChange={(e) => setStatus(e.target.value as "" | RunStatus)}>
              {FILTERS.map((f) => (
                <option key={f.value} value={f.value}>
                  {f.label}
                </option>
              ))}
            </select>
            <button type="button" className="btn btn-secondary" onClick={() => void reload(true)} disabled={loading}>
              {loading ? <span className="spinner" aria-hidden="true" /> : <IconRefresh size={14} />}
              Refresh
            </button>
          </>
        }
      />

      <div className="card overflow-hidden">
        {error && !data ? (
          <ErrorState title="Couldn't load runs" message={error} onRetry={() => void reload()} />
        ) : !data ? (
          <div className="flex flex-col gap-3 p-4" aria-hidden="true">
            {Array.from({ length: 8 }, (_, i) => (
              <div key={i} className="skeleton h-9 w-full" />
            ))}
          </div>
        ) : data.length === 0 ? (
          <EmptyState icon={<IconActivity size={22} />} title={status ? `No ${status} runs` : "No runs yet"}>
            {status ? "Try another status filter." : "Runs appear here as soon as someone sends a message."}
          </EmptyState>
        ) : (
          <div className="scroll-thin overflow-x-auto">
            <table className="table min-w-[64rem]">
              <thead>
                <tr>
                  <th scope="col">Started</th>
                  <th scope="col">User</th>
                  <th scope="col">Kind</th>
                  <th scope="col">Status</th>
                  <th scope="col">Model</th>
                  <th scope="col" className="text-right">
                    Tokens in / out
                  </th>
                  <th scope="col" className="text-right">
                    Tools
                  </th>
                  <th scope="col" className="text-right">
                    Duration
                  </th>
                  <th scope="col">Error</th>
                  <th scope="col">Workflow</th>
                </tr>
              </thead>
              <tbody>
                {data.map((r) => {
                  const u = r.usage ?? {};
                  return (
                    <tr key={r.id}>
                      <td className="whitespace-nowrap" title={formatDateTime(r.created_at)}>
                        {relativeTime(r.created_at)}
                      </td>
                      <td className="max-w-[14rem] truncate" title={r.user ?? undefined}>
                        {r.user ?? <span className="text-subtle">deleted user</span>}
                      </td>
                      <td>
                        <span className="badge">{r.kind}</span>
                      </td>
                      <td>
                        <RunStatusBadge status={r.status} />
                      </td>
                      <td className="max-w-[12rem] truncate font-mono text-xs" title={r.model}>
                        {r.model || "—"}
                      </td>
                      <td className="whitespace-nowrap text-right tabular-nums">
                        {u.input_tokens !== undefined || u.output_tokens !== undefined
                          ? `${formatNumber(u.input_tokens ?? 0)} / ${formatNumber(u.output_tokens ?? 0)}`
                          : "—"}
                      </td>
                      <td className="text-right tabular-nums">{u.tool_calls !== undefined ? formatNumber(u.tool_calls) : "—"}</td>
                      <td className="whitespace-nowrap text-right tabular-nums">{formatDuration(r.duration_s)}</td>
                      <td>
                        <ErrorCell error={r.error ?? ""} />
                      </td>
                      <td>
                        {r.workflow_id ? (
                          <span className="flex items-center gap-1">
                            <code className="max-w-[10rem] truncate text-xs text-muted" title={r.workflow_id}>
                              {r.workflow_id}
                            </code>
                            <CopyButton text={r.workflow_id} iconOnly className="icon-btn" label="Copy workflow ID" />
                          </span>
                        ) : (
                          <span className="text-subtle">—</span>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
