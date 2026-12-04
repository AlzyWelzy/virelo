// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useMemo } from "react";
import { IconCpu, IconRefresh } from "@/components/icons";
import { Alert, EmptyState, ErrorState, PageHeader, ProgressBar, Stat } from "@/components/ui";
import { formatBytes, formatDuration, formatNumber, formatPercent } from "@/lib/format";
import { useApi, useInterval } from "@/lib/hooks";
import type { Capacity, CapacityGpu, CapacityServices, ServiceProbe, StorageInfo } from "@/lib/types";

const REFRESH_MS = 5_000;
const SERVICES_MS = 15_000;

function ServiceRow({ s }: { s: ServiceProbe }) {
  const status = !s.expected ? (
    <span className="badge">Not deployed (no GPU)</span>
  ) : s.ok ? (
    <span className="badge badge-success">Up</span>
  ) : (
    <span className="badge badge-danger">Down</span>
  );
  const extra: string[] = [];
  for (const d of s.devices ?? []) {
    const used = d.vram_total_mb - d.vram_free_mb;
    extra.push(`${d.name}: ${(used / 1024).toFixed(1)} of ${(d.vram_total_mb / 1024).toFixed(1)} GB in use`);
  }
  if (s.models && Object.keys(s.models).length) {
    extra.push(
      Object.entries(s.models)
        .map(([k, ready]) => `${k.toUpperCase()} ${ready ? "loaded" : "loading"}`)
        .join(" · "),
    );
  }
  return (
    <tr>
      <td>
        <span className="font-semibold">{s.name}</span>
        <div className="text-xs text-muted">
          <code>{s.service}</code>
        </div>
      </td>
      <td>{status}</td>
      <td className="text-right tabular-nums">{s.latency_ms === null ? "—" : `${s.latency_ms} ms`}</td>
      <td className="max-w-[28rem]">
        <div className="truncate" title={s.detail}>
          {s.expected || s.ok ? s.detail : "Image, video and speech services run only on installations with a GPU."}
        </div>
        {extra.map((x) => (
          <div key={x} className="text-xs text-muted">
            {x}
          </div>
        ))}
      </td>
    </tr>
  );
}

function gb(mb: number | undefined): string {
  return mb === undefined ? "—" : `${(mb / 1024).toFixed(1)} GB`;
}

function GpuCard({ gpu, models }: { gpu: CapacityGpu; models: Capacity["installed_models"] }) {
  const used = gpu.memory_used_mb;
  const total = used !== undefined && gpu.memory_free_mb !== undefined ? used + gpu.memory_free_mb : undefined;
  const memFrac = used !== undefined && total ? used / total : null;
  const util = gpu.utilization_pct === undefined ? null : gpu.utilization_pct / 100;
  const hot = (gpu.temperature_c ?? 0) >= 85;
  return (
    <section className="card flex flex-col gap-4 p-4" aria-labelledby={`gpu-${gpu.index}`}>
      <header className="flex items-baseline justify-between gap-3">
        <h2 id={`gpu-${gpu.index}`} className="text-base font-semibold">
          GPU {String(gpu.index)}
        </h2>
        <span className="truncate text-sm text-muted">{gpu.name || "Unknown model"}</span>
      </header>
      <div>
        <div className="mb-1 flex justify-between text-sm">
          <span>Memory</span>
          <span className="tabular-nums text-muted">
            {gb(used)} of {gb(total)}
          </span>
        </div>
        <ProgressBar value={memFrac} label={`GPU ${gpu.index} memory in use`} />
      </div>
      <div>
        <div className="mb-1 flex justify-between text-sm">
          <span>Utilisation</span>
          <span className="tabular-nums text-muted">{formatPercent(util)}</span>
        </div>
        <ProgressBar value={util} label={`GPU ${gpu.index} utilisation`} />
      </div>
      <dl className="grid grid-cols-2 gap-2 text-sm">
        <div>
          <dt className="text-muted">Temperature</dt>
          <dd className={`m-0 tabular-nums ${hot ? "font-semibold text-danger" : ""}`}>
            {gpu.temperature_c === undefined ? "—" : `${Math.round(gpu.temperature_c)} °C`}
            {hot ? " (hot)" : ""}
          </dd>
        </div>
        <div>
          <dt className="text-muted">Power</dt>
          <dd className="m-0 tabular-nums">{gpu.power_w === undefined ? "—" : `${Math.round(gpu.power_w)} W`}</dd>
        </div>
      </dl>
      <div>
        <h3 className="mb-1 text-xs font-semibold uppercase tracking-wider text-subtle">Installed models</h3>
        {models.length === 0 ? (
          <p className="text-sm text-muted">None assigned to this GPU.</p>
        ) : (
          <ul className="flex flex-wrap gap-1.5">
            {models.map((m) => (
              <li key={m.id} className="badge" title={`${m.task} · about ${formatNumber(m.vram_gb)} GB VRAM`}>
                {m.id}
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}

export function CapacityPage() {
  const cap = useApi<Capacity>("/api/admin/capacity");
  const storage = useApi<StorageInfo>("/api/admin/storage");
  const services = useApi<CapacityServices>("/api/admin/capacity/services");
  useInterval(() => void services.reload(true), SERVICES_MS);
  useInterval(() => void cap.reload(true), REFRESH_MS);
  useInterval(() => void storage.reload(true), 60_000);
  const data = cap.data;

  const byGpu = useMemo(() => {
    const m = new Map<string, Capacity["installed_models"]>();
    for (const x of data?.installed_models ?? []) {
      const k = x.gpu === null ? "cpu" : String(x.gpu);
      m.set(k, [...(m.get(k) ?? []), x]);
    }
    return m;
  }, [data]);

  const diskUsed = data ? data.disk.models_total_gb - data.disk.models_free_gb : 0;
  const diskFrac = data && data.disk.models_total_gb > 0 ? diskUsed / data.disk.models_total_gb : null;
  const queues = data ? Object.entries(data.queues) : [];
  const queued = queues.reduce((a, [, q]) => a + q.queued, 0);
  const running = queues.reduce((a, [, q]) => a + q.running, 0);
  const unassigned = byGpu.get("cpu") ?? [];
  const gpuIndexes = new Set((data?.gpus ?? []).map((g) => String(g.index)));
  const orphanGpus = Array.from(byGpu.keys()).filter((k) => k !== "cpu" && !gpuIndexes.has(k));

  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        title="Capacity"
        description="What the hardware is doing right now: GPU memory, utilisation and temperature, disk, job queues and inference services. Refreshes every 5 seconds."
        actions={
          <button type="button" className="btn btn-secondary" onClick={() => void cap.reload(true)} disabled={cap.loading}>
            {cap.loading ? <span className="spinner" aria-hidden="true" /> : <IconRefresh size={14} />}
            Refresh
          </button>
        }
      />

      {cap.error && !data ? (
        <div className="card">
          <ErrorState title="Couldn't load capacity" message={cap.error} onRetry={() => void cap.reload()} />
        </div>
      ) : !data ? (
        <div className="grid gap-4 md:grid-cols-3" aria-hidden="true">
          {Array.from({ length: 6 }, (_, i) => (
            <div key={i} className="skeleton h-28 w-full" />
          ))}
        </div>
      ) : (
        <>
          {cap.error ? <Alert kind="warning">Showing the last reading; refreshing failed: {cap.error}</Alert> : null}
          {!data.gpu_mode ? (
            <Alert kind="info">
              This installation runs in CPU mode: the GPU queues (<code>gpu1-media</code> for images and video, <code>gpu1-speech</code> for
              speech) have no service behind them, and their jobs are refused.
            </Alert>
          ) : null}
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <Stat label="Jobs queued" value={formatNumber(queued)} tone={queued > 20 ? "warning" : undefined} />
            <Stat label="Jobs running" value={formatNumber(running)} />
            <Stat label="Model disk free" value={`${formatNumber(data.disk.models_free_gb)} GB`} tone={diskFrac !== null && diskFrac > 0.9 ? "danger" : undefined}>
              of {formatNumber(data.disk.models_total_gb)} GB ({formatPercent(diskFrac)} used)
            </Stat>
            <Stat label="User files" value={storage.data ? formatBytes(storage.data.total_bytes) : storage.error ? "—" : "…"}>
              {storage.data ? `${formatNumber(storage.data.assets)} files and generated media` : storage.error ?? "Loading…"}
            </Stat>
          </div>

          <section aria-labelledby="gpus-h" className="flex flex-col gap-3">
            <h2 id="gpus-h" className="text-lg font-semibold">
              GPUs
            </h2>
            {!data.gpu_metrics_available ? (
              <div className="card">
                <EmptyState icon={<IconCpu size={22} />} title="GPU metrics are unavailable">
                  The GPU exporter (DCGM) is not reporting to Prometheus. Queue and disk figures below are still current.
                </EmptyState>
              </div>
            ) : (
              <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
                {data.gpus.map((g) => (
                  <GpuCard key={String(g.index)} gpu={g} models={byGpu.get(String(g.index)) ?? []} />
                ))}
              </div>
            )}
            {unassigned.length > 0 || orphanGpus.length > 0 ? (
              <div className="card p-4 text-sm">
                <h3 className="mb-1 font-semibold">Installed models without live GPU metrics</h3>
                <ul className="flex flex-wrap gap-1.5">
                  {[...unassigned, ...orphanGpus.flatMap((k) => byGpu.get(k) ?? [])].map((m) => (
                    <li key={m.id} className="badge" title={`${m.task}`}>
                      {m.id}
                      {m.gpu === null ? " · CPU" : ` · GPU ${m.gpu}`}
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}
          </section>

          <section aria-labelledby="queues-h" className="flex flex-col gap-3">
            <h2 id="queues-h" className="text-lg font-semibold">
              Job queues
            </h2>
            <div className="card overflow-hidden">
              <div className="scroll-thin overflow-x-auto">
                <table className="table min-w-[56rem]">
                  <thead>
                    <tr>
                      <th scope="col">Queue</th>
                      <th scope="col">Runs on</th>
                      <th scope="col" className="text-right">
                        Queued
                      </th>
                      <th scope="col" className="text-right">
                        Running
                      </th>
                      <th scope="col" className="text-right">
                        Concurrency
                      </th>
                      <th scope="col" className="text-right">
                        Oldest wait
                      </th>
                      <th scope="col">Job kinds</th>
                    </tr>
                  </thead>
                  <tbody>
                    {queues.map(([name, q]) => (
                      <tr key={name}>
                        <td>
                          <code className="text-xs">{name}</code>
                          {!q.available ? <span className="badge badge-warning ml-1.5">Needs a GPU</span> : null}
                          {q.about ? <div className="text-xs text-muted">{q.about}</div> : null}
                        </td>
                        <td>{q.resource}</td>
                        <td className="text-right tabular-nums">{formatNumber(q.queued)}</td>
                        <td className="text-right tabular-nums">
                          {formatNumber(q.running)}
                          {q.running >= q.concurrency && q.concurrency > 0 ? <span className="badge ml-2">full</span> : null}
                        </td>
                        <td className="text-right tabular-nums">{formatNumber(q.concurrency)}</td>
                        <td className={`text-right tabular-nums ${(q.oldest_queued_s ?? 0) > 600 ? "font-semibold text-warning" : ""}`}>
                          {formatDuration(q.oldest_queued_s)}
                        </td>
                        <td className="max-w-[18rem]">
                          {q.kinds.length ? (
                            <span className="text-xs text-muted">{q.kinds.join(", ")}</span>
                          ) : (
                            <span className="text-subtle">—</span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          </section>
          <section aria-labelledby="services-h" className="flex flex-col gap-3">
            <h2 id="services-h" className="text-lg font-semibold">
              Inference services
            </h2>
            <div className="card overflow-hidden">
              {services.error && !services.data ? (
                <ErrorState title="Couldn't check the services" message={services.error} onRetry={() => void services.reload()} />
              ) : !services.data ? (
                <div className="skeleton m-4 h-24" aria-hidden="true" />
              ) : (
                <div className="scroll-thin overflow-x-auto">
                  <table className="table min-w-[48rem]">
                    <thead>
                      <tr>
                        <th scope="col">Service</th>
                        <th scope="col">Status</th>
                        <th scope="col" className="text-right">
                          Response
                        </th>
                        <th scope="col">Details</th>
                      </tr>
                    </thead>
                    <tbody>
                      {services.data.services.map((x) => (
                        <ServiceRow key={x.service} s={x} />
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          </section>
        </>
      )}
    </div>
  );
}
