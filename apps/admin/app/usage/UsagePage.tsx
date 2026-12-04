// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useMemo, useState } from "react";
import { BarChart, dayRange } from "@/components/BarChart";
import { IconChart, IconDownload, IconRefresh } from "@/components/icons";
import { Alert, EmptyState, ErrorState, PageHeader, Stat, Tabs } from "@/components/ui";
import { compactNumber, formatBytes, formatDuration, formatNumber } from "@/lib/format";
import { useApi } from "@/lib/hooks";
import type { UsageGroup, UsageReport } from "@/lib/types";

const PERIODS = [7, 30, 90, 365] as const;

const KIND_LABEL: Record<string, string> = {
  llm_tokens: "Language model tokens",
  embedding_chars: "Embedded characters",
  rerank_pairs: "Reranked pairs",
  image: "Images generated",
  images: "Images generated",
  video_seconds: "Video seconds generated",
  speech_seconds: "Speech seconds",
  asr_seconds: "Seconds transcribed",
  tts_seconds: "Seconds synthesised",
  documents: "Documents indexed",
};

function kindLabel(kind: string): string {
  return KIND_LABEL[kind] ?? kind.replace(/[._]/g, " ").replace(/^\w/, (c) => c.toUpperCase());
}

function formatQuantity(v: number, unit: string): string {
  if (unit === "bytes") return formatBytes(v);
  if (unit === "seconds" || unit === "s") return formatDuration(v);
  return compactNumber(v);
}

export function UsagePage() {
  const [group, setGroup] = useState<UsageGroup>("user");
  const [days, setDays] = useState<number>(30);
  const [entity, setEntity] = useState<string | null>(null);
  const path = useMemo(() => {
    const p = new URLSearchParams({ days: String(days), group });
    if (entity) p.set("id", entity);
    return `/api/admin/usage?${p}`;
  }, [group, days, entity]);
  const { data, error, loading, reload } = useApi<UsageReport>(path);

  const charts = useMemo(() => {
    if (!data) return null;
    const range = dayRange(data.since, data.days).filter((d) => d <= new Date().toISOString().slice(0, 10));
    const fill = (pick: (day: string) => number) => range.map((d) => ({ label: d, value: pick(d) }));
    const sum = <T,>(rows: T[], day: (r: T) => string, val: (r: T) => number) => {
      const m = new Map<string, number>();
      for (const r of rows) m.set(day(r), (m.get(day(r)) ?? 0) + val(r));
      return (d: string) => m.get(d) ?? 0;
    };
    const kinds = data.kinds.map((k) => ({
      ...k,
      data: fill(sum(data.series.filter((s) => s.kind === k.kind), (s) => s.day.slice(0, 10), (s) => s.quantity)),
    }));
    return {
      kinds,
      gpu: fill(sum(data.series, (s) => s.day.slice(0, 10), (s) => s.gpu_seconds)),
      storage: fill(sum(data.storage_added, (s) => s.day.slice(0, 10), (s) => s.bytes)),
      jobs: fill(sum(data.jobs, (s) => s.day.slice(0, 10), (s) => s.count)),
    };
  }, [data]);

  const selected = entity ? data?.entities.find((e) => e.id === entity) : null;
  const totalGpu = data ? data.entities.reduce((a, e) => a + e.gpu_seconds, 0) : 0;
  const tokens = data ? data.entities.reduce((a, e) => a + (e.usage.llm_tokens?.quantity ?? 0), 0) : 0;
  const csvHref = `/api/admin/usage.csv?${new URLSearchParams({ days: String(days), group })}`;

  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        title="Usage"
        description="Resource use per user or workspace over time, from the usage records Virelo keeps for local quotas."
        actions={
          <>
            <button type="button" className="btn btn-secondary" onClick={() => void reload(true)} disabled={loading}>
              {loading ? <span className="spinner" aria-hidden="true" /> : <IconRefresh size={14} />}
              Refresh
            </button>
            <a className="btn btn-secondary" href={csvHref} download>
              <IconDownload size={14} />
              Export CSV
            </a>
          </>
        }
      />

      <Alert kind="info" title="For local quotas, not billing">
        These figures help you share this server fairly, set quotas and plan capacity. Virelo has no billing and sends no
        usage anywhere.
      </Alert>

      <div className="flex flex-wrap items-center gap-3">
        <Tabs<UsageGroup>
          idBase="usage-group"
          label="Group usage by"
          value={group}
          onChange={(g) => {
            setGroup(g);
            setEntity(null);
          }}
          tabs={[
            { value: "user", label: "Per user" },
            { value: "workspace", label: "Per workspace" },
          ]}
        />
        <label htmlFor="usage-days" className="sr-only">
          Period
        </label>
        <select id="usage-days" className="select w-40" value={days} onChange={(e) => setDays(Number(e.target.value))}>
          {PERIODS.map((d) => (
            <option key={d} value={d}>
              Last {d} days
            </option>
          ))}
        </select>
        {entity ? (
          <span className="flex items-center gap-2 text-sm">
            Showing <strong className="max-w-[16rem] truncate">{selected?.label ?? "one " + group}</strong>
            <button type="button" className="btn btn-ghost btn-sm" onClick={() => setEntity(null)}>
              Show everyone
            </button>
          </span>
        ) : null}
      </div>

      {error && !data ? (
        <div className="card">
          <ErrorState title="Couldn't load usage" message={error} onRetry={() => void reload()} />
        </div>
      ) : !data || !charts ? (
        <div className="grid gap-4 md:grid-cols-2" aria-hidden="true">
          {Array.from({ length: 4 }, (_, i) => (
            <div key={i} className="skeleton h-56 w-full" />
          ))}
        </div>
      ) : (
        <>
          {error ? <Alert kind="warning">Showing earlier figures; refreshing failed: {error}</Alert> : null}
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <Stat label="Tokens" value={compactNumber(tokens)}>
              in the last {data.days} days
            </Stat>
            <Stat label="GPU time" value={formatDuration(totalGpu)}>
              measured by jobs and model calls
            </Stat>
            <Stat label="Stored files" value={formatBytes(data.storage_total_bytes)}>
              {entity ? "for this selection" : "on this server"}
            </Stat>
            <Stat label={group === "user" ? "Active users" : "Active workspaces"} value={formatNumber(data.entities.length)} />
          </div>

          {data.series.length === 0 && data.storage_added.length === 0 && data.jobs.length === 0 ? (
            <div className="card">
              <EmptyState icon={<IconChart size={22} />} title="No usage in this period">
                Usage is recorded when people chat, index documents, generate media or run evaluations.
              </EmptyState>
            </div>
          ) : (
            <div className="grid gap-4 lg:grid-cols-2">
              {charts.kinds.map((k) => (
                <BarChart key={k.kind} title={`${kindLabel(k.kind)} per day`} data={k.data} format={(v) => formatQuantity(v, k.unit)} />
              ))}
              <BarChart title="GPU seconds per day" data={charts.gpu} format={(v) => formatDuration(v)} />
              <BarChart title="Storage added per day" data={charts.storage} format={(v) => formatBytes(v)} />
              <BarChart title="Jobs per day" data={charts.jobs} format={(v) => formatNumber(v)} />
            </div>
          )}

          <section aria-labelledby="entities-h" className="flex flex-col gap-3">
            <h2 id="entities-h" className="text-lg font-semibold">
              {group === "user" ? "By user" : "By workspace"}
            </h2>
            <div className="card overflow-hidden">
              {data.entities.length === 0 ? (
                <EmptyState title="Nothing recorded">No {group === "user" ? "user" : "workspace"} used resources in this period.</EmptyState>
              ) : (
                <div className="scroll-thin overflow-x-auto">
                  <table className="table min-w-[48rem]">
                    <thead>
                      <tr>
                        <th scope="col">{group === "user" ? "User" : "Workspace"}</th>
                        {data.kinds.map((k) => (
                          <th key={k.kind} scope="col" className="text-right">
                            {kindLabel(k.kind)}
                          </th>
                        ))}
                        <th scope="col" className="text-right">
                          GPU time
                        </th>
                        <th scope="col" className="text-right">
                          Stored
                        </th>
                        <th scope="col">
                          <span className="sr-only">Actions</span>
                        </th>
                      </tr>
                    </thead>
                    <tbody>
                      {data.entities.map((e) => (
                        <tr key={e.id ?? e.label}>
                          <td className="max-w-[16rem]">
                            <div className="truncate" title={e.label}>
                              {e.label}
                            </div>
                            {e.name && e.name !== e.label ? <div className="truncate text-xs text-muted">{e.name}</div> : null}
                          </td>
                          {data.kinds.map((k) => (
                            <td key={k.kind} className="text-right tabular-nums">
                              {e.usage[k.kind] ? formatQuantity(e.usage[k.kind].quantity, e.usage[k.kind].unit) : "—"}
                            </td>
                          ))}
                          <td className="text-right tabular-nums">{formatDuration(e.gpu_seconds)}</td>
                          <td className="text-right tabular-nums">{formatBytes(e.storage_bytes)}</td>
                          <td className="text-right">
                            {e.id && e.id !== entity ? (
                              <button type="button" className="btn btn-ghost btn-sm" onClick={() => setEntity(e.id)}>
                                Show only
                              </button>
                            ) : null}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          </section>

          {data.models?.length ? (
            <section aria-labelledby="models-h" className="flex flex-col gap-3">
              <h2 id="models-h" className="text-lg font-semibold">
                By model
              </h2>
              <p className="text-sm text-muted">
                The model recorded with each use: the chat model, the ComfyUI weight files of an image or video job, or the speech model.
              </p>
              <div className="card overflow-hidden">
                <div className="scroll-thin overflow-x-auto">
                  <table className="table min-w-[48rem]">
                    <thead>
                      <tr>
                        <th scope="col">Model</th>
                        <th scope="col">Kind</th>
                        <th scope="col" className="text-right">
                          Uses
                        </th>
                        <th scope="col" className="text-right">
                          Quantity
                        </th>
                        <th scope="col" className="text-right">
                          GPU time
                        </th>
                      </tr>
                    </thead>
                    <tbody>
                      {data.models.map((m) => (
                        <tr key={`${m.model}|${m.kind}|${m.unit}`}>
                          <td className="max-w-[24rem]">
                            <div className="truncate font-mono text-xs" title={m.model}>
                              {m.model || "(not recorded)"}
                            </div>
                          </td>
                          <td>{kindLabel(m.kind)}</td>
                          <td className="text-right tabular-nums">{formatNumber(m.events)}</td>
                          <td className="text-right tabular-nums">{formatQuantity(m.quantity, m.unit)}</td>
                          <td className="text-right tabular-nums">{formatDuration(m.gpu_seconds)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            </section>
          ) : null}
        </>
      )}
    </div>
  );
}
