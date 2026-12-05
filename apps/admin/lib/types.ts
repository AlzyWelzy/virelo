// SPDX-License-Identifier: AGPL-3.0-or-later
// Response shapes of the /api/admin endpoints (see backend/src/virelo/api/routers/admin.py).

export type UserStatus = "pending_verification" | "pending_approval" | "active" | "suspended" | "rejected";

export type Me = {
  user: {
    id: string;
    email: string;
    name: string;
    status: UserStatus;
    is_superadmin: boolean;
    totp_enabled: boolean;
    created_at: string | null;
  };
  mfa_verified: boolean;
  /** Enrolled second factors; a passkey satisfies the administrator MFA requirement. */
  mfa_methods?: ("totp" | "passkey")[];
  workspaces: { id: string; name: string; role: string }[];
};

export const hasMfa = (m: Me) => m.user.totp_enabled || (m.mfa_methods ?? []).includes("passkey");

export type Overview = {
  users: Partial<Record<UserStatus, number>>;
  workspaces: number;
  conversations: number;
  runs_24h: Partial<Record<RunStatus, number>>;
  tokens_24h: { input: number; output: number };
  avg_run_seconds_24h: number | null;
  email_problems: number;
  public_url: string;
};

export type Gpu = {
  index: string;
  name?: string;
  uuid?: string;
  util?: number;
  mem_used_mib?: number;
  mem_free_mib?: number;
  temp_c?: number;
  power_w?: number;
};

export type Service = { name: string; ok: boolean; latency_ms: number | null; detail: string };

export type Quotas = { max_concurrent_runs?: number; daily_tokens?: number; max_workspaces?: number } & Record<string, number | undefined>;

export type AdminUser = {
  id: string;
  email: string;
  name: string;
  status: UserStatus;
  is_superadmin: boolean;
  totp_enabled: boolean;
  created_at: string | null;
  signup_note: string;
  quotas: Quotas;
  email_verified: boolean;
  last_login_at: string | null;
};

export type UserAction = "approve" | "reject" | "suspend" | "reactivate" | "make-admin" | "revoke-admin" | "reset-mfa";

export type RunStatus = "queued" | "running" | "succeeded" | "failed" | "cancelled";

export type Usage = { input_tokens?: number; output_tokens?: number; requests?: number; tool_calls?: number };

export type AdminRun = {
  id: string;
  kind: string;
  status: RunStatus;
  user: string | null;
  model: string;
  usage: Usage;
  error: string;
  created_at: string;
  duration_s: number | null;
  workflow_id: string | null;
};

export type AuditEntry = {
  id: number;
  at: string;
  actor: string | null;
  action: string;
  target_type: string | null;
  target_id: string | null;
  ip: string | null;
  details: Record<string, unknown> | null;
};

export type EmailProvider = "" | "smtp" | "ses_smtp" | "resend" | "brevo";
export type EmailSecurity = "starttls" | "ssl" | "none";

export type EmailSettings = {
  provider?: EmailProvider;
  from_address?: string;
  from_name?: string;
  host?: string;
  port?: number;
  security?: EmailSecurity;
  username?: string;
  password_set: boolean;
  api_key_set: boolean;
};

export type OutboxItem = {
  id: string;
  to: string;
  subject: string;
  /** null once an email provider is configured: bodies carry sign-in, verification and reset links. */
  body: string | null;
  body_hidden: boolean;
  status: "queued" | "sent" | "failed" | "not_configured" | string;
  provider: string | null;
  error: string | null;
  attempts: number;
  created_at: string;
  sent_at: string | null;
};

export type SignupMode = "approval" | "open" | "invite";

/* ------------------------------------------------------------------ sign-in providers (routers/admin_identity.py) */

export type IdentityProviderKind = "oidc" | "google" | "microsoft" | "github";

export type IdentityProvider = {
  id: string;
  slug: string;
  kind: IdentityProviderKind;
  display_name: string;
  enabled: boolean;
  /** Enabled and fully configured: shown on the sign-in page. */
  usable: boolean;
  client_id: string;
  /** The secret itself is never returned. */
  client_secret_set: boolean;
  issuer: string;
  tenant: string;
  scopes: string;
  default_scopes: string;
  allowed_domains: string[];
  /** Addresses count as verified without an email_verified claim. Only generic OIDC or single-tenant Microsoft. */
  trust_email: boolean;
  /** A verified address signs in to (and connects to) an existing non-administrator account with that address. */
  match_by_email: boolean;
  /** Register this callback URL with the provider. */
  redirect_uri: string;
  linked_users: number;
  created_at: string | null;
  updated_at: string | null;
};

/* ------------------------------------------------------------------ models and capacity (admin_models.py, admin_ops.py) */

export type ModelStatus = "available" | "queued" | "downloading" | "installed" | "failed";

export type BenchmarkRecord = {
  task: string;
  measured_at: string;
  job_id: string;
  served: string;
  gpu: number | null;
  results: Record<string, unknown>;
};

export type AdminModel = {
  id: string;
  task: string;
  repo: string;
  revision: string;
  backend: string;
  license: string;
  commercial_use: boolean;
  size_gb: number;
  vram_gb: number;
  gpu: number | null;
  status: ModelStatus;
  default_for_task: boolean;
  notes: string;
  benchmark: { latest?: BenchmarkRecord; history?: BenchmarkRecord[] } & Record<string, unknown>;
  error: string;
  updated_at: string | null;
};

export type CapacityGpu = {
  index: number | string;
  name?: string;
  memory_used_mb?: number;
  memory_free_mb?: number;
  utilization_pct?: number;
  temperature_c?: number;
  power_w?: number;
};

export type QueueInfo = {
  concurrency: number;
  resource: string;
  about: string;
  queued: number;
  running: number;
  /** Seconds the oldest queued job has waited (null when nothing is queued). */
  oldest_queued_s: number | null;
  kinds: string[];
  /** GPU queues have no backing service on CPU-only installations. */
  available: boolean;
};

export type Capacity = {
  gpu_mode: boolean;
  gpus: CapacityGpu[];
  gpu_metrics_available: boolean;
  disk: { models_free_gb: number; models_total_gb: number };
  queues: Record<string, QueueInfo>;
  installed_models: { id: string; task: string; gpu: number | null; vram_gb: number }[];
};

export type ServiceProbe = {
  service: "llm" | "embed" | "rerank" | "comfyui" | "speech";
  name: string;
  ok: boolean;
  /** False for the GPU services (ComfyUI, speech) on CPU-only installations. */
  expected: boolean;
  latency_ms: number | null;
  detail: string;
  served?: string[];
  devices?: { name: string; vram_total_mb: number; vram_free_mb: number }[];
  models?: Record<string, boolean>;
};

export type CapacityServices = { gpu_mode: boolean; services: ServiceProbe[] };

export type ObservedUsage = {
  kind: string;
  unit: string;
  events: number;
  quantity: number;
  gpu_seconds: number;
  gpu_seconds_per_unit: number | null;
};

export type JobTimings = {
  jobs: number;
  succeeded: number;
  failed: number;
  median_run_s: number | null;
  p95_run_s: number | null;
  mean_wait_s: number | null;
};

export type ModelRuntime = {
  service: string;
  kinds: string[];
  queues: string[];
  available: boolean;
  observed: ObservedUsage[];
  job_timings: Record<string, JobTimings>;
};

export type ModelsRuntime = { days: number; since: string; models: Record<string, ModelRuntime> };

export type StorageInfo = { total_bytes: number; assets: number; by_kind: Record<string, { assets: number; bytes: number }> };

/* ------------------------------------------------------------------ jobs */

export type JobStatus = RunStatus;

export type AdminJob = {
  id: string;
  workspace_id: string;
  kind: string;
  status: JobStatus;
  priority: number;
  queue: string;
  input: Record<string, unknown> | null;
  output: ({ note?: string } & Record<string, unknown>) | null;
  progress: number;
  error: string;
  created_by: string | null;
  created_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  user_email: string | null;
  workspace_name: string | null;
  workflow_id: string;
  usage: Record<string, unknown> | null;
  wait_s: number | null;
  run_s: number | null;
};

export type JobList = {
  items: AdminJob[];
  total: number;
  counts: Partial<Record<JobStatus, number>>;
  kinds: string[];
  queues: string[];
  kind_info: { kind: string; queue: string; about: string; available: boolean }[];
};

/* ------------------------------------------------------------------ usage (for local quotas, not billing) */

export type UsageGroup = "user" | "workspace";

export type UsageEntity = {
  id: string | null;
  label: string;
  name: string;
  usage: Record<string, { quantity: number; unit: string }>;
  gpu_seconds: number;
  storage_bytes: number;
  assets: number;
};

export type UsageReport = {
  note: string;
  group: UsageGroup;
  days: number;
  since: string;
  entity: string | null;
  kinds: { kind: string; unit: string }[];
  series: { day: string; kind: string; unit: string; quantity: number; gpu_seconds: number; events: number }[];
  storage_added: { day: string; bytes: number }[];
  jobs: { day: string; queue: string; count: number; run_seconds: number; mean_wait_seconds: number }[];
  entities: UsageEntity[];
  storage_total_bytes: number;
  models: { model: string; kind: string; unit: string; events: number; quantity: number; gpu_seconds: number }[];
};

/* ------------------------------------------------------------------ quotas */

export type QuotaKey =
  | "max_concurrent_runs"
  | "daily_tokens"
  | "max_workspaces"
  | "max_storage_gb"
  | "max_concurrent_jobs"
  | "images_per_day"
  | "video_seconds_per_day"
  | "speech_seconds_per_day"
  | "documents_per_day"
  | "renders_per_day";

export type QuotaValues = Partial<Record<QuotaKey, number | null>>;

export type QuotaDefaults = { builtin: QuotaValues; installation: QuotaValues; effective: QuotaValues };

export type QuotaUser = {
  id: string;
  email: string;
  name: string;
  status: UserStatus;
  quotas: QuotaValues;
  effective: QuotaValues;
  used: { storage_gb: number; active_jobs: number; active_runs: number; tokens_24h: number; owned_workspaces: number };
};
