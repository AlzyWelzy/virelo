// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { api, errorMessage } from "@/lib/api";
import { useRouteWorkspace } from "@/lib/app-context";
import { formatDateTime } from "@/lib/format";
import { CONNECT_ERRORS, type SocialAccount, type SocialPlatform, type SocialSettings } from "@/lib/social";
import { canManage, canWrite, type Workspace } from "@/lib/types";
import { TopBar } from "../AppShell";
import { Alert, ConfirmDialog, EmptyState, ErrorState, LoadingState, PageHeader, Tabs } from "../ui";
import { AccountsTab } from "./AccountsTab";
import { AnalyticsTab } from "./AnalyticsTab";
import { CalendarTab } from "./CalendarTab";
import { ComposerTab } from "./ComposerTab";
import { IconMegaphone, IconPause, IconPlay } from "./icons";
import { QueueTab } from "./QueueTab";

export type Tab = "accounts" | "composer" | "calendar" | "queue" | "analytics";
const TABS: { value: Tab; label: string }[] = [
  { value: "composer", label: "Composer" },
  { value: "calendar", label: "Calendar" },
  { value: "queue", label: "Queue" },
  { value: "accounts", label: "Accounts" },
  { value: "analytics", label: "Analytics" },
];

/** Everything the tabs share: platforms, accounts, settings and the role of the current person. */
export type SocialCtx = {
  ws: Workspace;
  platforms: SocialPlatform[];
  accounts: SocialAccount[];
  settings: SocialSettings;
  people: Record<string, string>;
  writable: boolean;
  manager: boolean;
  reload: () => Promise<void>;
  setSettings: (s: SocialSettings) => void;
  /** Open the composer on a post (or a new one when null). */
  edit: (postId: string | null, at?: string) => void;
  go: (tab: Tab) => void;
};

function SocialView({ ws }: { ws: Workspace }) {
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const tabParam = params.get("tab") as Tab | null;
  const tab: Tab = TABS.some((t) => t.value === tabParam) ? (tabParam as Tab) : "composer";
  const editing = params.get("post");
  const at = params.get("at");

  const [platforms, setPlatforms] = useState<SocialPlatform[] | null>(null);
  const [accounts, setAccounts] = useState<SocialAccount[] | null>(null);
  const [settings, setSettings] = useState<SocialSettings | null>(null);
  const [people, setPeople] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ kind: "success" | "danger"; text: string } | null>(null);
  const [pauseOpen, setPauseOpen] = useState(false);
  const [resumeOpen, setResumeOpen] = useState(false);

  const reload = useCallback(async () => {
    setError(null);
    try {
      const [p, a, s, ppl] = await Promise.all([
        api<SocialPlatform[]>("/social/platforms"),
        api<SocialAccount[]>(`/workspaces/${ws.id}/social/accounts`),
        api<SocialSettings>(`/workspaces/${ws.id}/social/settings`),
        api<Record<string, string>>(`/workspaces/${ws.id}/social/people`),
      ]);
      setPlatforms(p);
      setAccounts(a);
      setSettings(s);
      setPeople(ppl);
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [ws.id]);

  useEffect(() => {
    reload();
  }, [reload]);

  // Coming back from a platform's OAuth page.
  useEffect(() => {
    const connected = params.get("connected");
    const err = params.get("connect_error");
    if (!connected && !err) return;
    if (connected) setNotice({ kind: "success", text: `Connected ${connected} account${connected === "1" ? "" : "s"}.` });
    else if (err) setNotice({ kind: "danger", text: CONNECT_ERRORS[err] ?? "The connection did not complete." });
    const q = new URLSearchParams(params.toString());
    q.delete("connected");
    q.delete("connect_error");
    router.replace(`${pathname}?${q}`);
  }, [params, pathname, router]);

  const setQuery = useCallback(
    (changes: Record<string, string | null>) => {
      const q = new URLSearchParams(params.toString());
      for (const [k, v] of Object.entries(changes)) {
        if (v === null) q.delete(k);
        else q.set(k, v);
      }
      router.push(`${pathname}?${q}`);
    },
    [params, pathname, router],
  );

  if (error && !settings) return <ErrorState message={error} onRetry={reload} className="flex-1" />;
  if (!platforms || !accounts || !settings) return <LoadingState label="Loading social media…" className="flex-1" />;

  const ctx: SocialCtx = {
    ws,
    platforms,
    accounts,
    settings,
    people,
    writable: canWrite(ws.role),
    manager: canManage(ws.role),
    reload,
    setSettings,
    edit: (postId, when) => setQuery({ tab: "composer", post: postId, at: when ?? null }),
    go: (t) => setQuery({ tab: t, post: null, at: null }),
  };

  const pause = async () => {
    const s = await api<SocialSettings>(`/workspaces/${ws.id}/social/pause`, { method: "POST" });
    setSettings({ ...settings, ...s });
  };
  const resume = async (publishOverdue: boolean) => {
    const s = await api<SocialSettings & { returned_to_draft: number }>(`/workspaces/${ws.id}/social/resume`, {
      body: { publish_overdue: publishOverdue },
    });
    setSettings({ ...settings, ...s });
    if (s.returned_to_draft) setNotice({ kind: "success", text: `${s.returned_to_draft} overdue post(s) went back to drafts.` });
  };

  const pending = settings.counts?.pending_approval ?? 0;

  return (
    <div className="scroll-thin min-h-0 flex-1 overflow-y-auto">
      <div className="mx-auto flex w-full max-w-6xl flex-col gap-5 px-4 py-6 sm:px-6 sm:py-8">
        <PageHeader
          title="Social media"
          description="Write once, adapt per platform, schedule, approve and publish to your connected accounts."
          actions={
            ctx.manager ? (
              settings.paused ? (
                <button type="button" className="btn btn-primary" onClick={() => setResumeOpen(true)}>
                  <IconPlay size={16} /> Resume publishing
                </button>
              ) : (
                <button type="button" className="btn btn-danger-ghost" onClick={() => setPauseOpen(true)}>
                  <IconPause size={16} /> Pause all publishing
                </button>
              )
            ) : null
          }
        />
        {settings.paused ? (
          <Alert kind="warning" title="Publishing is paused for this workspace">
            Nothing is published until an owner or admin resumes it{settings.paused_at ? ` (paused ${formatDateTime(settings.paused_at)}` : ""}
            {settings.paused_by && people[settings.paused_by] ? ` by ${people[settings.paused_by]}` : ""}
            {settings.paused_at ? ")" : ""}. Scheduled posts wait.
          </Alert>
        ) : null}
        {notice ? (
          <Alert
            kind={notice.kind}
            action={
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => setNotice(null)}>
                Dismiss
              </button>
            }
          >
            {notice.text}
          </Alert>
        ) : null}
        {ctx.manager && pending > 0 && tab !== "queue" ? (
          <Alert
            kind="info"
            action={
              <button type="button" className="btn btn-secondary btn-sm" onClick={() => setQuery({ tab: "queue", status: "pending_approval", post: null })}>
                Review
              </button>
            }
          >
            {pending} post{pending === 1 ? " is" : "s are"} waiting for your approval.
          </Alert>
        ) : null}
        <Tabs tabs={TABS} value={tab} onChange={(t) => ctx.go(t)} label="Social media sections" idBase="social" />
        <div role="tabpanel" id="social-panel" aria-labelledby={`social-tab-${tab}`}>
          {accounts.length === 0 && tab !== "accounts" ? (
            <EmptyState
              icon={<IconMegaphone size={22} />}
              title="Connect an account to get started"
              action={
                <button type="button" className="btn btn-primary" onClick={() => ctx.go("accounts")}>
                  Go to accounts
                </button>
              }
            >
              {ctx.manager
                ? "Mastodon and Bluesky work right away. Other platforms appear once an administrator sets them up."
                : "Ask a workspace owner or admin to connect the accounts this workspace publishes to."}
            </EmptyState>
          ) : tab === "accounts" ? (
            <AccountsTab ctx={ctx} />
          ) : tab === "composer" ? (
            <ComposerTab key={editing ?? "new"} ctx={ctx} postId={editing} at={at} />
          ) : tab === "calendar" ? (
            <CalendarTab ctx={ctx} />
          ) : tab === "queue" ? (
            <QueueTab ctx={ctx} initialStatus={params.get("status")} focus={editing} />
          ) : (
            <AnalyticsTab ctx={ctx} />
          )}
        </div>
      </div>
      <ConfirmDialog
        open={pauseOpen}
        onClose={() => setPauseOpen(false)}
        onConfirm={pause}
        title="Pause all publishing?"
        confirmLabel="Pause publishing"
        danger
      >
        Nothing will be published from this workspace, to any account, until it is resumed. Posts that are being published
        right now stop before their next account. Scheduled posts keep their times.
      </ConfirmDialog>
      <ResumeDialog open={resumeOpen} onClose={() => setResumeOpen(false)} onResume={resume} />
    </div>
  );
}

function ResumeDialog({ open, onClose, onResume }: { open: boolean; onClose: () => void; onResume: (overdue: boolean) => Promise<void> }) {
  const [overdue, setOverdue] = useState(false);
  return (
    <ConfirmDialog open={open} onClose={onClose} onConfirm={() => onResume(overdue)} title="Resume publishing?" confirmLabel="Resume">
      <p>Scheduled posts are published at their times again.</p>
      <label className="mt-3 flex items-start gap-2 text-fg">
        <input type="checkbox" className="mt-1" checked={overdue} onChange={(e) => setOverdue(e.target.checked)} />
        <span>
          Publish posts whose time passed while paused now
          <span className="block text-xs text-muted">Otherwise they go back to drafts so you can schedule them again.</span>
        </span>
      </label>
    </ConfirmDialog>
  );
}

export function SocialPage({ workspaceId }: { workspaceId: string }) {
  const ws = useRouteWorkspace(workspaceId);
  return (
    <>
      <TopBar title={ws ? `${ws.name} · Social media` : "Social media"} />
      {ws ? (
        <SocialView key={ws.id} ws={ws} />
      ) : (
        <EmptyState
          className="flex-1"
          icon={<IconMegaphone size={22} />}
          title="Workspace not found"
          action={
            <Link href="/" className="btn btn-primary">
              Back to chat
            </Link>
          }
        >
          It may have been deleted, or you&apos;re no longer a member.
        </EmptyState>
      )}
    </>
  );
}
