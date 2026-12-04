// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useState } from "react";
import { IconList, IconRefresh, IconSearch } from "@/components/icons";
import { EmptyState, ErrorState, PageHeader } from "@/components/ui";
import { formatDateTime, relativeTime } from "@/lib/format";
import { useApi, useDebounced } from "@/lib/hooks";
import type { AuditEntry } from "@/lib/types";

const CHIPS = ["auth.", "admin.", "workspace.", "user."];

function Details({ details }: { details: AuditEntry["details"] }) {
  if (!details || Object.keys(details).length === 0) return <span className="text-subtle">—</span>;
  const json = JSON.stringify(details, null, 2);
  const summary = Object.entries(details)
    .slice(0, 2)
    .map(([k, v]) => `${k}: ${typeof v === "object" ? JSON.stringify(v) : String(v)}`)
    .join(", ");
  return (
    <details className="max-w-xs text-sm">
      <summary className="cursor-pointer truncate text-muted">{summary.length > 60 ? summary.slice(0, 60) + "…" : summary}</summary>
      <pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap rounded-md bg-surface-2 p-2 font-mono text-xs">{json}</pre>
    </details>
  );
}

export function AuditPage() {
  const [filter, setFilter] = useState("");
  const action = useDebounced(filter.trim(), 300);
  const { data, error, loading, reload } = useApi<AuditEntry[]>(`/api/admin/audit?limit=500&action=${encodeURIComponent(action)}`);

  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        title="Audit log"
        description="Security-relevant events: sign-ins, account changes and every administrative action."
        actions={
          <button type="button" className="btn btn-secondary" onClick={() => void reload(true)} disabled={loading}>
            {loading ? <span className="spinner" aria-hidden="true" /> : <IconRefresh size={14} />}
            Refresh
          </button>
        }
      />

      <div className="card overflow-hidden">
        <div className="flex flex-col gap-3 border-b border-border p-4 lg:flex-row lg:items-center">
          <div className="relative flex-1 lg:max-w-sm">
            <IconSearch size={16} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-subtle" />
            <input
              type="search"
              className="input pl-9 font-mono text-sm"
              placeholder="Action prefix, e.g. admin.user_"
              aria-label="Filter by action prefix"
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
            />
          </div>
          <div className="flex flex-wrap gap-1.5" role="group" aria-label="Quick filters">
            {CHIPS.map((c) => (
              <button
                key={c}
                type="button"
                className={`btn btn-sm ${filter === c ? "btn-primary" : "btn-secondary"} font-mono`}
                aria-pressed={filter === c}
                onClick={() => setFilter(filter === c ? "" : c)}
              >
                {c}
              </button>
            ))}
            {filter ? (
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => setFilter("")}>
                Clear
              </button>
            ) : null}
          </div>
        </div>

        {error && !data ? (
          <ErrorState title="Couldn't load the audit log" message={error} onRetry={() => void reload()} />
        ) : !data ? (
          <div className="flex flex-col gap-3 p-4" aria-hidden="true">
            {Array.from({ length: 10 }, (_, i) => (
              <div key={i} className="skeleton h-8 w-full" />
            ))}
          </div>
        ) : data.length === 0 ? (
          <EmptyState icon={<IconList size={22} />} title={action ? "No matching events" : "No events recorded yet"}>
            {action ? <>Nothing starts with <code className="font-mono">{action}</code>. Try a shorter prefix.</> : "Sign-ins and administrative changes will be recorded here."}
          </EmptyState>
        ) : (
          <div className="scroll-thin overflow-x-auto">
            <table className="table min-w-[56rem]">
              <thead>
                <tr>
                  <th scope="col">Time</th>
                  <th scope="col">Actor</th>
                  <th scope="col">Action</th>
                  <th scope="col">Target</th>
                  <th scope="col">IP</th>
                  <th scope="col">Details</th>
                </tr>
              </thead>
              <tbody>
                {data.map((a) => (
                  <tr key={a.id}>
                    <td className="whitespace-nowrap" title={formatDateTime(a.at)}>
                      <div>{relativeTime(a.at)}</div>
                      <div className="text-xs text-subtle">{formatDateTime(a.at)}</div>
                    </td>
                    <td className="max-w-[14rem] truncate" title={a.actor ?? undefined}>
                      {a.actor ?? <span className="text-subtle">system</span>}
                    </td>
                    <td>
                      <span
                        className={`badge font-mono ${a.action.endsWith("_failed") ? "badge-danger" : a.action.startsWith("admin.") ? "badge-accent" : ""}`}
                      >
                        {a.action}
                      </span>
                    </td>
                    <td className="text-sm">
                      {a.target_type ? (
                        <>
                          <div className="text-muted">{a.target_type}</div>
                          {a.target_id ? (
                            <code className="block max-w-[12rem] truncate text-xs text-subtle" title={a.target_id}>
                              {a.target_id}
                            </code>
                          ) : null}
                        </>
                      ) : (
                        <span className="text-subtle">—</span>
                      )}
                    </td>
                    <td className="whitespace-nowrap font-mono text-xs text-muted">{a.ip || "—"}</td>
                    <td>
                      <Details details={a.details} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
