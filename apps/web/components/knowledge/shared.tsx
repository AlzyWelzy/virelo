// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import type { DocumentStatus } from "@/lib/types";

export const DOC_STATUS: Record<DocumentStatus, { label: string; badge: string }> = {
  pending: { label: "Pending", badge: "badge" },
  processing: { label: "Processing", badge: "badge badge-info" },
  ready: { label: "Ready", badge: "badge badge-success" },
  failed: { label: "Failed", badge: "badge badge-danger" },
};

export function DocStatusBadge({ status }: { status: DocumentStatus }) {
  const s = DOC_STATUS[status] ?? { label: status, badge: "badge" };
  return <span className={s.badge}>{s.label}</span>;
}

/** Only render links to web pages, never `javascript:` or other schemes. */
export function isHttpUrl(u: string | null | undefined): u is string {
  return !!u && /^https?:\/\//i.test(u);
}
