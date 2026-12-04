// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { useApi, useInterval } from "@/lib/hooks";
import type { ComponentStatus, OpsSummary, Severity } from "@/lib/ops";
import { IconAlert } from "./icons";

const STATUS: Record<ComponentStatus, { label: string; cls: string }> = {
  ok: { label: "OK", cls: "badge badge-success" },
  warning: { label: "Warning", cls: "badge badge-warning" },
  critical: { label: "Critical", cls: "badge badge-danger" },
  unknown: { label: "Unknown", cls: "badge" },
};

export function ComponentStatusBadge({ status }: { status: ComponentStatus | string }) {
  const s = STATUS[status as ComponentStatus] ?? { label: status || "—", cls: "badge" };
  return <span className={s.cls}>{s.label}</span>;
}

export function SeverityBadge({ severity }: { severity: Severity }) {
  return <span className={severity === "critical" ? "badge badge-danger" : "badge badge-warning"}>{severity === "critical" ? "Critical" : "Warning"}</span>;
}

const RESULT: Record<string, string> = {
  restarted: "badge badge-success",
  pending: "badge badge-info",
  rate_limited: "badge badge-warning",
  refused: "badge badge-warning",
  not_found: "badge",
  unavailable: "badge badge-danger",
  error: "badge badge-danger",
};

export function ActionResultBadge({ result }: { result: string }) {
  return <span className={RESULT[result] ?? "badge"}>{result.replace(/_/g, " ")}</span>;
}

/**
 * In-app alert for administrators: a banner on every admin page while critical incidents are open, new jobs
 * are paused, or the monitor has stopped reporting. Polls the summary once a minute.
 */
export function OpsBanner() {
  const { data, reload } = useApi<OpsSummary>("/api/admin/ops/summary");
  useInterval(() => void reload(true), 60_000);
  if (!data) return null;
  const critical = data.open_incidents.critical;
  const msgs: string[] = [];
  if (critical) msgs.push(`${critical} critical incident${critical === 1 ? "" : "s"} open${data.escalated ? `, ${data.escalated} need${data.escalated === 1 ? "s" : ""} an administrator` : ""}`);
  if (data.admission.paused) msgs.push(data.admission.source === "disk" ? `new jobs are paused: the data disk is ${data.admission.disk_pct ?? "?"}% full` : "new jobs are paused by an administrator");
  if (data.monitor_stale) msgs.push("the operations monitor has not reported for over 5 minutes");
  if (!msgs.length) return null;
  return (
    <div role="status" className="alert alert-danger mb-6">
      <IconAlert className="alert-icon" size={18} />
      <div className="min-w-0 flex-1 text-sm">
        <span className="font-semibold">Operations: </span>
        {msgs.join("; ")}.
      </div>
      <Link href="/incidents" className="btn btn-secondary btn-sm shrink-0">
        View incidents
      </Link>
    </div>
  );
}
