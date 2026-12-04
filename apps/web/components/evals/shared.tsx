// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import type { EvalCheck, EvalCheckType, JobStatus } from "@/lib/types";

export const STATUS: Record<JobStatus, { label: string; badge: string }> = {
  queued: { label: "Queued", badge: "badge badge-info" },
  running: { label: "Running", badge: "badge badge-accent" },
  succeeded: { label: "Finished", badge: "badge badge-success" },
  failed: { label: "Failed", badge: "badge badge-danger" },
  cancelled: { label: "Cancelled", badge: "badge" },
};

export function RunStatusBadge({ status }: { status: JobStatus }) {
  const s = STATUS[status] ?? { label: status, badge: "badge" };
  return <span className={s.badge}>{s.label}</span>;
}

export function PassBadge({ passed, error }: { passed: boolean; error?: string }) {
  if (error) return <span className="badge badge-warning">Error</span>;
  return passed ? <span className="badge badge-success">Pass</span> : <span className="badge badge-danger">Fail</span>;
}

export function RegressionBadge({ regression }: { regression: boolean | null | undefined }) {
  if (regression === true) return <span className="badge badge-danger">Regression</span>;
  if (regression === false) return <span className="badge badge-success">No regression</span>;
  return null;
}

export function pct(v: number | null | undefined): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  return `${Math.round(v * 1000) / 10}%`;
}

export function seconds(v: number | null | undefined): string {
  if (v === null || v === undefined) return "—";
  return v < 10 ? `${v.toFixed(2)} s` : `${v.toFixed(1)} s`;
}

export const CHECK_LABEL: Record<EvalCheckType, string> = {
  exact: "Exact match",
  contains: "Contains",
  not_contains: "Does not contain",
  regex: "Regular expression",
  json_schema: "JSON schema",
};

export function describeCheck(c: EvalCheck): string {
  switch (c.type) {
    case "exact":
      return c.value === null || c.value === undefined ? "equals the expected answer" : `equals “${c.value}”`;
    case "contains":
      return `${c.mode === "any" ? "any of" : "all of"} ${c.values.length ? c.values.map((v) => `“${v}”`).join(", ") : "the expected answer"}`;
    case "not_contains":
      return `none of ${c.values.map((v) => `“${v}”`).join(", ")}`;
    case "regex":
      return `/${c.pattern}/${c.ignore_case ? "i" : ""}`;
    case "json_schema":
      return "output is JSON matching a schema";
  }
}

/** Pre block for model outputs and other long text. */
export function Pre({ children, className = "" }: { children: string; className?: string }) {
  return (
    <pre className={`scroll-thin max-h-72 overflow-auto whitespace-pre-wrap break-words rounded-md bg-surface-2 p-3 font-mono text-xs ${className}`}>
      {children || "—"}
    </pre>
  );
}
