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

export type Me = {
  user: User;
  mfa_verified: boolean;
  workspaces: { id: string; name: string; role: Role }[];
};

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
