// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { useState } from "react";
import { IconCheckCircle, IconRefresh } from "@/components/icons";
import { SeverityBadge } from "@/components/ops";
import { Alert, EmptyState, ErrorState, PageHeader } from "@/components/ui";
import { formatDateTime, relativeTime } from "@/lib/format";
import { useApi, useInterval } from "@/lib/hooks";
import type { Incident, OpsSummary } from "@/lib/ops";

type StatusFilter = "open" | "resolved" | "all";

const FILTERS: { value: StatusFilter; label: string }[] = [
  { value: "open", label: "Open" },
  { value: "resolved", label: "Resolved" },
  { value: "all", label: "All" },
];

function SummaryStrip({ s }: { s: OpsSummary }) {
  const items = [
    { label: "Critical open", value: s.open_incidents.critical, tone: s.open_incidents.critical ? "text-danger" : "" },
    { label: "Warnings open", value: s.open_incidents.warning, tone: s.open_incidents.warning ? "text-warning" : "" },
    { label: "Need an administrator", value: s.escalated, tone: s.escalated ? "text-danger" : "" },
    { label: "Unacknowledged critical", value: s.unacknowledged_critical, tone: "" },
  ];
  return (
    <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
      {items.map((i) => (
        <div key={i.label} className="card p-4">
          <div className="text-xs font-semibold uppercase tracking-wide text-muted">{i.label}</div>
          <div className={`mt-1.5 text-2xl font-bold tabular-nums ${i.tone}`}>{i.value}</div>
        </div>
      ))}
    </div>
  );
}

export function IncidentsPage() {
  const [status, setStatus] = useState<StatusFilter>("open");
  const summary = useApi<OpsSummary>("/api/admin/ops/summary");
  const { data, error, loading, reload } = useApi<Incident[]>(`/api/admin/ops/incidents?status=${status}&limit=200`);
  useInterval(() => {
    void reload(true);
    void summary.reload(true);
  }, 30_000);

  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        title="Incidents"
        description={
          <>
            Problems found by the operations monitor, which checks every service once a minute, restarts what is safe to restart, and
            alerts administrators. Last check: {summary.data ? relativeTime(summary.data.last_check_at) : "…"}.
          </>
        }
        actions={
          <>
            <label htmlFor="inc-status" className="sr-only">
              Filter by status
            </label>
            <select id="inc-status" className="select w-36" value={status} onChange={(e) => setStatus(e.target.value as StatusFilter)}>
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

      {summary.data ? <SummaryStrip s={summary.data} /> : null}
      {summary.data?.monitor_stale ? (
        <Alert kind="warning" title="The monitor is not reporting">
          No check has completed in the last 5 minutes. The worker or the workflow engine may be down; see <Link href="/status">Service status</Link>.
        </Alert>
      ) : null}

      <div className="card overflow-hidden">
        {error && !data ? (
          <ErrorState title="Couldn't load incidents" message={error} onRetry={() => void reload()} />
        ) : !data ? (
          <div className="flex flex-col gap-3 p-4" aria-hidden="true">
            {Array.from({ length: 6 }, (_, i) => (
              <div key={i} className="skeleton h-9 w-full" />
            ))}
          </div>
        ) : data.length === 0 ? (
          <EmptyState icon={<IconCheckCircle size={22} />} title={status === "open" ? "No open incidents" : "No incidents"}>
            {status === "open" ? "Everything the monitor checks is healthy, or problems have resolved themselves." : "Nothing recorded for this filter."}
          </EmptyState>
        ) : (
          <div className="scroll-thin overflow-x-auto">
            <table className="table min-w-[56rem]">
              <thead>
                <tr>
                  <th scope="col">Opened</th>
                  <th scope="col">Severity</th>
                  <th scope="col">Incident</th>
                  <th scope="col">State</th>
                  <th scope="col" className="text-right">
                    Restarts
                  </th>
                  <th scope="col">Last seen</th>
                </tr>
              </thead>
              <tbody>
                {data.map((i) => (
                  <tr key={i.id}>
                    <td className="whitespace-nowrap" title={formatDateTime(i.opened_at)}>
                      {relativeTime(i.opened_at)}
                    </td>
                    <td>
                      <SeverityBadge severity={i.severity} />
                    </td>
                    <td className="max-w-[28rem]">
                      <Link href={`/incidents/${i.id}`} className="font-medium">
                        {i.title}
                      </Link>
                      <div className="truncate text-xs text-muted">{i.component}</div>
                    </td>
                    <td>
                      <div className="flex flex-wrap gap-1">
                        {i.status === "open" ? <span className="badge badge-info">Open</span> : <span className="badge">Resolved{i.resolution ? ` (${i.resolution})` : ""}</span>}
                        {i.escalated && i.status === "open" ? <span className="badge badge-danger">Needs admin</span> : null}
                        {i.acknowledged_at ? <span className="badge">Acknowledged</span> : null}
                        {i.in_maintenance ? <span className="badge">Maintenance</span> : null}
                      </div>
                    </td>
                    <td className="text-right tabular-nums">{i.restart_attempts}</td>
                    <td className="whitespace-nowrap" title={formatDateTime(i.last_seen_at)}>
                      {relativeTime(i.status === "resolved" ? i.resolved_at : i.last_seen_at)}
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
