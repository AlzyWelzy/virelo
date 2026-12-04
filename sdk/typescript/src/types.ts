// SPDX-License-Identifier: AGPL-3.0-or-later
// Shapes returned by the Virelo API. Field names are exactly the API's (snake_case).

export type Role = "owner" | "admin" | "member" | "viewer";
export type Status = "queued" | "running" | "succeeded" | "failed" | "cancelled";

export interface User {
  id: string;
  email: string;
  name: string;
  status: string;
  is_superadmin: boolean;
  totp_enabled?: boolean;
  created_at?: string | null;
}

export interface Me {
  user: User;
  mfa_verified: boolean;
  workspaces: { id: string; name: string; role: Role }[];
}

export interface Workspace {
  id: string;
  name: string;
  role: Role | null;
  created_at: string | null;
  member_count: number | null;
}

export interface Conversation {
  id: string;
  workspace_id: string;
  title: string;
  created_at: string;
  updated_at: string;
}

export interface Message {
  id: string;
  role: "user" | "assistant";
  content: string;
  parts: Record<string, unknown>[] | null;
  run_id: string | null;
  created_at: string;
}

export interface Run {
  id: string;
  conversation_id: string | null;
  status: Status;
  model: string;
  usage: Record<string, number> | null;
  error: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface ConversationDetail extends Conversation {
  messages: Message[];
  active_runs: Run[];
  failed_runs: Run[];
}

/** One streamed event of an agent run. `eventId` is the SSE id (used to resume). */
export type RunEvent = (
  | { type: "text"; delta: string }
  | { type: "thinking"; delta: string }
  | { type: "tool_call"; id: string; name: string; args: unknown }
  | { type: "tool_result"; id: string; name: string; content: string }
  | { type: "model_done" }
  | { type: "notice"; message: string }
  | { type: "done"; run: Run }
) & { eventId?: string };

export interface ChatResult {
  conversation_id: string;
  run: Run;
  answer: string;
  events: RunEvent[];
}

export interface Asset {
  id: string;
  workspace_id: string;
  kind: "image" | "video" | "audio" | "document" | "file";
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
  url: string;
}

export interface Upload {
  id: string;
  name: string;
  size_bytes: number;
  part_size: number;
  part_count: number;
  parts_received: number[];
}

export interface Job {
  id: string;
  workspace_id: string;
  kind: string;
  status: Status;
  priority: number;
  queue: string;
  input: Record<string, unknown> | null;
  output: ({ note?: string } & Record<string, unknown>) | null;
  progress: number;
  error: string | null;
  created_by: string | null;
  created_at: string | null;
  started_at: string | null;
  finished_at: string | null;
}

export interface JobKind {
  kind: string;
  queue: string;
  about: string;
  input_schema: Record<string, unknown>;
}

export interface Collection {
  id: string;
  workspace_id: string;
  name: string;
  description: string;
  documents: number | null;
  created_at: string | null;
}

export interface KnowledgeDocument {
  id: string;
  collection_id: string;
  asset_id: string | null;
  title: string;
  source_url: string;
  status: "pending" | "processing" | "ready" | "failed";
  error: string;
  chunk_count: number;
  version: number;
  meta: Record<string, unknown> | null;
  created_at: string | null;
  /** Present when the call started indexing. */
  job_id?: string;
}

export interface Chunk {
  id: number | string;
  seq: number;
  text: string;
  meta: Record<string, unknown> | null;
}

export interface SearchHit {
  chunk_id: number | string;
  document_id: string;
  document_title: string;
  collection_id: string;
  text: string;
  meta: Record<string, unknown> | null;
  score: number;
  source_url: string;
  citation: string;
}

export interface Webhook {
  id: string;
  workspace_id: string;
  name: string;
  url: string;
  events: string[];
  active: boolean;
  disabled_reason: string;
  failure_count: number;
  secret_hint: string;
  last_success_at: string | null;
  last_failure_at: string | null;
  created_at: string | null;
  updated_at: string | null;
  /** Only in the responses of create and rotate-secret. Store it: it is never shown again. */
  secret?: string;
}

export interface WebhookDelivery {
  id: string;
  webhook_id: string;
  event_id: string | null;
  event_type: string;
  status: "pending" | "retrying" | "succeeded" | "failed" | "cancelled";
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
  payload?: VireloEvent;
  response_body?: string;
}

export interface EventType {
  type: string;
  description: string;
}

/** A workspace event, as delivered to webhooks and listed by `events.list()`. */
export interface VireloEvent<T = Record<string, unknown>> {
  id: string;
  type: string;
  created_at: string;
  workspace_id: string;
  data: T;
}
