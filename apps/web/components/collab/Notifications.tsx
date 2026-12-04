// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, errorMessage } from "@/lib/api";
import {
  DELETION_NOTICE_KEY,
  publishUnread,
  safeLink,
  useUnreadCount,
  type Notification,
  type NotificationList,
} from "@/lib/collab";
import { formatDateTime, relativeTime } from "@/lib/format";
import { IconCheck, IconSettings, IconTrash, IconX } from "../icons";
import { Alert, Avatar } from "../ui";
import { IconBell, IconCheckAll } from "./icons";

const TYPE_LABELS: Record<string, string> = {
  mention: "Mention",
  comment_reply: "Reply",
  workspace_invite: "Workspace",
  job_finished: "Job",
  export_ready: "Export",
  account_approved: "Account",
};

export function NotificationRow({ n, onOpen, onToggle, onDelete, compact = false }: {
  n: Notification;
  onOpen: (n: Notification) => void;
  onToggle?: (n: Notification) => void;
  onDelete?: (n: Notification) => void;
  compact?: boolean;
}) {
  return (
    <li className={`group flex items-start gap-3 px-3 py-2.5 ${n.read ? "" : "bg-accent-soft/40"}`}>
      <span className="mt-0.5 shrink-0">
        {n.actor ? (
          <Avatar name={n.actor.name} email={n.actor.email} size={30} />
        ) : (
          <span className="flex h-[30px] w-[30px] items-center justify-center rounded-full bg-surface-3 text-muted" aria-hidden="true">
            <IconBell size={15} />
          </span>
        )}
      </span>
      <button type="button" className="min-w-0 flex-1 cursor-pointer border-0 bg-transparent p-0 text-left text-fg" onClick={() => onOpen(n)}>
        <span className="flex items-center gap-2">
          {!n.read ? <span className="h-2 w-2 shrink-0 rounded-full bg-accent" aria-label="Unread" /> : null}
          <span className={`text-sm ${n.read ? "" : "font-semibold"} ${compact ? "line-clamp-2" : ""}`}>{n.title}</span>
        </span>
        {n.body ? <span className={`mt-0.5 block text-xs text-muted ${compact ? "line-clamp-2" : "whitespace-pre-wrap break-words"}`}>{n.body}</span> : null}
        <span className="mt-1 flex items-center gap-2 text-xs text-subtle">
          <span className="badge">{TYPE_LABELS[n.type] ?? n.type}</span>
          <time dateTime={n.created_at ?? undefined} title={formatDateTime(n.created_at)}>
            {relativeTime(n.created_at)}
          </time>
        </span>
      </button>
      {onToggle || onDelete ? (
        <span className="flex shrink-0 items-center gap-0.5">
          {onToggle ? (
            <button type="button" className="icon-btn h-8 w-8" onClick={() => onToggle(n)} aria-label={n.read ? "Mark as unread" : "Mark as read"} title={n.read ? "Mark as unread" : "Mark as read"}>
              {n.read ? <span className="h-2 w-2 rounded-full border border-current" aria-hidden="true" /> : <IconCheck size={15} />}
            </button>
          ) : null}
          {onDelete ? (
            <button type="button" className="icon-btn h-8 w-8" onClick={() => onDelete(n)} aria-label="Delete notification" title="Delete">
              <IconTrash size={15} />
            </button>
          ) : null}
        </span>
      ) : null}
    </li>
  );
}

/** Opening a notification marks it read and follows its link. */
export function useOpenNotification(after?: () => void) {
  const router = useRouter();
  return useCallback(
    async (n: Notification) => {
      if (!n.read) {
        try {
          const r = await api<{ unread: number }>(`/notifications/${n.id}/read`, { method: "POST" });
          publishUnread(r.unread);
        } catch {
          /* still follow the link */
        }
      }
      after?.();
      router.push(safeLink(n.link));
    },
    [router, after],
  );
}

/* ------------------------------------------------------------------ bell */

export function NotificationBell() {
  const unread = useUnreadCount();
  const [open, setOpen] = useState(false);
  const [list, setList] = useState<Notification[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState(false);
  const wrap = useRef<HTMLDivElement>(null);
  const btn = useRef<HTMLButtonElement>(null);
  const close = useCallback(() => setOpen(false), []);
  const openNotification = useOpenNotification(close);

  useEffect(() => {
    try {
      if (window.sessionStorage.getItem(DELETION_NOTICE_KEY)) {
        window.sessionStorage.removeItem(DELETION_NOTICE_KEY);
        setNotice(true);
      }
    } catch {
      /* storage unavailable */
    }
  }, []);

  const load = useCallback(async () => {
    setError(null);
    try {
      const r = await api<NotificationList>("/notifications?limit=10");
      setList(r.items);
      publishUnread(r.unread);
    } catch (e) {
      setError(errorMessage(e));
    }
  }, []);

  useEffect(() => {
    if (!open) return;
    load();
    const onDown = (e: MouseEvent) => {
      if (wrap.current && !wrap.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setOpen(false);
        btn.current?.focus();
      }
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open, load]);

  const readAll = async () => {
    try {
      await api("/notifications/read-all", { method: "POST" });
      setList((l) => l?.map((n) => ({ ...n, read: true })) ?? null);
      publishUnread(0);
    } catch (e) {
      setError(errorMessage(e));
    }
  };

  const count = unread ?? 0;
  const label = count ? `Notifications, ${count} unread` : "Notifications";
  return (
    <div ref={wrap} className="relative">
      <button
        ref={btn}
        type="button"
        className="icon-btn relative"
        aria-label={label}
        title={label}
        aria-haspopup="dialog"
        aria-expanded={open}
        onClick={() => setOpen((o) => !o)}
      >
        <IconBell size={19} />
        {count > 0 ? (
          <span
            className="absolute -right-0.5 -top-0.5 flex h-[18px] min-w-[18px] items-center justify-center rounded-full bg-accent px-1 text-[0.65rem] font-bold leading-none text-white"
            aria-hidden="true"
          >
            {count > 99 ? "99+" : count}
          </span>
        ) : null}
      </button>
      {open ? (
        <div role="dialog" aria-label="Notifications" className="menu absolute right-0 top-full z-50 mt-1.5 w-[min(24rem,calc(100vw-1.5rem))] p-0">
          <div className="flex items-center justify-between gap-2 border-b border-border px-3 py-2">
            <h2 className="text-sm font-semibold">Notifications</h2>
            <div className="flex items-center gap-1">
              <button type="button" className="btn btn-ghost btn-sm" onClick={readAll} disabled={!count}>
                <IconCheckAll size={14} /> Mark all read
              </button>
              <Link href="/settings#notifications" className="icon-btn h-8 w-8" aria-label="Notification settings" title="Notification settings" onClick={close}>
                <IconSettings size={15} />
              </Link>
            </div>
          </div>
          <div className="scroll-thin max-h-[60vh] overflow-y-auto">
            {error ? (
              <p className="px-4 py-6 text-center text-sm text-danger" role="alert">
                {error}
              </p>
            ) : list === null ? (
              <div className="space-y-2 p-3" role="status" aria-label="Loading notifications">
                {[0, 1, 2].map((i) => (
                  <div key={i} className="skeleton h-12" />
                ))}
              </div>
            ) : list.length === 0 ? (
              <p className="px-4 py-8 text-center text-sm text-muted">You&apos;re all caught up.</p>
            ) : (
              <ul className="divide-y divide-border">
                {list.map((n) => (
                  <NotificationRow key={n.id} n={n} onOpen={openNotification} compact />
                ))}
              </ul>
            )}
          </div>
          <div className="border-t border-border px-3 py-2 text-center">
            <Link href="/notifications" className="text-sm" onClick={close}>
              See all notifications
            </Link>
          </div>
        </div>
      ) : null}
      {notice ? (
        <div className="fixed inset-x-3 top-3 z-50 mx-auto max-w-md">
          <Alert
            kind="success"
            title="Account deletion cancelled"
            action={
              <button type="button" className="icon-btn h-8 w-8" onClick={() => setNotice(false)} aria-label="Dismiss">
                <IconX size={15} />
              </button>
            }
          >
            You signed in during the grace period, so your account will not be deleted.
          </Alert>
        </div>
      ) : null}
    </div>
  );
}
