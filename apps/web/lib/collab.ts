// SPDX-License-Identifier: AGPL-3.0-or-later
// Comments, notifications and data management (backend/src/virelo/api/routers/collab_*.py).

import { useEffect, useState } from "react";
import { api } from "./api";
import type { Asset } from "./types";

/* ------------------------------------------------------------------ comments */

export type CommentTargetType = "conversation" | "asset" | "knowledge_document";

export type Person = { id: string; name: string; email: string };

export type Comment = {
  id: string;
  workspace_id: string;
  target_type: CommentTargetType;
  target_id: string;
  message_id: string | null;
  parent_id: string | null;
  author: Person | null;
  body: string;
  mentions: string[];
  created_at: string | null;
  edited_at: string | null;
  deleted: boolean;
};

export type Thread = Comment & { replies: Comment[] };

export type ThreadList = { threads: Thread[]; count: number; can_comment: boolean; can_moderate: boolean };

export type CommentCounts = { total: number; messages: Record<string, number> };

/** `@[Name](uuid)` tokens, as stored in comment bodies. */
export const MENTION_RE = /@\[([^\]\n]{1,120})\]\(([0-9a-fA-F-]{36})\)/g;

export function mentionToken(p: Person): string {
  const name = (p.name || p.email.split("@")[0]).replace(/[\]\n]/g, "").slice(0, 120);
  return `@[${name}](${p.id})`;
}

export function personLabel(p: Person | null | undefined): string {
  if (!p) return "Removed user";
  return p.name || p.email.split("@")[0];
}

/* ------------------------------------------------------------------ notifications */

export type NotificationType =
  | "mention"
  | "comment_reply"
  | "workspace_invite"
  | "job_finished"
  | "export_ready"
  | "account_approved";

export type Notification = {
  id: string;
  type: NotificationType | string;
  title: string;
  body: string;
  link: string;
  workspace_id: string | null;
  actor: Person | null;
  data: Record<string, unknown>;
  read: boolean;
  read_at: string | null;
  created_at: string | null;
};

export type NotificationList = { items: Notification[]; unread: number };

export type NotificationPref = { type: string; label: string; description: string; in_app: boolean; email: boolean };

export type NotificationPrefs = { types: NotificationPref[]; email_digest_minutes: number };

/** Only follow links inside the app. */
export function safeLink(link: string | null | undefined): string {
  return link && link.startsWith("/") && !link.startsWith("//") ? link : "/notifications";
}

const UNREAD_EVENT = "virelo:unread";

/** Tell every unread-count consumer (bell, page) about a new count without waiting for the stream. */
export function publishUnread(n: number) {
  if (typeof window !== "undefined") window.dispatchEvent(new CustomEvent<number>(UNREAD_EVENT, { detail: n }));
}

/**
 * Live unread count: Server-Sent Events from /api/notifications/stream, falling back to polling every 30 s when the
 * stream can't be kept open (some proxies buffer or cut SSE).
 */
export function useUnreadCount(): number | null {
  const [count, setCount] = useState<number | null>(null);
  useEffect(() => {
    let stopped = false;
    let es: EventSource | null = null;
    let timer: ReturnType<typeof setTimeout> | null = null;
    const onLocal = (e: Event) => setCount((e as CustomEvent<number>).detail);
    window.addEventListener(UNREAD_EVENT, onLocal);

    const poll = async () => {
      if (stopped) return;
      try {
        const r = await api<{ unread: number }>("/notifications/unread-count", { redirectOn401: false });
        if (!stopped) setCount(r.unread);
      } catch {
        /* try again later */
      }
      if (!stopped) timer = setTimeout(poll, 30000);
    };

    if (typeof EventSource === "undefined") {
      poll();
    } else {
      let errors = 0;
      const source = new EventSource("/api/notifications/stream");
      es = source;
      source.addEventListener("unread", (e) => {
        errors = 0;
        try {
          setCount((JSON.parse((e as MessageEvent<string>).data) as { unread: number }).unread);
        } catch {
          /* ignore malformed frames */
        }
      });
      source.onerror = () => {
        errors += 1;
        if (errors >= 3 && !stopped) {
          source.close();
          es = null;
          poll();
        }
      };
    }
    return () => {
      stopped = true;
      es?.close();
      if (timer) clearTimeout(timer);
      window.removeEventListener(UNREAD_EVENT, onLocal);
    };
  }, []);
  return count;
}

/* ------------------------------------------------------------------ exports */

export type ExportStatus = "queued" | "running" | "ready" | "failed" | "expired";

export type DataExport = {
  id: string;
  kind: "personal" | "workspace";
  workspace_id: string | null;
  status: ExportStatus;
  job_id: string | null;
  size_bytes: number;
  sha256: string;
  error: string;
  stats: Record<string, unknown>;
  created_at: string | null;
  finished_at: string | null;
  expires_at: string | null;
  /** Ready to download: ask POST /exports/{id}/link for a 15-minute, owner-only link. */
  downloadable: boolean;
};

export const isActiveExport = (s: ExportStatus) => s === "queued" || s === "running";

export type Retention = { conversation_days: number | null; can_edit: boolean };

export type DeletionStatus = {
  status: "none" | "pending" | "cancelled" | "purged";
  requested_at?: string | null;
  purge_after?: string | null;
  finished_at?: string | null;
  /** Ways this session can confirm who you are before deleting the account. */
  reauth?: { password: boolean; passkey: boolean; totp: boolean; sso_fresh: boolean };
};

/* ------------------------------------------------------------------ lineage */

export type LineageNode = Asset & { children: LineageNode[] };

export type Lineage = {
  asset: Asset & { created_by_user: Person | null };
  ancestors: Asset[];
  descendants: LineageNode[];
  truncated: boolean;
  job: { id: string; kind: string; status: string; created_at: string | null; finished_at: string | null } | null;
  knowledge_documents: { id: string; title: string; collection_id: string; status: string }[];
};

export const DELETION_NOTICE_KEY = "virelo.deletionCancelled";
