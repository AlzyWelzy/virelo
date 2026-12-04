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
export type MessagePart = ToolCallPart | ToolResultPart | ThinkingPart;

export type Message = {
  id: string;
  role: "user" | "assistant";
  content: string;
  parts: MessagePart[] | null;
  run_id: string | null;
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

/* ------------------------------------------------------------------ identity (routers/auth.py, sso.py, passkeys.py) */

export type ApiKey = {
  id: string;
  name: string;
  /** First characters of the key, e.g. "vk_AbC123". */
  prefix: string;
  created_at: string | null;
  last_used_at: string | null;
  revoked_at: string | null;
};

/** Returned once, when a key is created. */
export type NewApiKey = ApiKey & { key: string };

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
