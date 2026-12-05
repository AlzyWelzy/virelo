// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { ReactFlowProvider, useEdgesState, useNodesState } from "@xyflow/react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, errorMessage } from "@/lib/api";
import {
  isActiveRun,
  secondsBetween,
  TRIGGER_LABEL,
  type AutomationRun,
  type Graph,
  type NodeTypeSpec,
  type RunDetail,
  type StepStatus,
} from "@/lib/automation";
import { formatDateTime, formatDuration, relativeTime } from "@/lib/format";
import { IconArrowLeft, IconRefresh, IconStop } from "../icons";
import { Alert, EmptyState } from "../ui";
import { FlowCanvas, toFlow, type FlowEdge, type FlowNode } from "./FlowCanvas";
import { IconHistory, IconPlay } from "./icons";
import { ApprovalCard, JsonBlock, StatusBadge } from "./shared";

/* ------------------------------------------------------------------ read-only canvas of a run */

function RunCanvasInner({ graph, specs, statusById, onSelect }: {
  graph: Graph;
  specs: Map<string, NodeTypeSpec>;
  statusById: Map<string, StepStatus>;
  onSelect: (id: string | null) => void;
}) {
  const initial = useMemo(() => toFlow(graph, specs), [graph, specs]);
  const [nodes, setNodes, onNodesChange] = useNodesState<FlowNode>(initial.nodes);
  const [edges, setEdges, onEdgesChange] = useEdgesState<FlowEdge>(initial.edges);
  useEffect(() => {
    setNodes(initial.nodes);
    setEdges(initial.edges);
  }, [initial, setNodes, setEdges]);
  const none = useMemo(() => new Map<string, number>(), []);
  return (
    <FlowCanvas
      nodes={nodes}
      edges={edges}
      setNodes={setNodes}
      setEdges={setEdges}
      onNodesChange={onNodesChange}
      onEdgesChange={onEdgesChange}
      specs={specs}
      readOnly
      statusById={statusById}
      problemsById={none}
      onSelect={onSelect}
    />
  );
}

export function RunCanvas(props: {
  graph: Graph;
  specs: Map<string, NodeTypeSpec>;
  statusById: Map<string, StepStatus>;
  onSelect: (id: string | null) => void;
}) {
  return (
    <ReactFlowProvider>
      <RunCanvasInner {...props} />
    </ReactFlowProvider>
  );
}

/* ------------------------------------------------------------------ run detail */

export function RunDetailView({ detail, error, writable, manage = false, focusNode, onBack, onRerun, labels }: {
  detail: RunDetail | null;
  error: string | null;
  writable: boolean;
  manage?: boolean;
  focusNode: string | null;
  onBack: () => void;
  onRerun: (run: AutomationRun) => void;
  labels: Map<string, string>;
}) {
  const [busy, setBusy] = useState<"cancel" | "rerun" | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [, setTick] = useState(0);
  const refs = useRef(new Map<string, HTMLDetailsElement>());

  const active = detail ? isActiveRun(detail.run.status) : false;
  useEffect(() => {
    if (!active) return;
    const t = setInterval(() => setTick((x) => x + 1), 1000);
    return () => clearInterval(t);
  }, [active]);

  useEffect(() => {
    if (!focusNode) return;
    const el = refs.current.get(focusNode);
    if (el) {
      el.open = true;
      el.scrollIntoView({ block: "nearest", behavior: "smooth" });
    }
  }, [focusNode]);

  const cancel = async () => {
    if (!detail) return;
    setBusy("cancel");
    setActionError(null);
    try {
      await api(`/automation-runs/${detail.run.id}/cancel`, { method: "POST" });
    } catch (e) {
      setActionError(errorMessage(e));
    } finally {
      setBusy(null);
    }
  };
  const rerun = async () => {
    if (!detail) return;
    setBusy("rerun");
    setActionError(null);
    try {
      onRerun(await api<AutomationRun>(`/automation-runs/${detail.run.id}/rerun`, { method: "POST" }));
    } catch (e) {
      setActionError(errorMessage(e));
    } finally {
      setBusy(null);
    }
  };

  const run = detail?.run;
  const pending = detail?.approvals.filter((a) => a.status === "pending") ?? [];

  return (
    <div className="flex flex-col gap-3">
      <button type="button" className="btn btn-ghost btn-sm self-start" onClick={onBack}>
        <IconArrowLeft size={14} /> All runs
      </button>
      {error ? <Alert kind="danger">{error}</Alert> : null}
      {!run ? (
        error ? null : <div className="skeleton h-40" role="status" aria-label="Loading run" />
      ) : (
        <>
          <div className="rounded-xl border border-border p-3">
            <div className="flex flex-wrap items-center gap-2">
              <StatusBadge status={run.status} />
              <span className="text-sm font-semibold">{TRIGGER_LABEL[run.trigger] ?? run.trigger}</span>
              <span className="text-xs text-muted">version {run.version}</span>
              {active ? <span className="pulse-dot" aria-hidden="true" /> : null}
            </div>
            <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-xs">
              <dt className="text-muted">Started</dt>
              <dd>{formatDateTime(run.started_at ?? run.created_at)}</dd>
              <dt className="text-muted">Duration</dt>
              <dd>{formatDuration(secondsBetween(run.started_at, run.finished_at))}</dd>
              <dt className="text-muted">Run id</dt>
              <dd className="truncate font-mono" title={run.id}>
                {run.id}
              </dd>
            </dl>
            {run.error ? (
              <Alert kind={run.status === "cancelled" ? "warning" : "danger"} className="mt-2">
                {run.error}
              </Alert>
            ) : null}
            {actionError ? (
              <Alert kind="danger" className="mt-2">
                {actionError}
              </Alert>
            ) : null}
            {writable ? (
              <div className="mt-3 flex flex-wrap gap-2">
                {active ? (
                  <button type="button" className="btn btn-secondary btn-sm" onClick={cancel} disabled={busy !== null}>
                    {busy === "cancel" ? <span className="spinner" aria-hidden="true" /> : <IconStop size={14} />} Cancel run
                  </button>
                ) : (
                  <button type="button" className="btn btn-secondary btn-sm" onClick={rerun} disabled={busy !== null} title="Run the same version again with the same input">
                    {busy === "rerun" ? <span className="spinner" aria-hidden="true" /> : <IconPlay size={14} />} Re-run
                  </button>
                )}
              </div>
            ) : null}
          </div>

          {pending.map((a) => (
            <ApprovalCard key={a.id} approval={a} writable={writable} manage={manage} onDecided={() => {}} />
          ))}

          <details className="rounded-lg border border-border p-2.5">
            <summary className="cursor-pointer text-sm font-semibold">Trigger input</summary>
            <div className="mt-2">
              <JsonBlock value={run.trigger_payload} />
            </div>
          </details>

          <h3 className="mt-1 text-[0.7rem] font-semibold uppercase tracking-wider text-subtle">Steps</h3>
          <ol className="flex flex-col gap-1.5">
            {detail!.steps.map((st) => {
              const hasData = Object.keys(st.input ?? {}).length > 0 || Object.keys(st.output ?? {}).length > 0;
              return (
                <li key={st.node_id}>
                  <details
                    ref={(el) => {
                      if (el) refs.current.set(st.node_id, el);
                      else refs.current.delete(st.node_id);
                    }}
                    className={`rounded-lg border p-2.5 ${focusNode === st.node_id ? "border-accent" : "border-border"}`}
                  >
                    <summary className="flex cursor-pointer list-none flex-wrap items-center gap-2 text-sm">
                      <span className="min-w-0 flex-1 truncate font-semibold" title={st.node_id}>
                        {labels.get(st.node_id) || st.node_id}
                      </span>
                      {st.branch ? <span className="badge">→ {st.branch}</span> : null}
                      <StatusBadge status={st.status} />
                    </summary>
                    <div className="mt-2 flex flex-col gap-2 text-xs">
                      <div className="text-muted">
                        <span className="font-mono">{st.node_id}</span> · {st.node_type}
                        {st.attempts > 1 ? ` · ${st.attempts} attempts` : ""}
                        {st.started_at ? ` · ${formatDuration(secondsBetween(st.started_at, st.finished_at))}` : ""}
                      </div>
                      {st.error ? <Alert kind="danger">{st.error}</Alert> : null}
                      {Object.keys(st.input ?? {}).length ? <JsonBlock label="Input" value={st.input} /> : null}
                      {Object.keys(st.output ?? {}).length ? <JsonBlock label="Output" value={st.output} /> : null}
                      {!hasData && !st.error ? <p className="text-muted">No data recorded.</p> : null}
                    </div>
                  </details>
                </li>
              );
            })}
          </ol>
        </>
      )}
    </div>
  );
}

/* ------------------------------------------------------------------ history */

export function RunHistory({ automationId, refreshKey, currentRunId, onOpen }: {
  automationId: string;
  refreshKey: number;
  currentRunId: string | null;
  onOpen: (id: string) => void;
}) {
  const [runs, setRuns] = useState<AutomationRun[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setRuns(await api<AutomationRun[]>(`/automations/${automationId}/runs?limit=50`));
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setLoading(false);
    }
  }, [automationId]);

  useEffect(() => {
    load();
  }, [load, refreshKey]);

  // Keep the list fresh while something is still running.
  const anyActive = runs?.some((r) => isActiveRun(r.status)) ?? false;
  useEffect(() => {
    if (!anyActive) return;
    const t = setInterval(load, 5000);
    return () => clearInterval(t);
  }, [anyActive, load]);

  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-center justify-between">
        <h3 className="text-[0.7rem] font-semibold uppercase tracking-wider text-subtle">Recent runs</h3>
        <button type="button" className="icon-btn" onClick={load} aria-label="Refresh runs" disabled={loading}>
          {loading ? <span className="spinner" aria-hidden="true" /> : <IconRefresh size={15} />}
        </button>
      </div>
      {error ? <Alert kind="danger">{error}</Alert> : null}
      {runs === null ? (
        error ? null : <div className="skeleton h-32" role="status" aria-label="Loading runs" />
      ) : runs.length === 0 ? (
        <EmptyState icon={<IconHistory size={20} />} title="No runs yet" className="py-6">
          Use Test run to try the workflow.
        </EmptyState>
      ) : (
        <ul className="flex flex-col gap-1">
          {runs.map((r) => (
            <li key={r.id}>
              <button
                type="button"
                onClick={() => onOpen(r.id)}
                aria-current={r.id === currentRunId ? "true" : undefined}
                className={`flex w-full cursor-pointer flex-col gap-0.5 rounded-lg border px-2.5 py-2 text-left text-sm ${
                  r.id === currentRunId ? "border-accent bg-accent-soft/40" : "border-border bg-surface hover:bg-surface-2"
                }`}
              >
                <span className="flex items-center gap-2">
                  <StatusBadge status={r.status} />
                  <span className="font-medium">{TRIGGER_LABEL[r.trigger] ?? r.trigger}</span>
                  <span className="flex-1" />
                  <span className="text-xs text-muted" title={formatDateTime(r.created_at)}>
                    {relativeTime(r.created_at)}
                  </span>
                </span>
                <span className="text-xs text-muted">
                  v{r.version}
                  {r.started_at ? ` · ${formatDuration(secondsBetween(r.started_at, r.finished_at))}` : ""}
                </span>
                {r.error ? <span className="line-clamp-2 text-xs text-danger">{r.error}</span> : null}
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
