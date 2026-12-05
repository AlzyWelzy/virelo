// SPDX-License-Identifier: AGPL-3.0-or-later
// Shapes returned by the Virelo API (backend/src/virelo/api/routers).

export type UserStatus = "pending_verification" | "pending_approval" | "active" | "suspended" | "rejected";
export type Role = "owner" | "admin" | "member" | "viewer";

export type User = {
  id: string;
  email: string;
  name: string;
  status: UserStatus;
  is_superadmin: boolean;
  totp_enabled: boolean;
  created_at: string | null;
};

export type MfaMethod = "totp" | "passkey";

export type Me = {
  user: User;
  mfa_verified: boolean;
  /** Enrolled second factors. A passkey counts as one (it always verifies the user). */
  mfa_methods?: MfaMethod[];
  /** False for accounts created through single sign-on that never set a password. */
  has_password?: boolean;
  workspaces: { id: string; name: string; role: Role }[];
};

/** True when the account has a second factor (authenticator app or passkey). */
export const hasMfa = (m: Me) => m.user.totp_enabled || (m.mfa_methods ?? []).includes("passkey");

export type Workspace = {
  id: string;
  name: string;
  role: Role | null;
  created_at: string | null;
  member_count: number | null;
};

export type Member = { user_id: string; email: string; name: string; role: Role };

export type Conversation = {
  id: string;
  workspace_id: string;
  title: string;
  created_at: string;
  updated_at: string;
};

export type ToolCallPart = { type: "tool_call"; id: string; name: string; args: unknown };
export type ToolResultPart = { type: "tool_result"; id: string; name: string; content: string };
export type ThinkingPart = { type: "thinking"; content: string };
/** A file attached to a user message (an asset in the same workspace; the agent reads it with read_attachment). */
export type AttachmentPart = { type: "attachment"; id: string; name: string; mime: string; kind: AssetKind; size_bytes: number };
export type MessagePart = ToolCallPart | ToolResultPart | ThinkingPart | AttachmentPart;

export type Message = {
  id: string;
  role: "user" | "assistant";
  content: string;
  parts: MessagePart[] | null;
  run_id: string | null;
  /** The author of a user message (null for assistant messages). */
  created_by?: string | null;
  created_at: string;
};

export type RunStatus = "queued" | "running" | "succeeded" | "failed" | "cancelled";

export type Usage = {
  input_tokens?: number;
  output_tokens?: number;
  requests?: number;
  tool_calls?: number;
};

export type Run = {
  id: string;
  conversation_id: string | null;
  status: RunStatus;
  model: string;
  usage: Usage | null;
  error: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
};

export type ConversationDetail = Conversation & {
  messages: Message[];
  active_runs: Run[];
  failed_runs: Run[];
};

export type RunEvent =
  | { type: "text"; delta: string }
  | { type: "thinking"; delta: string }
  | { type: "tool_call"; id: string; name: string; args: unknown }
  | { type: "tool_result"; id: string; name: string; content: string }
  | { type: "model_done" }
  | { type: "notice"; message: string }
  /** A custom agent's tool call waits for a person; details come from /api/runs/{id}/approvals. */
  | { type: "approval_required"; tools: string[] }
  | { type: "done"; run: Run };

export type SessionInfo = {
  id: string;
  current: boolean;
  ip: string | null;
  user_agent: string | null;
  created_at: string;
  last_seen_at: string;
};

export const ROLE_LABELS: Record<Role, string> = {
  owner: "Owner",
  admin: "Admin",
  member: "Member",
  viewer: "Viewer",
};

export const ROLE_DESCRIPTIONS: Record<Role, string> = {
  owner: "Full control, including deleting the workspace",
  admin: "Manage members and settings",
  member: "Start and continue conversations",
  viewer: "Read-only access",
};

export const isActiveRun = (s: RunStatus) => s === "queued" || s === "running";
export const canWrite = (role: Role | null | undefined) => role === "owner" || role === "admin" || role === "member";
export const canManage = (role: Role | null | undefined) => role === "owner" || role === "admin";

/* ------------------------------------------------------------------ assets (routers/assets.py) */

export type AssetKind = "image" | "video" | "audio" | "document" | "file";

export type Asset = {
  id: string;
  workspace_id: string;
  kind: AssetKind;
  name: string;
  mime: string;
  size_bytes: number;
  sha256: string;
  source: string;
  provenance: Record<string, unknown> | null;
  meta: Record<string, unknown> | null;
  parent_id: string | null;
  job_id: string | null;
  created_by: string | null;
  created_at: string | null;
  /** Same-origin, cookie-authenticated content URL (`/api/assets/{id}/content`, supports Range). */
  url: string;
};

/** A chunked (resumable) upload in progress. Parts are 1-based. */
export type Upload = {
  id: string;
  name: string;
  size_bytes: number;
  part_size: number;
  part_count: number;
  parts_received: number[];
};

export const ASSET_KIND_LABELS: Record<AssetKind, string> = {
  image: "Image",
  video: "Video",
  audio: "Audio",
  document: "Document",
  file: "Other",
};

/* ------------------------------------------------------------------ jobs (routers/jobs.py) */

export type JobStatus = "queued" | "running" | "succeeded" | "failed" | "cancelled";

export type Job = {
  id: string;
  workspace_id: string;
  kind: string;
  status: JobStatus;
  priority: number;
  queue: string;
  input: Record<string, unknown> | null;
  /** While running, `output.note` carries a human-readable progress note. */
  output: ({ note?: string } & Record<string, unknown>) | null;
  /** 0..1 */
  progress: number;
  error: string | null;
  created_by: string | null;
  created_at: string | null;
  started_at: string | null;
  finished_at: string | null;
};

export const isActiveJob = (s: JobStatus) => s === "queued" || s === "running";

/* ------------------------------------------------------------------ knowledge (routers/knowledge.py) */

export type KnowledgeCollection = {
  id: string;
  workspace_id: string;
  name: string;
  description: string;
  /** Number of documents; null in PATCH responses. */
  documents: number | null;
  created_at: string | null;
};

export type DocumentStatus = "pending" | "processing" | "ready" | "failed";

export type KnowledgeDocument = {
  id: string;
  collection_id: string;
  asset_id: string | null;
  title: string;
  source_url: string;
  status: DocumentStatus;
  error: string;
  chunk_count: number;
  version: number;
  /** `meta.job_id` is the latest ingest job. */
  meta: ({ job_id?: string } & Record<string, unknown>) | null;
  created_at: string | null;
};

export type KnowledgeChunk = {
  id: string | number;
  seq: number;
  text: string;
  meta: Record<string, unknown> | null;
};

export type SearchHit = {
  chunk_id: string | number;
  document_id: string;
  document_title: string;
  collection_id: string;
  text: string;
  meta: Record<string, unknown> | null;
  score: number;
  source_url: string;
  citation: string;
};

export type SearchResponse = { query: string; results: SearchHit[] };

export const isIndexing = (s: DocumentStatus) => s === "pending" || s === "processing";

/* ------------------------------------------------------------------ agents (routers/agents.py) */

export type ToolRisk = "low" | "medium" | "high";

export type AgentTool = {
  name: string;
  title: string;
  description: string;
  risk: ToolRisk;
  category: string;
  default_requires_approval: boolean;
};

export type AgentConfig = {
  description: string;
  instructions: string;
  tools: string[];
  /** Tools whose calls wait for a person to approve them. Always a subset of `tools`. */
  approval_tools: string[];
  /** null: every collection in the workspace; []: none. */
  knowledge_collection_ids: string[] | null;
  temperature: number;
  max_tokens: number;
  /** One of the workspace's external models (bring your own key); absent or null: the local model. */
  model_id?: string | null;
};

export type Agent = {
  id: string;
  workspace_id: string;
  slug: string;
  name: string;
  avatar: string;
  color: string;
  enabled: boolean;
  delegable: boolean;
  current_version: number;
  config: AgentConfig;
  departments: { id: string; name: string; role: "lead" | "member" }[];
  created_at: string | null;
  updated_at: string | null;
};

export type AgentVersion = {
  id: string;
  agent_id: string;
  version: number;
  config: AgentConfig;
  note: string;
  created_by: string | null;
  created_at: string | null;
};

export type AgentDraft = Pick<AgentConfig, "description" | "instructions" | "tools" | "approval_tools" | "temperature"> & { name: string };

export type Department = {
  id: string;
  workspace_id: string;
  slug: string;
  /** What the supervisor's delegate tool calls it: `dept:<slug>`. */
  key: string;
  name: string;
  description: string;
  lead_agent_id: string;
  member_ids: string[];
  enabled: boolean;
  created_at: string | null;
  updated_at: string | null;
};

export type ApprovalStatus = "pending" | "approved" | "denied" | "expired";

export type ToolApproval = {
  id: string;
  run_id: string;
  agent_id: string | null;
  agent_name: string;
  tool_call_id: string;
  tool_name: string;
  risk: ToolRisk | null;
  /** Only workspace owners and admins can decide high-risk calls. */
  high_risk?: boolean;
  args: unknown;
  status: ApprovalStatus;
  note: string;
  decided_by: string | null;
  decided_at: string | null;
  created_at: string | null;
  expires_at: string | null;
};

export type WorkforceAgent = {
  key: string;
  agent_id: string | null;
  name: string;
  kind: "custom" | "builtin";
  avatar: string;
  color: string | null;
  enabled: boolean;
  runs: number;
  succeeded: number;
  failed: number;
  success_rate: number | null;
  avg_latency_ms: number;
  p95_latency_ms: number;
  input_tokens: number;
  output_tokens: number;
  delegations: number;
  chats: number;
  last_run_at: string | null;
};

export type Workforce = {
  since: string;
  days: number;
  totals: {
    runs: number;
    succeeded: number;
    failed: number;
    success_rate: number | null;
    input_tokens: number;
    output_tokens: number;
    delegations: number;
  };
  agents: WorkforceAgent[];
  daily: { date: string; runs: number; failed: number }[];
  recent_failures: {
    agent_key: string;
    agent_id: string | null;
    agent_name: string;
    mode: string;
    error: string;
    run_id: string | null;
    conversation_id: string | null;
    created_at: string | null;
  }[];
};

export type AgentInvocation = {
  id: number | string;
  mode: string;
  status: string;
  agent_version: number | null;
  latency_ms: number;
  input_tokens: number;
  output_tokens: number;
  requests: number;
  tool_calls: number;
  error: string;
  run_id: string | null;
  conversation_id: string | null;
  created_at: string | null;
};

/* ------------------------------------------------------------------ webhooks */

export type Webhook = {
  id: string;
  workspace_id: string;
  name: string;
  url: string;
  /** Exact event types, "prefix.*" or "*". */
  events: string[];
  active: boolean;
  disabled_reason: string;
  failure_count: number;
  secret_hint: string;
  last_success_at: string | null;
  last_failure_at: string | null;
  created_at: string | null;
  updated_at: string | null;
  /** Only in the answers to create and rotate-secret. */
  secret?: string;
};

export type WebhookDeliveryStatus = "pending" | "retrying" | "succeeded" | "failed" | "cancelled";

export type WebhookDelivery = {
  id: string;
  webhook_id: string;
  event_id: string | null;
  event_type: string;
  status: WebhookDeliveryStatus;
  attempts: number;
  max_attempts: number;
  response_status: number | null;
  error: string;
  duration_ms: number | null;
  redelivery_of: string | null;
  created_at: string | null;
  last_attempt_at: string | null;
  next_attempt_at: string | null;
  finished_at: string | null;
  /** Only when fetching one delivery. */
  payload?: Record<string, unknown>;
  response_body?: string;
};

export type WebhookEventType = { type: string; description: string };

/* ------------------------------------------------------------------ identity (routers/auth.py, sso.py, passkeys.py) */

export type ApiKey = {
  id: string;
  name: string;
  /** First characters of the key, e.g. "vk_AbC123". */
  prefix: string;
  /** "api": the whole Virelo API; "inference": only the model gateway (/v1, /anthropic). */
  kind: "api" | "inference";
  created_at: string | null;
  last_used_at: string | null;
  revoked_at: string | null;
  expires_at: string | null;
  /** Gateway restrictions; empty = all. */
  allowed_models: string[];
  allowed_protocols: string[];
  requests_per_minute: number | null;
  tokens_per_day: number | null;
};

/** Returned once, when a key is created. */
export type NewApiKey = ApiKey & { key: string };

export type ApiKeyOptions = {
  models: { alias: string; description: string; upstream: "llm" | "coder" | "embed" | "rerank" }[];
  protocols: string[];
  openai_base_url: string;
  anthropic_base_url: string;
};

export type Passkey = {
  id: string;
  name: string;
  /** Synced passkey (e.g. iCloud Keychain, Google Password Manager) rather than bound to one device. */
  backed_up: boolean;
  transports: string[];
  created_at: string | null;
  last_used_at: string | null;
};

export type SsoProviderKind = "oidc" | "google" | "microsoft" | "github";

export type SsoProvider = { slug: string; display_name: string; kind: SsoProviderKind };

export type LinkedIdentity = {
  id: string;
  /** null when the provider was disabled by an administrator. */
  provider: SsoProvider | null;
  email: string;
  display_name: string;
  created_at: string | null;
  last_login_at: string | null;
};

/* ------------------------------------------------------------------ evaluation lab (routers/evals.py) */

export type EvalTargetType = "chat" | "specialist" | "agent" | "knowledge";

/** `agent` is a custom agent's slug, or `dept:<slug>` for a department. */
/** `model_id`: one of the workspace's external models (bring your own key) instead of the local model or the agent's own. */
export type EvalTarget = {
  type: EvalTargetType;
  specialist?: string | null;
  agent?: string | null;
  k?: number;
  collection_ids?: string[];
  rerank?: boolean;
  model_id?: string | null;
};

export type EvalTargetOption = { type: EvalTargetType; specialist?: string; agent?: string; label: string; about: string };

export type EvalCheck =
  | { type: "exact"; label?: string; value?: string | null; case_sensitive?: boolean }
  | { type: "contains"; label?: string; values: string[]; mode?: "all" | "any"; case_sensitive?: boolean }
  | { type: "not_contains"; label?: string; values: string[]; case_sensitive?: boolean }
  | { type: "regex"; label?: string; pattern: string; ignore_case?: boolean }
  | { type: "json_schema"; label?: string; schema: Record<string, unknown> };

export type EvalCheckType = EvalCheck["type"];

export type EvalDataset = {
  id: string;
  workspace_id: string;
  name: string;
  description: string;
  case_count: number | null;
  last_run: { id: string; status: JobStatus; pass_rate: number | null; regression: boolean | null; created_at: string } | null;
  created_at: string | null;
  updated_at: string | null;
};

export type EvalCase = {
  id: string;
  dataset_id: string;
  seq: number;
  input: string;
  expected: string;
  rubric: string;
  checks: EvalCheck[];
  tags: string[];
  created_at: string | null;
};

export type EvalMetrics = {
  cases: number;
  passed: number;
  failed: number;
  errors: number;
  unscored: number;
  pass_rate: number;
  mean_score: number;
  judge: { cases: number; mean: number | null; injection_suspected: number };
  checks: Record<string, { passed: number; total: number; rate: number }>;
  tags: Record<string, { cases: number; passed: number; pass_rate: number }>;
  latency_s: { mean: number; p50: number; p95: number; max: number };
  tokens: { input: number; output: number };
  comparison?: EvalComparison & { baseline_run_id?: string };
};

export type EvalComparison = {
  matched: number;
  only_in_baseline: number;
  only_in_run: number;
  newly_failing: string[];
  newly_passing: string[];
  mean_score_delta: number;
};

export type EvalRun = {
  id: string;
  workspace_id: string;
  dataset_id: string;
  dataset_name: string | null;
  name: string;
  target: EvalTarget;
  target_label: string;
  judge: boolean;
  status: JobStatus;
  progress: number;
  note: string | null;
  job_id: string | null;
  baseline_run_id: string | null;
  config: {
    prompt_version?: string | null;
    tools?: string[];
    llm_model?: string;
    served_model?: string | null;
    judge_prompt_version?: string;
    judge_pass_score?: number;
    agent_id?: string;
    agent_name?: string;
    agent_version?: number;
    department?: string | null;
    approval_tools?: string[];
  } & Record<string, unknown>;
  metrics: Partial<EvalMetrics>;
  regression: boolean | null;
  case_count: number;
  error: string;
  created_by: string | null;
  created_at: string | null;
  started_at: string | null;
  finished_at: string | null;
};

export type EvalCheckResult = { type: string; label: string; passed: boolean; detail: string };

export type EvalJudgeResult = {
  score?: number;
  normalized?: number;
  passed?: boolean;
  reason?: string;
  injection_suspected?: boolean;
  error?: string;
};

export type EvalTraceStep = { type: "tool_call" | "tool_result"; name: string; args?: Record<string, unknown>; content?: string };

export type EvalResult = {
  id: string;
  case_id: string | null;
  seq: number;
  input: string;
  expected: string;
  tags: string[];
  output: string;
  checks: EvalCheckResult[];
  judge: EvalJudgeResult | null;
  score: number;
  passed: boolean;
  latency_s: number;
  usage: { input_tokens?: number; output_tokens?: number } | null;
  trace: EvalTraceStep[] | null;
  error: string;
};

export type EvalSide = Pick<EvalResult, "output" | "passed" | "score" | "checks" | "judge" | "error" | "latency_s">;

export type EvalCompare = {
  a: EvalRun;
  b: EvalRun;
  comparison: EvalComparison;
  metrics_a: EvalMetrics;
  metrics_b: EvalMetrics;
  rows: {
    case_id: string;
    seq: number | null;
    input: string;
    expected: string;
    tags: string[];
    change: "newly_failing" | "newly_passing" | "same" | "only_a" | "only_b";
    a: EvalSide | null;
    b: EvalSide | null;
  }[];
};
