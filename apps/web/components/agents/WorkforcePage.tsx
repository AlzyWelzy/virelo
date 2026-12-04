// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { api, errorMessage } from "@/lib/api";
import { compactNumber, formatDate, formatDateTime, formatNumber, relativeTime } from "@/lib/format";
import type { Workforce, Workspace } from "@/lib/types";
import { IconActivity, IconAlert, IconGauge } from "../icons";
import { EmptyState, ErrorState, PageHeader } from "../ui";
import { AgentAvatar, ms, percent, WorkspacePage } from "./shared";

const RANGES = [7, 30, 90] as const;

/** A calendar day ("2026-12-04") in the reader's locale, without a time-zone shift. */
const day = (d: string | undefined) => (d ? formatDate(`${d}T12:00:00`) : "—");

function Stat({ label, value, sub }: { label: string; value: string; sub?: string }) {
  return (
    <div className="card p-4">
      <div className="text-xs font-medium text-muted">{label}</div>
      <div className="mt-1 text-2xl font-bold tabular-nums tracking-tight">{value}</div>
      {sub ? <div className="mt-0.5 text-xs text-muted">{sub}</div> : null}
    </div>
  );
}

/** Runs per day: one series, so no legend; each bar has a hover/focus tooltip and the data is also in a table. */
function DailyChart({ data, days }: { data: Workforce["daily"]; days: number }) {
  const [hover, setHover] = useState<number | null>(null);
  // Fill missing days so the time axis is even.
  const byDate = new Map(data.map((d) => [d.date, d]));
  const series: Workforce["daily"] = [];
  const today = new Date();
  for (let i = days - 1; i >= 0; i--) {
    const d = new Date(Date.UTC(today.getUTCFullYear(), today.getUTCMonth(), today.getUTCDate() - i));
    const key = d.toISOString().slice(0, 10);
    series.push(byDate.get(key) ?? { date: key, runs: 0, failed: 0 });
  }
  const max = Math.max(1, ...series.map((d) => d.runs));
  const h = hover !== null ? series[hover] : null;
  return (
    <figure className="card p-5">
      <figcaption className="flex flex-wrap items-baseline justify-between gap-2">
        <span className="text-sm font-semibold">Agent runs per day</span>
        <span className="text-xs text-muted" aria-live="polite">
          {h ? `${day(h.date)}: ${formatNumber(h.runs)} runs, ${formatNumber(h.failed)} failed` : `Peak ${formatNumber(max)} runs`}
        </span>
      </figcaption>
      <div className="relative mt-4 h-36" aria-hidden="true">
        <div className="absolute inset-x-0 top-0 border-t border-dashed border-border" />
        <div className="absolute inset-x-0 bottom-0 border-t border-border" />
        <div className="absolute inset-0 flex items-end gap-[2px]" onMouseLeave={() => setHover(null)}>
          {series.map((d, i) => (
            <div key={d.date} className="flex h-full min-w-0 flex-1 items-end" onMouseEnter={() => setHover(i)}>
              <div
                className={`w-full rounded-t-[4px] ${hover === i ? "bg-accent" : "bg-accent/70"}`}
                style={{ height: d.runs ? `${Math.max(3, (d.runs / max) * 100)}%` : 0 }}
              />
            </div>
          ))}
        </div>
      </div>
      <div className="mt-1.5 flex justify-between text-[0.7rem] text-subtle" aria-hidden="true">
        <span>{day(series[0]?.date)}</span>
        <span>{day(series[series.length - 1]?.date)}</span>
      </div>
      <details className="mt-3 text-sm">
        <summary className="cursor-pointer text-xs text-muted">Show as a table</summary>
        <table className="mt-2 w-full text-xs">
          <thead className="text-left text-muted">
            <tr>
              <th className="py-1 font-medium">Day</th>
              <th className="py-1 text-right font-medium">Runs</th>
              <th className="py-1 text-right font-medium">Failed</th>
            </tr>
          </thead>
          <tbody>
            {series
              .filter((d) => d.runs)
              .map((d) => (
                <tr key={d.date} className="border-t border-border">
                  <td className="py-1">{day(d.date)}</td>
                  <td className="py-1 text-right tabular-nums">{formatNumber(d.runs)}</td>
                  <td className="py-1 text-right tabular-nums">{formatNumber(d.failed)}</td>
                </tr>
              ))}
          </tbody>
        </table>
      </details>
    </figure>
  );
}

function WorkforceView({ ws }: { ws: Workspace }) {
  const [days, setDays] = useState<number>(30);
  const [data, setData] = useState<Workforce | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    setError(null);
    setLoading(true);
    try {
      setData(await api<Workforce>(`/workspaces/${ws.id}/workforce?days=${days}`));
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setLoading(false);
    }
  }, [ws.id, days]);
  useEffect(() => {
    load();
  }, [load]);

  const t = data?.totals;
  return (
    <>
      <PageHeader
        title="Workforce"
        description="How the supervisor, the built-in specialists and your custom agents are doing: runs, success rate, latency, tokens and delegations."
        actions={
          <div className="flex gap-1 rounded-xl border border-border p-1" role="group" aria-label="Time range">
            {RANGES.map((r) => (
              <button key={r} type="button" className={`btn btn-sm ${days === r ? "btn-primary" : "btn-ghost"}`} aria-pressed={days === r} onClick={() => setDays(r)}>
                {r} days
              </button>
            ))}
          </div>
        }
      />
      {error ? (
        <ErrorState title="Couldn't load the dashboard" message={error} onRetry={load} className="card" />
      ) : !data || !t ? (
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4" role="status" aria-label="Loading dashboard">
          {[0, 1, 2, 3].map((i) => (
            <div key={i} className="skeleton h-24" />
          ))}
        </div>
      ) : (
        <div className={`flex flex-col gap-5 ${loading ? "opacity-60" : ""}`} aria-busy={loading}>
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <Stat label="Agent runs" value={formatNumber(t.runs)} sub={`last ${data.days} days`} />
            <Stat label="Success rate" value={percent(t.success_rate)} sub={`${formatNumber(t.failed)} failed`} />
            <Stat label="Delegations" value={formatNumber(t.delegations)} sub="tasks handed to another agent" />
            <Stat label="Tokens" value={compactNumber(t.input_tokens + t.output_tokens)} sub={`${compactNumber(t.input_tokens)} in · ${compactNumber(t.output_tokens)} out`} />
          </div>

          {t.runs === 0 ? (
            <EmptyState className="card" icon={<IconActivity size={22} />} title="No agent activity in this period">
              Chat with the assistant or one of your agents; every answer and delegation is counted here.
            </EmptyState>
          ) : (
            <DailyChart data={data.daily} days={data.days} />
          )}

          <section className="card">
            <h2 className="border-b border-border px-5 py-4 text-base font-semibold">By agent</h2>
            <div className="scroll-thin overflow-x-auto">
              <table className="w-full min-w-[52rem] text-sm">
                <thead className="bg-surface-2 text-left text-xs text-muted">
                  <tr>
                    <th className="px-4 py-2 font-medium">Agent</th>
                    <th className="px-3 py-2 text-right font-medium">Runs</th>
                    <th className="px-3 py-2 text-right font-medium">Success</th>
                    <th className="px-3 py-2 text-right font-medium">Avg latency</th>
                    <th className="px-3 py-2 text-right font-medium">p95</th>
                    <th className="px-3 py-2 text-right font-medium">Tokens</th>
                    <th className="px-3 py-2 text-right font-medium">Chats</th>
                    <th className="px-3 py-2 text-right font-medium">Delegations</th>
                    <th className="px-4 py-2 font-medium">Last run</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border">
                  {data.agents.map((a) => (
                    <tr key={`${a.kind}-${a.agent_id ?? a.key}`} className={a.enabled ? "" : "opacity-60"}>
                      <td className="px-4 py-2">
                        <span className="flex items-center gap-2.5">
                          {a.kind === "custom" ? (
                            <AgentAvatar agent={{ name: a.name, avatar: a.avatar, color: a.color ?? "#5b3fe0" }} size={26} />
                          ) : (
                            <span className="flex h-[26px] w-[26px] shrink-0 items-center justify-center rounded-lg bg-surface-3 text-muted" aria-hidden="true">
                              <IconGauge size={14} />
                            </span>
                          )}
                          <span className="min-w-0">
                            {a.agent_id ? (
                              <Link href={`/w/${ws.id}/agents?a=${a.agent_id}`} className="font-medium">
                                {a.name}
                              </Link>
                            ) : (
                              <span className="font-medium capitalize">{a.name}</span>
                            )}
                            <span className="block text-xs text-muted">{a.kind === "custom" ? (a.enabled ? "Custom agent" : "Custom agent · disabled") : "Built-in"}</span>
                          </span>
                        </span>
                      </td>
                      <td className="px-3 py-2 text-right tabular-nums">{formatNumber(a.runs)}</td>
                      <td className="px-3 py-2 text-right tabular-nums">
                        {percent(a.success_rate)}
                        {a.failed ? <span className="block text-xs text-muted">{formatNumber(a.failed)} failed</span> : null}
                      </td>
                      <td className="px-3 py-2 text-right tabular-nums">{ms(a.avg_latency_ms)}</td>
                      <td className="px-3 py-2 text-right tabular-nums">{ms(a.p95_latency_ms)}</td>
                      <td className="px-3 py-2 text-right tabular-nums">{compactNumber(a.input_tokens + a.output_tokens)}</td>
                      <td className="px-3 py-2 text-right tabular-nums">{formatNumber(a.chats)}</td>
                      <td className="px-3 py-2 text-right tabular-nums">{formatNumber(a.delegations)}</td>
                      <td className="px-4 py-2 whitespace-nowrap text-muted" title={formatDateTime(a.last_run_at)}>
                        {a.last_run_at ? relativeTime(a.last_run_at) : "Never"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

          <section className="card">
            <h2 className="border-b border-border px-5 py-4 text-base font-semibold">Recent failures</h2>
            {data.recent_failures.length === 0 ? (
              <p className="px-5 py-6 text-sm text-muted">No failures in this period.</p>
            ) : (
              <ul className="divide-y divide-border">
                {data.recent_failures.map((f, i) => (
                  <li key={`${f.run_id}-${i}`} className="flex gap-3 px-5 py-3">
                    <IconAlert size={16} className="mt-0.5 shrink-0 text-danger" aria-hidden="true" />
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2 text-sm">
                        <span className="font-medium">{f.agent_name}</span>
                        <span className="badge capitalize">{f.mode}</span>
                        <span className="text-xs text-muted" title={formatDateTime(f.created_at)}>
                          {relativeTime(f.created_at)}
                        </span>
                        {f.conversation_id ? (
                          <Link href={`/c/${f.conversation_id}`} className="text-xs">
                            Open conversation
                          </Link>
                        ) : null}
                      </div>
                      <p className="mt-0.5 break-words text-xs text-muted">{f.error || "No error message was recorded."}</p>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </section>
        </div>
      )}
    </>
  );
}

export function WorkforcePage({ workspaceId }: { workspaceId: string }) {
  return (
    <WorkspacePage workspaceId={workspaceId} title="Workforce" icon={<IconGauge size={22} />}>
      {(ws) => <WorkforceView key={ws.id} ws={ws} />}
    </WorkspacePage>
  );
}
