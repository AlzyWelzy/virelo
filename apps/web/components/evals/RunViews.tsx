// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { api, errorMessage } from "@/lib/api";
import { formatDateTime, formatNumber, relativeTime } from "@/lib/format";
import { useJobStream } from "@/lib/jobs";
import { isActiveJob, type EvalCompare, type EvalMetrics, type EvalResult, type EvalRun, type EvalSide } from "@/lib/types";
import { IconArrowLeft, IconFlask, IconRefresh } from "../icons";
import { Alert, ConfirmDialog, CopyButton, EmptyState, ErrorState, ProgressBar } from "../ui";
import { Pre, PassBadge, RegressionBadge, RunStatusBadge, pct, seconds } from "./shared";

/* ------------------------------------------------------------------ live progress */

/** Follows the run's job (Server-Sent Events, polling fallback) and reports when it finishes. */
function LiveProgress({ run, onFinished }: { run: EvalRun; onFinished: () => void }) {
  const job = useJobStream(run.job_id, onFinished);
  const progress = job ? job.progress : run.progress;
  const status = job?.status ?? run.status;
  const note = job?.output?.note ?? run.note;
  return (
    <div className="min-w-[10rem]">
      <ProgressBar value={status === "queued" ? null : progress} label={`Progress of ${run.name}`} />
      <div className="mt-1 truncate text-xs text-muted" aria-live="polite">
        {status === "queued" ? "Waiting for a worker…" : note || `${Math.round(progress * 100)}%`}
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ runs list */

export function RunsList({ runs, error, onRetry, onOpen, onFinished }: {
  runs: EvalRun[] | null;
  error: string | null;
  onRetry: () => void;
  onOpen: (id: string) => void;
  onFinished: () => void;
}) {
  if (error && !runs) return <ErrorState title="Couldn't load runs" message={error} onRetry={onRetry} />;
  if (!runs)
    return (
      <div className="flex flex-col gap-2 p-4" aria-hidden="true">
        {Array.from({ length: 4 }, (_, i) => (
          <div key={i} className="skeleton h-10" />
        ))}
      </div>
    );
  if (runs.length === 0)
    return (
      <EmptyState icon={<IconFlask size={22} />} title="No runs yet">
        Open a dataset and choose Run to evaluate the chat agent, a specialist, one of your custom agents or knowledge search against it.
      </EmptyState>
    );
  return (
    <div className="scroll-thin overflow-x-auto">
      <table className="table min-w-[52rem]">
        <thead>
          <tr>
            <th scope="col">Run</th>
            <th scope="col">Status</th>
            <th scope="col" className="text-right">
              Passed
            </th>
            <th scope="col" className="text-right">
              Mean score
            </th>
            <th scope="col">Started</th>
          </tr>
        </thead>
        <tbody>
          {runs.map((r) => (
            <tr key={r.id}>
              <td className="max-w-[22rem]">
                <button type="button" className="block max-w-full cursor-pointer truncate text-left font-medium text-accent underline-offset-2 hover:underline" onClick={() => onOpen(r.id)}>
                  {r.name}
                </button>
                <div className="truncate text-xs text-muted">
                  {r.dataset_name ?? "Deleted dataset"} · {r.target_label}
                  {r.judge ? " · judge" : ""}
                </div>
              </td>
              <td>
                <span className="flex flex-wrap items-center gap-1.5">
                  <RunStatusBadge status={r.status} />
                  <RegressionBadge regression={r.regression === true ? true : null} />
                </span>
                {isActiveJob(r.status) && r.job_id ? (
                  <div className="mt-1.5">
                    <LiveProgress run={r} onFinished={onFinished} />
                  </div>
                ) : r.error ? (
                  <div className="mt-1 max-w-[16rem] truncate text-xs text-danger" title={r.error}>
                    {r.error}
                  </div>
                ) : null}
              </td>
              <td className="text-right tabular-nums">
                {r.status === "succeeded" ? (
                  <>
                    {pct(r.metrics.pass_rate)}
                    <div className="text-xs text-muted">
                      {formatNumber(r.metrics.passed)} of {formatNumber(r.metrics.cases)}
                    </div>
                  </>
                ) : (
                  "—"
                )}
              </td>
              <td className="text-right tabular-nums">{r.status === "succeeded" ? (r.metrics.mean_score ?? 0).toFixed(2) : "—"}</td>
              <td className="whitespace-nowrap" title={formatDateTime(r.created_at)}>
                {relativeTime(r.created_at)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/* ------------------------------------------------------------------ metrics */

function Metric({ label, value, sub, tone }: { label: string; value: ReactNode; sub?: ReactNode; tone?: "danger" | "success" }) {
  return (
    <div className="rounded-lg border border-border p-3">
      <div className="text-xs font-semibold uppercase tracking-wide text-muted">{label}</div>
      <div className={`mt-1 text-xl font-bold tabular-nums ${tone === "danger" ? "text-danger" : tone === "success" ? "text-success" : ""}`}>{value}</div>
      {sub ? <div className="mt-0.5 text-xs text-muted">{sub}</div> : null}
    </div>
  );
}

function MetricsGrid({ m }: { m: Partial<EvalMetrics> }) {
  return (
    <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
      <Metric label="Pass rate" value={pct(m.pass_rate)} sub={`${formatNumber(m.passed)} of ${formatNumber(m.cases)} cases`} />
      <Metric label="Mean score" value={(m.mean_score ?? 0).toFixed(2)} sub="0 to 1 per case" />
      <Metric label="Judge" value={m.judge?.mean !== null && m.judge?.mean !== undefined ? `${m.judge.mean.toFixed(2)} / 5` : "—"} sub={m.judge?.cases ? `${m.judge.cases} judged` : "not used"} />
      <Metric label="Latency p50" value={seconds(m.latency_s?.p50)} sub={`p95 ${seconds(m.latency_s?.p95)} · max ${seconds(m.latency_s?.max)}`} />
      <Metric label="Tokens" value={formatNumber((m.tokens?.input ?? 0) + (m.tokens?.output ?? 0))} sub={`${formatNumber(m.tokens?.input)} in · ${formatNumber(m.tokens?.output)} out`} />
      <Metric label="Errors" value={formatNumber(m.errors)} tone={m.errors ? "danger" : undefined} sub={m.unscored ? `${m.unscored} unscored` : "cases that failed to run"} />
    </div>
  );
}

function Breakdown({ title, rows }: { title: string; rows: { name: string; passed: number; total: number; rate: number }[] }) {
  if (!rows.length) return null;
  return (
    <div>
      <h3 className="mb-1.5 text-sm font-semibold">{title}</h3>
      <table className="table">
        <thead>
          <tr>
            <th scope="col">Name</th>
            <th scope="col" className="text-right">
              Passed
            </th>
            <th scope="col" className="w-40">
              <span className="sr-only">Rate</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.name}>
              <td className="max-w-[14rem] truncate">{r.name}</td>
              <td className="whitespace-nowrap text-right tabular-nums">
                {r.passed}/{r.total} · {pct(r.rate)}
              </td>
              <td>
                <ProgressBar value={r.rate} label={`${title}: ${r.name}`} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/* ------------------------------------------------------------------ one result */

function ResultBody({ r }: { r: EvalSide & { trace?: EvalResult["trace"]; expected?: string } }) {
  return (
    <div className="flex flex-col gap-3 text-sm">
      {r.error ? <Alert kind="danger" title="The target failed">{r.error}</Alert> : null}
      <div>
        <h4 className="mb-1 text-xs font-semibold uppercase tracking-wider text-subtle">Output</h4>
        <Pre>{r.output}</Pre>
      </div>
      {r.checks?.length ? (
        <div>
          <h4 className="mb-1 text-xs font-semibold uppercase tracking-wider text-subtle">Checks</h4>
          <ul className="m-0 flex list-none flex-col gap-1 p-0">
            {r.checks.map((c, i) => (
              <li key={i} className="flex items-start gap-2">
                <PassBadge passed={c.passed} />
                <span>
                  <span className="font-medium">{c.label}</span> <span className="text-muted">{c.detail}</span>
                </span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {r.judge ? (
        <div>
          <h4 className="mb-1 text-xs font-semibold uppercase tracking-wider text-subtle">Judge</h4>
          {r.judge.error ? (
            <p className="text-danger">The judge failed: {r.judge.error}</p>
          ) : (
            <p>
              <span className="font-semibold tabular-nums">{r.judge.score} / 5</span> <span className="text-muted">{r.judge.reason}</span>
            </p>
          )}
          {r.judge.injection_suspected ? (
            <Alert kind="warning" className="mt-2">
              The output looks like it tries to instruct the judge. The judge was told to ignore such text, but review this case by hand.
            </Alert>
          ) : null}
        </div>
      ) : null}
      {r.trace?.length ? (
        <details>
          <summary className="cursor-pointer text-xs font-semibold uppercase tracking-wider text-subtle">Tool trace ({r.trace.length})</summary>
          <ol className="mt-2 flex flex-col gap-2 pl-5">
            {r.trace.map((t, i) => (
              <li key={i}>
                <span className="font-medium">{t.type === "tool_call" ? `Called ${t.name}` : `${t.name} returned`}</span>
                <Pre className="mt-1 max-h-40">{t.type === "tool_call" ? JSON.stringify(t.args ?? {}, null, 2) : (t.content ?? "")}</Pre>
              </li>
            ))}
          </ol>
        </details>
      ) : null}
    </div>
  );
}

/* ------------------------------------------------------------------ run detail */

export function RunDetail({ runId, writable, otherRuns, onBack, onCompare, onDeleted, onChanged }: {
  runId: string;
  writable: boolean;
  /** Other runs in the workspace, for "compare with". */
  otherRuns: EvalRun[];
  onBack: () => void;
  onCompare: (baselineId: string) => void;
  onDeleted: () => void;
  onChanged: () => void;
}) {
  const [run, setRun] = useState<EvalRun | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [results, setResults] = useState<EvalResult[] | null>(null);
  const [resultsError, setResultsError] = useState<string | null>(null);
  const [onlyFailed, setOnlyFailed] = useState(false);
  const [tag, setTag] = useState("");
  const [cmpWith, setCmpWith] = useState("");
  const [confirm, setConfirm] = useState<"cancel" | "delete" | null>(null);

  const load = useCallback(async () => {
    try {
      setRun(await api<EvalRun>(`/evals/runs/${runId}`));
      setError(null);
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [runId]);

  const loadResults = useCallback(async () => {
    const p = new URLSearchParams();
    if (onlyFailed) p.set("only_failed", "true");
    if (tag) p.set("tag", tag);
    try {
      setResults(await api<EvalResult[]>(`/evals/runs/${runId}/results?${p}`));
      setResultsError(null);
    } catch (e) {
      setResultsError(errorMessage(e));
    }
  }, [runId, onlyFailed, tag]);

  useEffect(() => {
    void load();
  }, [load]);
  useEffect(() => {
    void loadResults();
  }, [loadResults]);

  const comparable = useMemo(() => otherRuns.filter((r) => run && r.id !== run.id && r.dataset_id === run.dataset_id && r.status === "succeeded"), [otherRuns, run]);
  useEffect(() => {
    if (!run) return;
    setCmpWith((v) => v || run.baseline_run_id || comparable[0]?.id || "");
  }, [run, comparable]);

  const finished = useCallback(() => {
    void load();
    void loadResults();
    onChanged();
  }, [load, loadResults, onChanged]);

  if (error && !run)
    return (
      <div className="card">
        <ErrorState title="Couldn't load this run" message={error} onRetry={() => void load()} />
      </div>
    );
  if (!run) return <div className="skeleton h-96" aria-hidden="true" />;

  const m = run.metrics;
  const active = isActiveJob(run.status);
  const tags = Object.keys(m.tags ?? {});
  const cmp = m.comparison;

  return (
    <div className="flex flex-col gap-4">
      <div>
        <button type="button" className="btn btn-ghost btn-sm -ml-2" onClick={onBack}>
          <IconArrowLeft size={14} />
          All runs
        </button>
      </div>
      <section className="card" aria-labelledby="run-title">
        <div className="flex flex-col gap-3 border-b border-border px-5 py-4 sm:flex-row sm:items-start sm:justify-between">
          <div className="min-w-0">
            <h2 id="run-title" className="text-base font-semibold">
              {run.name}
            </h2>
            <p className="mt-1 flex flex-wrap items-center gap-2 text-sm text-muted">
              <RunStatusBadge status={run.status} />
              <RegressionBadge regression={run.regression} />
              <span>{run.target_label}</span>
              <span aria-hidden="true">·</span>
              <span>{run.dataset_name ?? "Deleted dataset"}</span>
              <span aria-hidden="true">·</span>
              <span title={formatDateTime(run.created_at)}>{relativeTime(run.created_at)}</span>
            </p>
          </div>
          <div className="flex shrink-0 flex-wrap gap-1.5">
            <button type="button" className="btn btn-secondary btn-sm" onClick={() => finished()}>
              <IconRefresh size={14} />
              Refresh
            </button>
            {writable && active ? (
              <button type="button" className="btn btn-danger-ghost btn-sm" onClick={() => setConfirm("cancel")}>
                Cancel run
              </button>
            ) : null}
            {writable && !active ? (
              <button type="button" className="btn btn-danger-ghost btn-sm" onClick={() => setConfirm("delete")}>
                Delete
              </button>
            ) : null}
          </div>
        </div>

        <div className="flex flex-col gap-5 p-5">
          {active && run.job_id ? <LiveProgress run={run} onFinished={finished} /> : null}
          {run.error ? <Alert kind="danger" title="The run did not finish">{run.error}</Alert> : null}
          {run.status === "succeeded" || (m.cases ?? 0) > 0 ? <MetricsGrid m={m} /> : null}
          {m.judge?.injection_suspected ? (
            <Alert kind="warning">
              {m.judge.injection_suspected} output{m.judge.injection_suspected === 1 ? "" : "s"} contained text that looks like instructions to the judge. Review
              those cases by hand.
            </Alert>
          ) : null}

          {cmp ? (
            <div className={`rounded-lg border p-3 text-sm ${run.regression ? "border-danger bg-danger-soft" : "border-border"}`}>
              <p className="font-semibold">{run.regression ? "Regression against the baseline" : "Compared with the baseline"}</p>
              <p className="mt-1 text-muted">
                {cmp.newly_failing.length} newly failing · {cmp.newly_passing.length} newly passing · mean score{" "}
                {cmp.mean_score_delta >= 0 ? "+" : ""}
                {cmp.mean_score_delta.toFixed(3)} over {cmp.matched} matched cases
              </p>
              {cmp.baseline_run_id ? (
                <button type="button" className="btn btn-secondary btn-sm mt-2" onClick={() => onCompare(cmp.baseline_run_id as string)}>
                  Compare side by side
                </button>
              ) : null}
            </div>
          ) : null}

          {(m.checks && Object.keys(m.checks).length) || tags.length ? (
            <div className="grid gap-5 lg:grid-cols-2">
              <Breakdown title="By check" rows={Object.entries(m.checks ?? {}).map(([name, v]) => ({ name, passed: v.passed, total: v.total, rate: v.rate }))} />
              <Breakdown title="By tag" rows={Object.entries(m.tags ?? {}).map(([name, v]) => ({ name, passed: v.passed, total: v.cases, rate: v.pass_rate }))} />
            </div>
          ) : null}

          <details className="text-sm">
            <summary className="cursor-pointer font-semibold">Configuration</summary>
            <dl className="mt-2 grid grid-cols-[10rem_minmax(0,1fr)] gap-x-4 gap-y-1">
              <dt className="text-muted">Model</dt>
              <dd className="m-0">{run.config.served_model || run.config.llm_model || "—"}</dd>
              <dt className="text-muted">Prompt version</dt>
              <dd className="m-0 flex items-center gap-1">
                <code className="text-xs">{run.config.prompt_version || "—"}</code>
                {run.config.prompt_version ? <CopyButton text={String(run.config.prompt_version)} iconOnly className="icon-btn" label="Copy prompt version" /> : null}
              </dd>
              {run.config.agent_id ? (
                <>
                  <dt className="text-muted">Agent</dt>
                  <dd className="m-0">
                    {run.config.agent_name ?? run.target.agent}
                    {run.config.department ? ` (${run.config.department} department)` : ""} · version {run.config.agent_version ?? "—"}
                  </dd>
                </>
              ) : null}
              <dt className="text-muted">Tools</dt>
              <dd className="m-0">
                {run.config.tools?.length ? run.config.tools.join(", ") : "—"}
                {run.config.approval_tools?.length ? (
                  <span className="block text-xs text-muted">
                    Need approval, so denied during evaluations: {run.config.approval_tools.join(", ")}
                  </span>
                ) : null}
              </dd>
              {run.judge ? (
                <>
                  <dt className="text-muted">Judge</dt>
                  <dd className="m-0">
                    prompt <code className="text-xs">{run.config.judge_prompt_version ?? "—"}</code>, passes at {run.config.judge_pass_score ?? 4} / 5
                  </dd>
                </>
              ) : null}
            </dl>
          </details>

          {comparable.length ? (
            <div className="flex flex-wrap items-end gap-2">
              <div>
                <label htmlFor="cmp-with" className="label">
                  Compare with
                </label>
                <select id="cmp-with" className="select w-80 max-w-full" value={cmpWith} onChange={(e) => setCmpWith(e.target.value)}>
                  {comparable.map((r) => (
                    <option key={r.id} value={r.id}>
                      {r.name} · {pct(r.metrics.pass_rate)} · {formatDateTime(r.created_at)}
                    </option>
                  ))}
                </select>
              </div>
              <button type="button" className="btn btn-secondary" disabled={!cmpWith} onClick={() => onCompare(cmpWith)}>
                Compare
              </button>
            </div>
          ) : null}
        </div>
      </section>

      <section className="card" aria-labelledby="results-title">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border px-5 py-3">
          <h2 id="results-title" className="text-base font-semibold">
            Results
          </h2>
          <div className="flex flex-wrap items-center gap-3 text-sm">
            <label className="flex items-center gap-2">
              <input type="checkbox" className="h-4 w-4 accent-[var(--accent)]" checked={onlyFailed} onChange={(e) => setOnlyFailed(e.target.checked)} />
              Only failed
            </label>
            {tags.length ? (
              <>
                <label htmlFor="res-tag" className="sr-only">
                  Tag
                </label>
                <select id="res-tag" className="select w-40" value={tag} onChange={(e) => setTag(e.target.value)}>
                  <option value="">All tags</option>
                  {tags.map((t) => (
                    <option key={t} value={t}>
                      {t}
                    </option>
                  ))}
                </select>
              </>
            ) : null}
          </div>
        </div>
        {resultsError && !results ? (
          <ErrorState title="Couldn't load results" message={resultsError} onRetry={() => void loadResults()} />
        ) : !results ? (
          <div className="flex flex-col gap-2 p-4" aria-hidden="true">
            {Array.from({ length: 4 }, (_, i) => (
              <div key={i} className="skeleton h-10" />
            ))}
          </div>
        ) : results.length === 0 ? (
          <EmptyState title={active ? "No results yet" : onlyFailed || tag ? "Nothing matches" : "No results"}>
            {active ? "Results appear as each case finishes." : onlyFailed ? "Every case in this selection passed." : "This run produced no results."}
          </EmptyState>
        ) : (
          <ul className="m-0 list-none divide-y divide-border p-0">
            {results.map((r) => (
              <li key={r.id}>
                <details className="group">
                  <summary className="flex cursor-pointer items-start gap-3 px-5 py-3 hover:bg-surface-2">
                    <span className="w-8 shrink-0 tabular-nums text-muted">{r.seq + 1}</span>
                    <span className="shrink-0">
                      <PassBadge passed={r.passed} error={r.error} />
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className="line-clamp-2 break-words text-sm">{r.input}</span>
                      <span className="mt-0.5 flex flex-wrap gap-1">
                        {r.tags.map((t) => (
                          <span key={t} className="badge">
                            {t}
                          </span>
                        ))}
                      </span>
                    </span>
                    <span className="shrink-0 text-right text-xs tabular-nums text-muted">
                      score {r.score.toFixed(2)}
                      <br />
                      {seconds(r.latency_s)}
                    </span>
                  </summary>
                  <div className="px-5 pb-4 pl-16">
                    {r.expected ? (
                      <div className="mb-3">
                        <h4 className="mb-1 text-xs font-semibold uppercase tracking-wider text-subtle">Expected</h4>
                        <Pre>{r.expected}</Pre>
                      </div>
                    ) : null}
                    <ResultBody r={r} />
                  </div>
                </details>
              </li>
            ))}
          </ul>
        )}
      </section>

      <ConfirmDialog
        open={confirm !== null}
        onClose={() => setConfirm(null)}
        danger
        title={confirm === "cancel" ? "Cancel this run?" : "Delete this run?"}
        confirmLabel={confirm === "cancel" ? "Cancel run" : "Delete run"}
        onConfirm={async () => {
          if (confirm === "cancel") {
            await api(`/evals/runs/${run.id}/cancel`, { method: "POST" });
            void load();
            onChanged();
          } else {
            await api(`/evals/runs/${run.id}`, { method: "DELETE" });
            onDeleted();
          }
        }}
      >
        {confirm === "cancel"
          ? "The run stops after the case in progress. Results so far are kept."
          : "The run and all its results are removed. Runs that used it as their baseline keep their own results."}
      </ConfirmDialog>
    </div>
  );
}

/* ------------------------------------------------------------------ compare */

const CHANGE: Record<EvalCompare["rows"][number]["change"], { label: string; badge: string }> = {
  newly_failing: { label: "Newly failing", badge: "badge badge-danger" },
  newly_passing: { label: "Newly passing", badge: "badge badge-success" },
  same: { label: "Unchanged", badge: "badge" },
  only_a: { label: "Only in A", badge: "badge badge-info" },
  only_b: { label: "Only in B", badge: "badge badge-info" },
};

function Delta({ a, b, fmt, higherIsBetter = true }: { a: number; b: number; fmt: (v: number) => string; higherIsBetter?: boolean }) {
  const d = b - a;
  const good = higherIsBetter ? d > 0 : d < 0;
  const bad = higherIsBetter ? d < 0 : d > 0;
  return (
    <span className={good ? "text-success" : bad ? "text-danger" : "text-muted"}>
      {d === 0 ? "no change" : `${d > 0 ? "+" : "−"}${fmt(Math.abs(d))}`}
    </span>
  );
}

export function CompareView({ aId, bId, onBack, onOpenRun }: { aId: string; bId: string; onBack: () => void; onOpenRun: (id: string) => void }) {
  const [data, setData] = useState<EvalCompare | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [filter, setFilter] = useState<"changed" | "all">("changed");

  const load = useCallback(async () => {
    setError(null);
    try {
      setData(await api<EvalCompare>(`/evals/runs/${bId}/compare?other=${encodeURIComponent(aId)}`));
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [aId, bId]);
  useEffect(() => {
    void load();
  }, [load]);

  const back = (
    <div>
      <button type="button" className="btn btn-ghost btn-sm -ml-2" onClick={onBack}>
        <IconArrowLeft size={14} />
        Back to the run
      </button>
    </div>
  );
  if (error && !data)
    return (
      <div className="flex flex-col gap-4">
        {back}
        <div className="card">
          <ErrorState title="Couldn't compare these runs" message={error} onRetry={() => void load()} />
        </div>
      </div>
    );
  if (!data) return <div className="skeleton h-96" aria-hidden="true" />;

  const { a, b, metrics_a: ma, metrics_b: mb, comparison: c } = data;
  const rows = filter === "all" ? data.rows : data.rows.filter((r) => r.change !== "same");

  return (
    <div className="flex flex-col gap-4">
      {back}
      <section className="card" aria-labelledby="cmp-title">
        <div className="border-b border-border px-5 py-4">
          <h2 id="cmp-title" className="text-base font-semibold">
            Comparison
          </h2>
          <p className="mt-0.5 text-sm text-muted">
            {c.newly_failing.length ? (
              <span className="font-semibold text-danger">{c.newly_failing.length} newly failing</span>
            ) : (
              "No newly failing cases"
            )}{" "}
            · {c.newly_passing.length} newly passing · {c.matched} cases in both
          </p>
        </div>
        <div className="scroll-thin overflow-x-auto p-5">
          <table className="table min-w-[40rem]">
            <thead>
              <tr>
                <th scope="col">
                  <span className="sr-only">Metric</span>
                </th>
                <th scope="col">
                  A (baseline){" "}
                  <button type="button" className="cursor-pointer font-normal text-accent underline-offset-2 hover:underline" onClick={() => onOpenRun(a.id)}>
                    {a.name}
                  </button>
                </th>
                <th scope="col">
                  B{" "}
                  <button type="button" className="cursor-pointer font-normal text-accent underline-offset-2 hover:underline" onClick={() => onOpenRun(b.id)}>
                    {b.name}
                  </button>
                </th>
                <th scope="col">Change</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <th scope="row">Pass rate</th>
                <td className="tabular-nums">{pct(ma.pass_rate)}</td>
                <td className="tabular-nums">{pct(mb.pass_rate)}</td>
                <td className="tabular-nums">
                  <Delta a={ma.pass_rate} b={mb.pass_rate} fmt={(v) => `${(v * 100).toFixed(1)} pts`} />
                </td>
              </tr>
              <tr>
                <th scope="row">Mean score</th>
                <td className="tabular-nums">{ma.mean_score.toFixed(3)}</td>
                <td className="tabular-nums">{mb.mean_score.toFixed(3)}</td>
                <td className="tabular-nums">
                  <Delta a={ma.mean_score} b={mb.mean_score} fmt={(v) => v.toFixed(3)} />
                </td>
              </tr>
              <tr>
                <th scope="row">Latency p50</th>
                <td className="tabular-nums">{seconds(ma.latency_s.p50)}</td>
                <td className="tabular-nums">{seconds(mb.latency_s.p50)}</td>
                <td className="tabular-nums">
                  <Delta a={ma.latency_s.p50} b={mb.latency_s.p50} fmt={(v) => seconds(v)} higherIsBetter={false} />
                </td>
              </tr>
              <tr>
                <th scope="row">Target</th>
                <td>{a.target_label}</td>
                <td>{b.target_label}</td>
                <td className="text-muted">{a.config.prompt_version !== b.config.prompt_version ? "prompt changed" : "same prompt"}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <section className="card" aria-labelledby="cmp-cases">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border px-5 py-3">
          <h2 id="cmp-cases" className="text-base font-semibold">
            Cases
          </h2>
          <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" className="h-4 w-4 accent-[var(--accent)]" checked={filter === "changed"} onChange={(e) => setFilter(e.target.checked ? "changed" : "all")} />
            Only changed cases
          </label>
        </div>
        {rows.length === 0 ? (
          <EmptyState title="No changed cases">Every case has the same outcome in both runs.</EmptyState>
        ) : (
          <ul className="m-0 list-none divide-y divide-border p-0">
            {rows.map((r) => (
              <li key={r.case_id}>
                <details>
                  <summary className="flex cursor-pointer items-start gap-3 px-5 py-3 hover:bg-surface-2">
                    <span className="w-8 shrink-0 tabular-nums text-muted">{(r.seq ?? 0) + 1}</span>
                    <span className={`${CHANGE[r.change].badge} shrink-0`}>{CHANGE[r.change].label}</span>
                    <span className="line-clamp-2 min-w-0 flex-1 break-words text-sm">{r.input}</span>
                    <span className="shrink-0 text-xs tabular-nums text-muted">
                      {r.a ? r.a.score.toFixed(2) : "—"} → {r.b ? r.b.score.toFixed(2) : "—"}
                    </span>
                  </summary>
                  <div className="grid gap-4 px-5 pb-4 lg:grid-cols-2">
                    <div>
                      <h3 className="mb-2 text-sm font-semibold">A {r.a ? <PassBadge passed={r.a.passed} error={r.a.error} /> : null}</h3>
                      {r.a ? <ResultBody r={r.a} /> : <p className="text-sm text-muted">Not in this run.</p>}
                    </div>
                    <div>
                      <h3 className="mb-2 text-sm font-semibold">B {r.b ? <PassBadge passed={r.b.passed} error={r.b.error} /> : null}</h3>
                      {r.b ? <ResultBody r={r.b} /> : <p className="text-sm text-muted">Not in this run.</p>}
                    </div>
                  </div>
                </details>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
