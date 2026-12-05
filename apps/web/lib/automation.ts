// SPDX-License-Identifier: AGPL-3.0-or-later
// Types and helpers for workflow automations (backend: api/routers/automations.py).

import { useEffect, useRef, useState } from "react";
import { api, ApiError } from "./api";

/* ------------------------------------------------------------------ graph */

export type GraphNode = {
  id: string;
  type: string;
  label?: string;
  config: Record<string, unknown>;
  position?: { x: number; y: number };
  retries?: number | null;
  timeout_s?: number | null;
  continue_on_error?: boolean;
  for_each?: string;
};

export type GraphEdge = { id: string; source: string; target: string; branch?: string | null };
export type Graph = { nodes: GraphNode[]; edges: GraphEdge[] };

export type Problem = { node_id: string | null; edge_id: string | null; field: string | null; message: string };

/* ------------------------------------------------------------------ catalogue */

export type JsonSchemaProp = {
  type?: string;
  title?: string;
  description?: string;
  default?: unknown;
  enum?: string[];
  anyOf?: JsonSchemaProp[];
  items?: JsonSchemaProp;
  minLength?: number;
  maxLength?: number;
  minimum?: number;
  maximum?: number;
  exclusiveMinimum?: number;
  minItems?: number;
  maxItems?: number;
  additionalProperties?: boolean | JsonSchemaProp;
};

export type NodeCategory = "trigger" | "ai" | "data" | "logic" | "action" | "flow";

export type NodeTypeSpec = {
  type: string;
  label: string;
  category: NodeCategory;
  about: string;
  schema: { properties?: Record<string, JsonSchemaProp>; required?: string[] };
  defaults: Record<string, unknown>;
  template_fields: string[];
  expression_fields: string[];
  branches: string[];
  default_timeout_s: number;
  default_retries: number;
  for_each: boolean;
};

export type AgentOption = { name: string; title: string; about: string };
export type JobKindOption = { kind: string; about: string; input_schema: { properties?: Record<string, JsonSchemaProp>; required?: string[] } };

export type Catalogue = {
  node_types: NodeTypeSpec[];
  agents: AgentOption[];
  job_kinds: JobKindOption[];
  limits: Record<string, number>;
};

export type TemplateSummary = { id: string; name: string; description: string; graph: Graph };

export const CATEGORY_LABELS: Record<NodeCategory, string> = {
  trigger: "Triggers",
  ai: "AI",
  data: "Data",
  logic: "Logic",
  action: "Actions",
  flow: "Flow control",
};

export const isTrigger = (type: string) => type.startsWith("trigger.");

/* ------------------------------------------------------------------ definitions */

export type RunStatus = "queued" | "running" | "waiting" | "succeeded" | "failed" | "cancelled";
export type StepStatus = "pending" | "running" | "waiting" | "succeeded" | "failed" | "skipped" | "cancelled";

export const ACTIVE_RUN: RunStatus[] = ["queued", "running", "waiting"];
export const isActiveRun = (s: string) => (ACTIVE_RUN as string[]).includes(s);

export type AutomationRun = {
  id: string;
  automation_id: string;
  workspace_id: string;
  version: number;
  status: RunStatus;
  trigger: string;
  trigger_node_id: string;
  trigger_payload: Record<string, unknown>;
  actor_id: string | null;
  rerun_of: string | null;
  error: string | null;
  created_at: string | null;
  started_at: string | null;
  finished_at: string | null;
};

export type Automation = {
  id: string;
  workspace_id: string;
  name: string;
  description: string;
  version: number;
  enabled: boolean;
  run_as: string | null;
  run_as_email?: string | null;
  webhook: { configured: boolean; hint: string | null };
  schedule_error: string | null;
  created_at: string | null;
  updated_at: string | null;
  last_run: AutomationRun | null;
  // list view
  valid?: boolean;
  // detail view
  graph?: Graph;
  problems?: Problem[];
  triggers?: { manual?: boolean; schedule: { cron: string; timezone: string } | boolean | null; webhook: boolean };
  next_runs?: string[];
  // only right after the secret URL was created
  webhook_url?: string;
  webhook_token?: string;
};

export type AutomationStep = {
  node_id: string;
  node_type: string;
  status: StepStatus;
  attempts: number;
  branch: string | null;
  input: Record<string, unknown>;
  output: Record<string, unknown>;
  error: string | null;
  started_at: string | null;
  finished_at: string | null;
};

export type AutomationApproval = {
  id: string;
  run_id: string;
  automation_id: string;
  automation_name: string | null;
  workspace_id: string;
  node_id: string;
  status: "pending" | "approved" | "rejected" | "expired" | "cancelled";
  title: string;
  message: string;
  /** "high": the step leads to an HTTP request; only workspace owners and admins decide it. */
  risk?: "low" | "high";
  decided_by: string | null;
  decided_at: string | null;
  comment: string | null;
  expires_at: string | null;
  created_at: string | null;
};

export type RunDetail = {
  run: AutomationRun;
  steps: AutomationStep[];
  approvals: AutomationApproval[];
  graph?: Graph;
};

export type AutomationVersion = { version: number; note: string; created_at: string | null; created_by: string | null };
export type AutomationSecret = { name: string; allowed_hosts: string[]; created_at: string | null; updated_at: string | null };

export type WebhookToken = { webhook_token: string; webhook_url: string; hint: string };

/* ------------------------------------------------------------------ presentation */

export const RUN_STATUS_LABEL: Record<string, string> = {
  queued: "Queued",
  running: "Running",
  waiting: "Waiting",
  succeeded: "Succeeded",
  failed: "Failed",
  cancelled: "Cancelled",
  pending: "Pending",
  skipped: "Skipped",
  approved: "Approved",
  rejected: "Rejected",
  expired: "Expired",
};

export function statusBadgeClass(status: string): string {
  switch (status) {
    case "succeeded":
      return "badge badge-success";
    case "failed":
      return "badge badge-danger";
    case "running":
    case "queued":
      return "badge badge-info";
    case "waiting":
    case "pending":
      return "badge badge-warning";
    case "approved":
      return "badge badge-success";
    case "rejected":
    case "expired":
      return "badge badge-danger";
    default:
      return "badge";
  }
}

export const TRIGGER_LABEL: Record<string, string> = {
  manual: "Manual",
  test: "Test run",
  schedule: "Schedule",
  webhook: "Webhook",
  rerun: "Re-run",
};

/** Seconds between two ISO timestamps (the end defaults to now), or null. */
export function secondsBetween(start: string | null | undefined, end?: string | null): number | null {
  if (!start) return null;
  const a = new Date(start).getTime();
  const b = end ? new Date(end).getTime() : Date.now();
  if (Number.isNaN(a) || Number.isNaN(b)) return null;
  return Math.max(0, (b - a) / 1000);
}

export const NODE_ID_RE = /^[a-z][a-z0-9_]{0,39}$/;
export const SECRET_NAME_RE = /^[A-Z][A-Z0-9_]{0,63}$/;

/** A new graph: just a manual trigger. */
export function blankGraph(): Graph {
  return { nodes: [{ id: "manual", type: "trigger.manual", label: "", config: { sample_input: {} }, position: { x: 0, y: 0 } }], edges: [] };
}

/* ------------------------------------------------------------------ catalogue cache */

let catalogueCache: Promise<Catalogue> | null = null;

export function loadCatalogue(): Promise<Catalogue> {
  if (!catalogueCache) {
    catalogueCache = api<Catalogue>("/automation/node-types").catch((e) => {
      catalogueCache = null;
      throw e;
    });
  }
  return catalogueCache;
}

/** A node id derived from the type, unique within the graph: "transform", "transform_2", ... */
export function newNodeId(type: string, taken: Set<string>): string {
  const base = (type.split(".").pop() || "node").replace(/[^a-z0-9_]/g, "_").slice(0, 30) || "node";
  if (!taken.has(base)) return base;
  for (let i = 2; ; i++) {
    const id = `${base}_${i}`;
    if (!taken.has(id)) return id;
  }
}

/** Ids of the nodes that run before `nodeId` (its ancestors), for the "available data" hints. */
export function upstreamOf(graph: Graph, nodeId: string): string[] {
  const seen = new Set<string>();
  const stack = [nodeId];
  while (stack.length) {
    const cur = stack.pop()!;
    for (const e of graph.edges) {
      if (e.target === cur && !seen.has(e.source)) {
        seen.add(e.source);
        stack.push(e.source);
      }
    }
  }
  return graph.nodes.filter((n) => seen.has(n.id)).map((n) => n.id);
}

/* ------------------------------------------------------------------ live run status */

const POLL_MS = 2000;

/**
 * Follow a run with Server-Sent Events (polling as the fallback). Returns the latest detail, or null until the
 * first one arrives. The server ends the stream when the run finishes; the EventSource is closed then so it does
 * not reconnect.
 */
export function useRunStream(runId: string | null): { detail: RunDetail | null; error: string | null } {
  const [detail, setDetail] = useState<RunDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const current = useRef<string | null>(null);

  useEffect(() => {
    current.current = runId;
    setDetail(null);
    setError(null);
    if (!runId) return;
    let stopped = false;
    let es: EventSource | null = null;
    let timer: ReturnType<typeof setTimeout> | null = null;
    const stop = () => {
      stopped = true;
      es?.close();
      es = null;
      if (timer) clearTimeout(timer);
    };
    const handle = (d: RunDetail) => {
      if (stopped || current.current !== runId) return;
      setDetail(d);
      if (!isActiveRun(d.run.status)) stop();
    };
    const poll = async () => {
      if (stopped) return;
      try {
        handle(await api<RunDetail>(`/automation-runs/${runId}`));
        setError(null);
      } catch (e) {
        if (e instanceof ApiError && e.status === 404) {
          setError("This run no longer exists.");
          stop();
          return;
        }
      }
      if (!stopped) timer = setTimeout(poll, POLL_MS);
    };
    // Load once right away (the stream omits the graph), then follow changes.
    api<RunDetail>(`/automation-runs/${runId}`)
      .then((d) => {
        handle(d);
        if (stopped) return;
        if (typeof EventSource === "undefined") {
          timer = setTimeout(poll, POLL_MS);
          return;
        }
        let errors = 0;
        const source = new EventSource(`/api/automation-runs/${runId}/events`);
        es = source;
        source.onmessage = (ev: MessageEvent<string>) => {
          errors = 0;
          try {
            const next = JSON.parse(ev.data) as RunDetail;
            setDetail((prev) => (prev ? { ...next, graph: prev.graph } : next));
            if (!isActiveRun(next.run.status)) stop();
          } catch {
            /* ignore malformed frames */
          }
        };
        source.onerror = () => {
          if (stopped) return;
          errors += 1;
          if (source.readyState === EventSource.CLOSED || errors >= 3) {
            source.close();
            es = null;
            poll();
          }
        };
      })
      .catch((e) => {
        if (!stopped) setError(e instanceof Error ? e.message : "Couldn't load the run.");
      });
    return stop;
  }, [runId]);

  return { detail, error };
}
