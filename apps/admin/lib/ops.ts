// SPDX-License-Identifier: AGPL-3.0-or-later
// Response shapes of /api/admin/ops (see backend/src/virelo/api/routers/ops.py).

export type ComponentStatus = "ok" | "warning" | "critical" | "unknown";
export type Severity = "warning" | "critical";

export type Admission = {
  paused: boolean;
  source?: "disk" | "admin";
  reason?: string;
  since?: string;
  by?: string | null;
  disk_pct?: number;
};

export type OpsSummary = {
  open_incidents: { warning: number; critical: number };
  unacknowledged_critical: number;
  escalated: number;
  components: Partial<Record<ComponentStatus, number>>;
  last_check_at: string | null;
  monitor_stale: boolean;
  admission: Admission;
  maintenance_active: boolean;
};

export type OpsComponent = {
  component: string;
  category: string;
  status: ComponentStatus;
  summary: string;
  value: number | null;
  service: string;
  details: Record<string, unknown>;
  checked_at: string | null;
  changed_at: string | null;
};

export type StatusChange = {
  component: string;
  category: string;
  at: string;
  old_status: string;
  new_status: ComponentStatus;
  summary: string;
};

export type Analysis = {
  summary?: string;
  likely_cause?: string;
  suggested_fix?: string;
  confidence?: "low" | "medium" | "high";
  model?: string;
  generated_at?: string;
  seconds?: number;
  error?: string;
};

export type Incident = {
  id: string;
  component: string;
  category: string;
  service: string;
  title: string;
  severity: Severity;
  status: "open" | "resolved";
  summary: string;
  details: Record<string, unknown>;
  opened_at: string;
  updated_at: string;
  last_seen_at: string;
  resolved_at: string | null;
  resolution: "" | "auto" | "admin";
  acknowledged_at: string | null;
  restart_attempts: number;
  escalated: boolean;
  in_maintenance: boolean;
  observation_count: number;
  analysis: Analysis;
};

export type IncidentEvent = {
  id: number;
  at: string;
  kind: "opened" | "observation" | "escalated" | "action" | "alert" | "analysis" | "note" | "resolved";
  message: string;
  data: Record<string, unknown>;
  by_admin: boolean;
};

export type OpsAction = {
  id: string;
  at: string;
  action: string;
  service: string;
  requested_by: string;
  automatic: boolean;
  incident_id: string | null;
  reason: string;
  result: string;
  message: string;
};

export type IncidentDetail = Incident & { events: IncidentEvent[]; actions: OpsAction[] };

export type MaintenanceWindow = {
  id: string;
  starts_at: string;
  ends_at: string;
  reason: string;
  components: string[];
  suppress_restarts: boolean;
  suppress_alerts: boolean;
  active: boolean;
};

export type AlertWebhook = {
  enabled: boolean;
  format: "json" | "chat";
  url_set: boolean;
  url_hint: string;
  signing_secret_set: boolean;
  updated_at: string | null;
  signing_secret?: string;
};

/** Services holding data: the API asks for explicit confirmation before restarting them. */
export const PROTECTED_SERVICES = new Set(["postgres", "seaweedfs", "valkey", "temporal"]);

export const CATEGORY_LABELS: Record<string, string> = {
  service: "Containers",
  endpoint: "Health endpoints",
  resource: "Disk and database",
  gpu: "GPUs",
  queue: "Task queues",
  jobs: "Jobs and runs",
  email: "Email",
  backup: "Backups",
  alert: "Prometheus alerts",
  ops: "Operations",
};
