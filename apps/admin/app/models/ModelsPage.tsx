// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { IconBox, IconDownload, IconPlay, IconRefresh, IconStar } from "@/components/icons";
import { Alert, ConfirmDialog, Dialog, EmptyState, ErrorState, PageHeader, ProgressBar } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { compactNumber, formatDateTime, formatDuration, formatNumber, relativeTime } from "@/lib/format";
import { useApi, useInterval } from "@/lib/hooks";
import type { AdminJob, AdminModel, BenchmarkRecord, JobList, ModelRuntime, ModelsRuntime } from "@/lib/types";

const TASK_LABEL: Record<string, string> = {
  chat: "Chat and agents",
  embedding: "Embeddings",
  rerank: "Reranking",
  asr: "Speech to text",
  tts: "Text to speech",
  image: "Image generation",
  "image-edit": "Image editing",
  upscale: "Upscaling",
  video: "Video generation",
};
const SERVICE_LABEL: Record<string, string> = {
  llm: "chat server (vLLM or llama.cpp)",
  embed: "embedding server (TEI)",
  rerank: "reranking server (TEI)",
  comfyui: "ComfyUI",
  speech: "speech service",
};
const UNIT_ONE: Record<string, string> = { images: "image", seconds: "second", tokens: "token", chars: "character", characters: "character" };
const RUNTIME_DAYS = 30;
const BENCHMARKABLE = ["chat", "embedding", "rerank"];

const STATUS: Record<string, { label: string; cls: string }> = {
  available: { label: "Not installed", cls: "badge" },
  queued: { label: "Queued", cls: "badge badge-info" },
  downloading: { label: "Downloading", cls: "badge badge-accent" },
  installed: { label: "Installed", cls: "badge badge-success" },
  failed: { label: "Failed", cls: "badge badge-danger" },
};

type R = Record<string, unknown>;
const num = (v: unknown): number | undefined => (typeof v === "number" ? v : undefined);

export function benchmarkSummary(b: BenchmarkRecord | undefined): string | null {
  if (!b) return null;
  const r = b.results as R;
  if (b.task === "chat") {
    const s = (r.single_stream ?? {}) as R;
    const c = (r.concurrent ?? {}) as R;
    return `TTFT ${num(s.ttft_s)?.toFixed(2) ?? "—"} s · ${formatNumber(num(s.tokens_per_s))} tok/s · ${formatNumber(num(c.streams))} streams ${formatNumber(num(c.aggregate_tokens_per_s))} tok/s`;
  }
  if (b.task === "embedding") return `${formatNumber(num(r.texts_per_s))} texts/s · batch of ${formatNumber(num(r.batch_size))} in ${num(r.batch_latency_s)?.toFixed(3) ?? "—"} s`;
  if (b.task === "rerank") return `${formatNumber(num(r.pairs_per_s))} pairs/s · batch of ${formatNumber(num(r.batch_size))} in ${num(r.batch_latency_s)?.toFixed(3) ?? "—"} s`;
  return null;
}

/** One line about how a model performed in real use (media models have no synthetic benchmark). */
export function observedSummary(rt: ModelRuntime | undefined): string | null {
  const o = rt?.observed?.[0];
  if (!o) return null;
  const per = o.gpu_seconds_per_unit !== null ? ` · ${o.gpu_seconds_per_unit.toFixed(o.gpu_seconds_per_unit < 10 ? 2 : 1)} GPU s per ${UNIT_ONE[o.unit] ?? o.unit}` : "";
  return `${compactNumber(o.quantity)} ${o.unit} (${formatNumber(o.events)} uses)${per}`;
}

function ObservedTables({ rt }: { rt: ModelRuntime | undefined }) {
  const timings = Object.entries(rt?.job_timings ?? {});
  if (!rt?.observed.length && !timings.length) {
    return <p className="text-muted">Nothing recorded for this model in the last {RUNTIME_DAYS} days.</p>;
  }
  return (
    <div className="flex flex-col gap-3">
      {rt?.observed.length ? (
        <div className="scroll-thin overflow-x-auto">
          <table className="table">
            <caption className="sr-only">Recorded use</caption>
            <thead>
              <tr>
                <th scope="col">Kind</th>
                <th scope="col" className="text-right">Uses</th>
                <th scope="col" className="text-right">Quantity</th>
                <th scope="col" className="text-right">GPU seconds</th>
                <th scope="col" className="text-right">GPU s per unit</th>
              </tr>
            </thead>
            <tbody>
              {rt.observed.map((o) => (
                <tr key={`${o.kind}-${o.unit}`}>
                  <td>{o.kind}</td>
                  <td className="text-right tabular-nums">{formatNumber(o.events)}</td>
                  <td className="text-right tabular-nums">
                    {formatNumber(Math.round(o.quantity * 100) / 100)} {o.unit}
                  </td>
                  <td className="text-right tabular-nums">{formatNumber(Math.round(o.gpu_seconds))}</td>
                  <td className="text-right tabular-nums">{o.gpu_seconds_per_unit === null ? "—" : o.gpu_seconds_per_unit.toFixed(3)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
      {timings.length ? (
        <div className="scroll-thin overflow-x-auto">
          <table className="table">
            <caption className="sr-only">Job timings</caption>
            <thead>
              <tr>
                <th scope="col">Job kind</th>
                <th scope="col" className="text-right">Jobs</th>
                <th scope="col" className="text-right">Failed</th>
                <th scope="col" className="text-right">Median run</th>
                <th scope="col" className="text-right">95th percentile</th>
                <th scope="col" className="text-right">Mean wait</th>
              </tr>
            </thead>
            <tbody>
              {timings.map(([kind, t]) => (
                <tr key={kind}>
                  <td>
                    <code className="text-xs">{kind}</code>
                  </td>
                  <td className="text-right tabular-nums">{formatNumber(t.jobs)}</td>
                  <td className="text-right tabular-nums">{formatNumber(t.failed)}</td>
                  <td className="text-right tabular-nums">{formatDuration(t.median_run_s)}</td>
                  <td className="text-right tabular-nums">{formatDuration(t.p95_run_s)}</td>
                  <td className="text-right tabular-nums">{formatDuration(t.mean_wait_s)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
    </div>
  );
}

function BenchmarkDialog({ model, runtime, onClose }: { model: AdminModel | null; runtime: ModelRuntime | undefined; onClose: () => void }) {
  const latest = model?.benchmark?.latest;
  const history = model?.benchmark?.history ?? [];
  const legacy = model ? Object.fromEntries(Object.entries(model.benchmark ?? {}).filter(([k]) => k !== "latest" && k !== "history")) : {};
  return (
    <Dialog open={model !== null} onClose={onClose} wide title={model ? `Performance · ${model.id}` : "Performance"} description="Measured on this server, with its current load. Never quoted from specifications.">
      {model ? (
        <div className="flex flex-col gap-4 pb-2 text-sm">
          <section aria-labelledby="observed-h" className="flex flex-col gap-2">
            <h3 id="observed-h" className="text-xs font-semibold uppercase tracking-wider text-subtle">
              Observed in the last {RUNTIME_DAYS} days
            </h3>
            <ObservedTables rt={runtime} />
          </section>
          <h3 className="text-xs font-semibold uppercase tracking-wider text-subtle">Benchmark</h3>
          {latest ? (
            <>
              <p className="text-muted">
                Latest run {formatDateTime(latest.measured_at)} against <code className="text-xs">{latest.served || "the served model"}</code>
                {latest.gpu !== null && latest.gpu !== undefined ? ` on GPU ${latest.gpu}` : ""}.
              </p>
              <p className="font-semibold">{benchmarkSummary(latest)}</p>
              <pre className="scroll-thin max-h-64 overflow-auto rounded-md bg-surface-2 p-3 font-mono text-xs">{JSON.stringify(latest.results, null, 2)}</pre>
            </>
          ) : (
            <p className="text-muted">
              {model && BENCHMARKABLE.includes(model.task)
                ? "No benchmark has been run for this model yet."
                : "Image, video and speech models have no synthetic benchmark; the observed figures above are their record."}
            </p>
          )}
          {history.length ? (
            <div>
              <h3 className="mb-1 text-xs font-semibold uppercase tracking-wider text-subtle">Earlier runs</h3>
              <ul className="m-0 list-none space-y-1 p-0">
                {history.map((h) => (
                  <li key={h.job_id}>
                    <span className="text-muted">{formatDateTime(h.measured_at)}:</span> {benchmarkSummary(h)}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
          {Object.keys(legacy).length ? (
            <div>
              <h3 className="mb-1 text-xs font-semibold uppercase tracking-wider text-subtle">Recorded notes</h3>
              <pre className="scroll-thin max-h-48 overflow-auto rounded-md bg-surface-2 p-3 font-mono text-xs">{JSON.stringify(legacy, null, 2)}</pre>
            </div>
          ) : null}
        </div>
      ) : null}
    </Dialog>
  );
}

export function ModelsPage() {
  const { data, error, loading, reload } = useApi<AdminModel[]>("/api/admin/models");
  const [scanning, setScanning] = useState(false);
  // Reconcile the registry with what is on disk once on open (and on demand); polling skips that work.
  const rescan = useCallback(async () => {
    setScanning(true);
    try {
      await api("/api/admin/models?sync=true");
      await reload(true);
    } catch {
      /* the list below shows the error state */
    } finally {
      setScanning(false);
    }
  }, [reload]);
  useEffect(() => {
    void rescan();
  }, [rescan]);
  const busyModels = (data ?? []).some((m) => m.status === "queued" || m.status === "downloading");
  const jobs = useApi<JobList>("/api/admin/jobs?kind=models.&limit=50");
  const runtime = useApi<ModelsRuntime>(`/api/admin/models/runtime?days=${RUNTIME_DAYS}`);
  useInterval(() => void runtime.reload(true), 60_000);
  const rt = runtime.data?.models ?? {};
  const anyJobActive = (jobs.data?.items ?? []).some((j) => j.status === "queued" || j.status === "running");
  useInterval(
    () => {
      void jobs.reload(true);
      void reload(true);
    },
    busyModels || anyJobActive ? 2500 : 30_000,
  );

  const activeJob = useMemo(() => {
    const map: Record<string, AdminJob> = {};
    for (const j of jobs.data?.items ?? []) {
      const id = (j.input as { model_id?: string } | null)?.model_id;
      if (id && (j.status === "queued" || j.status === "running") && !map[id]) map[id] = j;
    }
    return map;
  }, [jobs.data]);

  const [notice, setNotice] = useState<{ kind: "success" | "danger"; text: string } | null>(null);
  const [rowBusy, setRowBusy] = useState<string | null>(null);
  const [installing, setInstalling] = useState<AdminModel | null>(null);
  const [details, setDetails] = useState<AdminModel | null>(null);

  const act = useCallback(
    async (m: AdminModel, what: "benchmark" | "default") => {
      setRowBusy(m.id);
      setNotice(null);
      try {
        if (what === "benchmark") {
          await api(`/api/admin/models/${encodeURIComponent(m.id)}/benchmark`, { method: "POST" });
          setNotice({ kind: "success", text: `Benchmark of ${m.id} started. Results appear here when it finishes (a few minutes).` });
        } else {
          await api(`/api/admin/models/${encodeURIComponent(m.id)}/default`, { method: "PUT" });
          setNotice({ kind: "success", text: `${m.id} is now the default ${TASK_LABEL[m.task]?.toLowerCase() ?? m.task} model in the registry.` });
        }
        await Promise.all([reload(true), jobs.reload(true), runtime.reload(true)]);
      } catch (e) {
        setNotice({ kind: "danger", text: errorMessage(e) });
      } finally {
        setRowBusy(null);
      }
    },
    [reload, jobs, runtime],
  );

  const groups = useMemo(() => {
    const g: Record<string, AdminModel[]> = {};
    for (const m of data ?? []) (g[m.task] ??= []).push(m);
    return Object.entries(g).sort(([a], [b]) => Object.keys(TASK_LABEL).indexOf(a) - Object.keys(TASK_LABEL).indexOf(b));
  }, [data]);

  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        title="Models"
        description="Open-weight models this installation can run, with their licences and the resources they need. Benchmarks are measured on this server."
        actions={
          <button
            type="button"
            className="btn btn-secondary"
            onClick={() => void rescan()}
            disabled={loading || scanning}
          >
            {loading || scanning ? <span className="spinner" aria-hidden="true" /> : <IconRefresh size={14} />}
            Re-scan disk
          </button>
        }
      />
      <Alert kind="info">
        Image and video models run in ComfyUI on the <code>gpu1-media</code> queue (one job at a time); speech models in the speech
        service on <code>gpu1-speech</code>. The default marks the administrator&apos;s choice for each task in the registry. Switching the model the chat service actually
        serves still means changing <code>/srv/virelo/config/llm.env</code> and restarting the <code>llm</code> service (see the models
        documentation); a benchmark always measures the model that is being served.
      </Alert>
      {notice ? (
        <Alert kind={notice.kind} action={<button type="button" className="btn btn-ghost btn-sm" onClick={() => setNotice(null)}>Dismiss</button>}>
          {notice.text}
        </Alert>
      ) : null}

      {error && !data ? (
        <div className="card">
          <ErrorState title="Couldn't load the model registry" message={error} onRetry={() => void reload()} />
        </div>
      ) : !data ? (
        <div className="flex flex-col gap-3" aria-hidden="true">
          {Array.from({ length: 4 }, (_, i) => (
            <div key={i} className="skeleton h-28 w-full" />
          ))}
        </div>
      ) : data.length === 0 ? (
        <div className="card">
          <EmptyState icon={<IconBox size={22} />} title="The registry is empty">
            Re-scan to load the built-in catalog.
          </EmptyState>
        </div>
      ) : (
        groups.map(([task, models]) => (
          <section key={task} className="card overflow-hidden" aria-labelledby={`task-${task}`}>
            <h2 id={`task-${task}`} className="border-b border-border px-5 py-3 text-base font-semibold">
              {TASK_LABEL[task] ?? task}
            </h2>
            <div className="scroll-thin overflow-x-auto">
              <table className="table min-w-[64rem]">
                <thead>
                  <tr>
                    <th scope="col">Model</th>
                    <th scope="col">Licence</th>
                    <th scope="col" className="text-right">
                      Size
                    </th>
                    <th scope="col" className="text-right">
                      VRAM
                    </th>
                    <th scope="col">GPU</th>
                    <th scope="col">Status</th>
                    <th scope="col">Performance</th>
                    <th scope="col" className="text-right">
                      <span className="sr-only">Actions</span>
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {models.map((m) => {
                    const job = activeJob[m.id];
                    const st = STATUS[m.status] ?? { label: m.status, cls: "badge" };
                    const summary = benchmarkSummary(m.benchmark?.latest);
                    const run = rt[m.id];
                    const observed = observedSummary(run);
                    return (
                      <tr key={m.id}>
                        <td className="max-w-[22rem]">
                          <div className="flex flex-wrap items-center gap-1.5 font-semibold">
                            {m.id}
                            {m.default_for_task ? (
                              <span className="badge badge-teal">
                                <IconStar size={11} /> Default
                              </span>
                            ) : null}
                          </div>
                          <div className="truncate font-mono text-xs text-muted" title={m.repo}>
                            {m.repo} · {m.backend}
                          </div>
                          {m.notes ? <div className="mt-0.5 text-xs text-muted">{m.notes}</div> : null}
                          {run?.service ? (
                            <div className="mt-0.5 text-xs text-muted">
                              Runs in the {SERVICE_LABEL[run.service] ?? run.service}
                              {run.queues.length ? (
                                <>
                                  {" "}
                                  · queue <code>{run.queues.join(", ")}</code>
                                </>
                              ) : null}
                              {!run.available ? <span className="badge badge-warning ml-1.5">Needs a GPU</span> : null}
                            </div>
                          ) : null}
                        </td>
                        <td>
                          <span className="badge">{m.license}</span>
                          {!m.commercial_use ? <div className="mt-1 text-xs text-warning">Non-commercial licence</div> : null}
                        </td>
                        <td className="whitespace-nowrap text-right tabular-nums">{m.size_gb ? `${m.size_gb} GB` : "—"}</td>
                        <td className="whitespace-nowrap text-right tabular-nums">{m.vram_gb ? `${m.vram_gb} GB` : "CPU"}</td>
                        <td>{m.gpu ?? "—"}</td>
                        <td className="min-w-[10rem]">
                          <span className={st.cls}>
                            {m.status === "downloading" ? <span className="pulse-dot" aria-hidden="true" /> : null}
                            {st.label}
                          </span>
                          {job ? (
                            <div className="mt-1.5">
                              <ProgressBar value={job.status === "queued" ? null : job.progress} label={`${job.kind} progress for ${m.id}`} />
                              <div className="mt-0.5 text-xs text-muted">
                                {job.kind === "models.benchmark" ? "Benchmarking" : "Installing"}
                                {job.output?.note ? ` · ${job.output.note}` : job.status === "queued" ? " · queued" : ""}
                              </div>
                            </div>
                          ) : null}
                          {m.status === "failed" && m.error ? (
                            <div className="mt-1 max-w-[16rem] truncate text-xs text-danger" title={m.error}>
                              {m.error}
                            </div>
                          ) : null}
                        </td>
                        <td className="max-w-[18rem]">
                          {summary ? (
                            <button type="button" className="cursor-pointer border-0 bg-transparent p-0 text-left text-sm text-fg underline decoration-dotted underline-offset-2" onClick={() => setDetails(m)}>
                              {summary}
                              <span className="block text-xs text-muted no-underline">{relativeTime(m.benchmark.latest?.measured_at)}</span>
                            </button>
                          ) : observed ? (
                            <button type="button" className="cursor-pointer border-0 bg-transparent p-0 text-left text-sm text-fg underline decoration-dotted underline-offset-2" onClick={() => setDetails(m)}>
                              {observed}
                              <span className="block text-xs text-muted no-underline">observed, last {RUNTIME_DAYS} days</span>
                            </button>
                          ) : Object.keys(m.benchmark ?? {}).length ? (
                            <button type="button" className="btn btn-ghost btn-sm" onClick={() => setDetails(m)}>
                              View notes
                            </button>
                          ) : (
                            <span className="text-subtle">—</span>
                          )}
                        </td>
                        <td className="whitespace-nowrap text-right">
                          <span className="inline-flex gap-1.5">
                            {m.status === "available" || m.status === "failed" ? (
                              <button type="button" className="btn btn-primary btn-sm" disabled={rowBusy === m.id} onClick={() => setInstalling(m)}>
                                <IconDownload size={14} /> Install
                              </button>
                            ) : null}
                            {m.status === "installed" && BENCHMARKABLE.includes(m.task) ? (
                              <button type="button" className="btn btn-secondary btn-sm" disabled={rowBusy === m.id || !!job} onClick={() => void act(m, "benchmark")}>
                                {rowBusy === m.id ? <span className="spinner" aria-hidden="true" /> : <IconPlay size={13} />} Benchmark
                              </button>
                            ) : null}
                            {m.status === "installed" && !m.default_for_task ? (
                              <button type="button" className="btn btn-ghost btn-sm" disabled={rowBusy === m.id} onClick={() => void act(m, "default")}>
                                Make default
                              </button>
                            ) : null}
                          </span>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </section>
        ))
      )}

      <ConfirmDialog
        open={installing !== null}
        onClose={() => setInstalling(null)}
        title={`Install ${installing?.id ?? "model"}?`}
        confirmLabel="Install"
        onConfirm={async () => {
          if (!installing) return;
          await api(`/api/admin/models/${encodeURIComponent(installing.id)}/install`, { method: "POST" });
          setNotice({ kind: "success", text: `Downloading ${installing.id}. Progress is shown in its row.` });
          await Promise.all([reload(true), jobs.reload(true)]);
        }}
      >
        Downloads about <strong className="text-fg">{installing?.size_gb} GB</strong> from <code>{installing?.repo}</code> into the models
        directory (one download at a time). Licence: <strong className="text-fg">{installing?.license}</strong>.
        {installing && !installing.commercial_use ? " This licence does not allow commercial use." : ""}
        {installing && rt[installing.id] && !rt[installing.id].available
          ? " This installation has no GPU, so the model can be downloaded but not used until a GPU is added."
          : ""}
      </ConfirmDialog>
      <BenchmarkDialog model={details} runtime={details ? rt[details.id] : undefined} onClose={() => setDetails(null)} />
    </div>
  );
}
