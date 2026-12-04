// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, errorMessage } from "@/lib/api";
import { publishUnread, type Notification, type NotificationList } from "@/lib/collab";
import { TopBar } from "../AppShell";
import { IconSettings } from "../icons";
import { Alert, EmptyState, ErrorState, PageHeader, Tabs } from "../ui";
import { IconBell, IconCheckAll } from "./icons";
import { NotificationRow, useOpenNotification } from "./Notifications";

/* ------------------------------------------------------------------ page */

type Filter = "all" | "unread";
const PAGE = 30;

export function NotificationsPage() {
  const [filter, setFilter] = useState<Filter>("all");
  const [items, setItems] = useState<Notification[] | null>(null);
  const [unread, setUnread] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [hasMore, setHasMore] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const openNotification = useOpenNotification();
  const req = useRef(0);

  const fetchPage = useCallback(
    (before: string | null) => {
      const p = new URLSearchParams({ limit: String(PAGE) });
      if (filter === "unread") p.set("unread", "true");
      if (before) p.set("before", before);
      return api<NotificationList>(`/notifications?${p}`);
    },
    [filter],
  );

  const load = useCallback(async () => {
    const id = ++req.current;
    setItems(null);
    setError(null);
    try {
      const r = await fetchPage(null);
      if (id !== req.current) return;
      setItems(r.items);
      setUnread(r.unread);
      publishUnread(r.unread);
      setHasMore(r.items.length >= PAGE);
    } catch (e) {
      if (id === req.current) setError(errorMessage(e));
    }
  }, [fetchPage]);

  useEffect(() => {
    load();
  }, [load]);

  const more = async () => {
    const last = items?.[items.length - 1];
    if (!last?.created_at) return;
    setLoadingMore(true);
    try {
      const r = await fetchPage(last.created_at);
      setItems((cur) => [...(cur ?? []), ...r.items.filter((n) => !(cur ?? []).some((x) => x.id === n.id))]);
      setHasMore(r.items.length >= PAGE);
    } catch (e) {
      setActionError(errorMessage(e));
    } finally {
      setLoadingMore(false);
    }
  };

  const toggle = async (n: Notification) => {
    setActionError(null);
    try {
      const r = await api<{ unread: number }>(`/notifications/${n.id}/read?read=${!n.read}`, { method: "POST" });
      setItems((l) => l?.map((x) => (x.id === n.id ? { ...x, read: !n.read } : x)) ?? null);
      setUnread(r.unread);
      publishUnread(r.unread);
    } catch (e) {
      setActionError(errorMessage(e));
    }
  };

  const remove = async (n: Notification) => {
    setActionError(null);
    try {
      await api(`/notifications/${n.id}`, { method: "DELETE" });
      setItems((l) => l?.filter((x) => x.id !== n.id) ?? null);
      if (!n.read) {
        setUnread((u) => Math.max(0, u - 1));
        publishUnread(Math.max(0, unread - 1));
      }
    } catch (e) {
      setActionError(errorMessage(e));
    }
  };

  const readAll = async () => {
    setActionError(null);
    try {
      await api("/notifications/read-all", { method: "POST" });
      setItems((l) => (filter === "unread" ? [] : (l?.map((x) => ({ ...x, read: true })) ?? null)));
      setUnread(0);
      publishUnread(0);
    } catch (e) {
      setActionError(errorMessage(e));
    }
  };

  return (
    <>
      <TopBar title="Notifications" />
      <div className="scroll-thin min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto flex w-full max-w-3xl flex-col gap-5 px-4 py-6 sm:px-6 sm:py-8">
          <PageHeader
            title="Notifications"
            description="Mentions, replies, invitations and finished work. Choose what reaches you, and how, in Settings."
            actions={
              <>
                <Link href="/settings#notifications" className="btn btn-secondary">
                  <IconSettings size={15} /> Preferences
                </Link>
                <button type="button" className="btn btn-primary" onClick={readAll} disabled={!unread}>
                  <IconCheckAll size={15} /> Mark all read
                </button>
              </>
            }
          />
          <Tabs
            tabs={[
              { value: "all", label: "All" },
              { value: "unread", label: unread ? `Unread (${unread})` : "Unread" },
            ]}
            value={filter}
            onChange={setFilter}
            label="Filter notifications"
            idBase="notifications"
          />
          {actionError ? <Alert kind="danger">{actionError}</Alert> : null}
          <div id="notifications-panel" role="tabpanel" aria-labelledby={`notifications-tab-${filter}`} aria-busy={items === null && !error}>
            {error ? (
              <ErrorState title="Couldn't load notifications" message={error} onRetry={load} className="card" />
            ) : items === null ? (
              <div className="card space-y-2 p-4" role="status" aria-label="Loading notifications">
                {[0, 1, 2, 3].map((i) => (
                  <div key={i} className="skeleton h-14" />
                ))}
              </div>
            ) : items.length === 0 ? (
              <EmptyState className="card" icon={<IconBell size={22} />} title={filter === "unread" ? "Nothing unread" : "No notifications yet"}>
                {filter === "unread" ? "You're all caught up." : "When someone mentions you, replies to you or adds you to a workspace, it shows up here."}
              </EmptyState>
            ) : (
              <div className="card overflow-hidden">
                <ul className="divide-y divide-border">
                  {items.map((n) => (
                    <NotificationRow key={n.id} n={n} onOpen={openNotification} onToggle={toggle} onDelete={remove} />
                  ))}
                </ul>
                {hasMore ? (
                  <div className="flex justify-center border-t border-border p-3">
                    <button type="button" className="btn btn-secondary btn-sm" onClick={more} disabled={loadingMore} aria-busy={loadingMore}>
                      {loadingMore ? <span className="spinner" aria-hidden="true" /> : null}
                      Load more
                    </button>
                  </div>
                ) : null}
              </div>
            )}
          </div>
        </div>
      </div>
    </>
  );
}
