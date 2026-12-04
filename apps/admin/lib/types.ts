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
  workspaces: { id: string; name: string; role: string }[];
};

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

export type Quotas = { max_concurrent_runs?: number; daily_tokens?: number; max_workspaces?: number };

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
  body: string;
  status: "queued" | "sent" | "failed" | "not_configured" | string;
  provider: string | null;
  error: string | null;
  attempts: number;
  created_at: string;
  sent_at: string | null;
};

export type SignupMode = "approval" | "open" | "invite";
