// SPDX-License-Identifier: AGPL-3.0-or-later
import type { RunStatus, UserStatus } from "@/lib/types";

const USER_STATUS: Record<UserStatus, { label: string; cls: string }> = {
  pending_verification: { label: "Email unverified", cls: "badge" },
  pending_approval: { label: "Pending approval", cls: "badge badge-warning" },
  active: { label: "Active", cls: "badge badge-success" },
  suspended: { label: "Suspended", cls: "badge badge-danger" },
  rejected: { label: "Rejected", cls: "badge" },
};

export function UserStatusBadge({ status }: { status: UserStatus }) {
  const s = USER_STATUS[status] ?? { label: status, cls: "badge" };
  return <span className={s.cls}>{s.label}</span>;
}

export function userStatusLabel(status: UserStatus): string {
  return USER_STATUS[status]?.label ?? status;
}

const RUN_STATUS: Record<RunStatus, string> = {
  queued: "badge badge-info",
  running: "badge badge-accent",
  succeeded: "badge badge-success",
  failed: "badge badge-danger",
  cancelled: "badge",
};

export function RunStatusBadge({ status }: { status: RunStatus }) {
  return (
    <span className={RUN_STATUS[status] ?? "badge"}>
      {status === "running" ? <span className="pulse-dot" aria-hidden="true" /> : null}
      {status.charAt(0).toUpperCase() + status.slice(1)}
    </span>
  );
}

const OUTBOX_STATUS: Record<string, { label: string; cls: string }> = {
  queued: { label: "Queued", cls: "badge badge-info" },
  sent: { label: "Sent", cls: "badge badge-success" },
  failed: { label: "Failed", cls: "badge badge-danger" },
  not_configured: { label: "Not configured", cls: "badge badge-warning" },
};

export function OutboxStatusBadge({ status }: { status: string }) {
  const s = OUTBOX_STATUS[status] ?? { label: status, cls: "badge" };
  return <span className={s.cls}>{s.label}</span>;
}
