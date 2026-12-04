// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { useCallback, useEffect, useState, type ReactNode } from "react";
import { api, ApiError, errorMessage } from "@/lib/api";
import { useApp, useRouteWorkspace } from "@/lib/app-context";
import { compactNumber, formatBytes, formatNumber, relativeTime } from "@/lib/format";
import { ASSET_KIND_LABELS, canManage, canWrite, type Job, type Workspace } from "@/lib/types";
import { OPEN_SEARCH_EVENT, QUOTA_LABELS, useModKey, type HomeData, type UsageData, type UsageItem } from "@/lib/workspaceui";
import { TopBar } from "../AppShell";
import { IconFlow } from "../automation/icons";
import {
  IconActivity,
  IconAlert,
  IconBook,
  IconChat,
  IconFile,
  IconFolder,
  IconGauge,
  IconImage,
  IconPlus,
  IconSearch,
  IconSparkle,
  IconUpload,
  IconUserPlus,
} from "../icons";
import { IconHome } from "../search/icons";
import { Alert, EmptyState, ErrorState, ProgressBar } from "../ui";
import { Invitations } from "./Invitations";
import { Onboarding } from "./Onboarding";

/* ------------------------------------------------------------------ pieces */

function Card({ title, action, children, className = "" }: { title: ReactNode; action?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={`card flex min-w-0 flex-col ${className}`}>
      <div className="flex items-center justify-between gap-3 border-b border-border px-4 py-3">
        <h2 className="text-sm font-semibold">{title}</h2>
        {action}
      </div>
      <div className="flex-1 p-2">{children}</div>
    </section>
  );
}

function Stat({ label, value, sub, href }: { label: string; value: string; sub?: string; href?: string }) {
  const body = (
    <>
      <div className="text-xs font-medium text-muted">{label}</div>
      <div className="mt-1 text-2xl font-bold tabular-nums tracking-tight">{value}</div>
      {sub ? <div className="mt-0.5 truncate text-xs text-muted">{sub}</div> : null}
    </>
  );
  return href ? (
    <Link href={href} className="card block p-4 text-fg no-underline hover:border-accent">
      {body}
    </Link>
  ) : (
    <div className="card p-4">{body}</div>
  );
}

const JOB_LABELS: Record<string, string> = {
  "knowledge.ingest": "Indexing a document",
  "image.generate": "Creating images",
  "video.generate": "Rendering a video",
  "speech.tts": "Generating speech",
  "speech.stt": "Transcribing audio",
  "agents.draft": "Drafting an agent",
};

function jobLabel(j: Job): string {
  return JOB_LABELS[j.kind] ?? j.kind.replace(/[._]+/g, " ").replace(/^\w/, (c) => c.toUpperCase());
}

function jobHref(ws: string, kind: string): string {
  if (kind.startsWith("knowledge")) return `/w/${ws}/knowledge`;
  if (/^(image|video|speech)\./.test(kind)) return `/w/${ws}/studio`;
  if (kind.startsWith("eval")) return `/w/${ws}/evals`;
  if (kind.startsWith("agents")) return `/w/${ws}/agents`;
  if (kind.startsWith("code")) return `/w/${ws}/code`;
  return `/w/${ws}/files`;
}

function JobRow({ job, ws }: { job: Job; ws: string }) {
  const active = job.status === "queued" || job.status === "running";
  const note = typeof job.output?.note === "string" ? job.output.note : "";
  return (
    <li className="rounded-lg px-2 py-2">
      <div className="flex items-center justify-between gap-3 text-sm">
        <Link href={jobHref(ws, job.kind)} className="min-w-0 truncate font-medium text-fg no-underline hover:underline">
          {jobLabel(job)}
        </Link>
        <span
          className={`badge shrink-0 ${job.status === "failed" ? "badge-danger" : job.status === "succeeded" ? "badge-success" : job.status === "cancelled" ? "" : "badge-info"}`}
        >
          {job.status === "queued" ? "Queued" : job.status === "running" ? `${Math.round(job.progress * 100)}%` : job.status.charAt(0).toUpperCase() + job.status.slice(1)}
        </span>
      </div>
      {active ? <ProgressBar className="mt-2" value={job.status === "queued" ? null : job.progress} label={`${jobLabel(job)} progress`} /> : null}
      <div className="mt-1 truncate text-xs text-muted">
        {job.status === "failed" && job.error ? job.error : note || relativeTime(job.finished_at ?? job.started_at ?? job.created_at)}
      </div>
    </li>
  );
}

function usageText(i: UsageItem): string {
  const f = (n: number) => (i.unit === "bytes" ? formatBytes(n) : i.unit === "tokens" ? compactNumber(n) : formatNumber(Math.round(n * 10) / 10));
  return i.limit === null ? `${f(i.used)} · no limit` : `${f(i.used)} of ${f(i.limit)}`;
}

function UsageCard({ usage, error, onRetry }: { usage: UsageData | null; error: string | null; onRetry: () => void }) {
  return (
    <Card title="Your usage" action={<span className="text-xs text-muted">Local limits that share this server fairly</span>}>
      {error ? (
        <ErrorState className="py-6" title="Couldn't load your usage" message={error} onRetry={onRetry} />
      ) : !usage ? (
        <div className="space-y-3 p-2" role="status" aria-label="Loading usage">
          {[0, 1, 2, 3].map((i) => (
            <div key={i} className="skeleton h-8" />
          ))}
        </div>
      ) : (
        <ul className="space-y-3 p-2">
          {usage.items.map((i) => {
            const ratio = i.limit ? i.used / i.limit : null;
            return (
              <li key={i.key}>
                <div className="flex items-baseline justify-between gap-3 text-sm">
                  <span>{QUOTA_LABELS[i.key] ?? i.key}</span>
                  <span className={`shrink-0 tabular-nums text-xs ${ratio !== null && ratio >= 0.9 ? "font-semibold text-danger" : "text-muted"}`}>{usageText(i)}</span>
                </div>
                {i.limit !== null ? <ProgressBar className="mt-1.5" value={i.limit > 0 ? Math.min(1, i.used / i.limit) : 1} label={`${QUOTA_LABELS[i.key] ?? i.key}: ${usageText(i)}`} /> : null}
              </li>
            );
          })}
        </ul>
      )}
    </Card>
  );
}

/** What each part of a workspace is for; shown while a workspace is still empty. */
function Tour({ ws }: { ws: Workspace }) {
  const stops: { href: string; icon: ReactNode; title: string; text: string }[] = [
    { href: "/", icon: <IconChat size={18} />, title: "Chat", text: "Ask anything. Virelo searches the web, reads pages and your documents, and cites its sources." },
    { href: `/w/${ws.id}/files`, icon: <IconFolder size={18} />, title: "Files", text: "Upload files of any size; attach them to a chat message for Virelo to read." },
    { href: `/w/${ws.id}/knowledge`, icon: <IconBook size={18} />, title: "Knowledge", text: "Index documents and web pages so answers can quote them with citations." },
    { href: `/w/${ws.id}/agents`, icon: <IconSparkle size={18} />, title: "Agents", text: "Build your own assistants with chosen tools, knowledge and approvals." },
    { href: `/w/${ws.id}/automations`, icon: <IconFlow size={18} />, title: "Automations", text: "Run multi-step flows on a schedule, a webhook or by hand." },
    { href: `/w/${ws.id}/studio`, icon: <IconImage size={18} />, title: "Studio", text: "Create images, speech and video with the models on this server (GPU installs)." },
  ];
  return (
    <section aria-labelledby="tour-title" className="card p-5">
      <h2 id="tour-title" className="text-base font-semibold">
        A quick tour
      </h2>
      <p className="mt-1 text-sm text-muted">Everything runs on this server. Nothing is sent to an outside AI service.</p>
      <ol className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {stops.map((s, i) => (
          <li key={s.title}>
            <Link href={s.href} className="flex h-full items-start gap-3 rounded-xl border border-border p-3 text-fg no-underline hover:border-accent hover:bg-surface-2">
              <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-accent-soft text-accent-soft-fg">{s.icon}</span>
              <span className="min-w-0">
                <span className="block text-sm font-semibold">
                  <span className="sr-only">Step {i + 1}: </span>
                  {s.title}
                </span>
                <span className="mt-0.5 block text-sm text-muted">{s.text}</span>
              </span>
            </Link>
          </li>
        ))}
      </ol>
    </section>
  );
}

function greeting(): string {
  const h = new Date().getHours();
  return h < 5 ? "Good evening" : h < 12 ? "Good morning" : h < 18 ? "Good afternoon" : "Good evening";
}

/* ------------------------------------------------------------------ page */

function Home({ ws }: { ws: Workspace }) {
  const { me } = useApp();
  const mod = useModKey();
  const [data, setData] = useState<HomeData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [usage, setUsage] = useState<UsageData | null>(null);
  const [usageError, setUsageError] = useState<string | null>(null);
  const [hello, setHello] = useState("Welcome");

  const load = useCallback(async () => {
    try {
      setData(await api<HomeData>(`/workspaces/${ws.id}/home`));
      setError(null);
    } catch (e) {
      setError(e instanceof ApiError && e.status === 404 ? "This workspace no longer exists, or you are no longer a member." : errorMessage(e));
    }
  }, [ws.id]);

  const loadUsage = useCallback(async () => {
    try {
      setUsage(await api<UsageData>("/me/usage"));
      setUsageError(null);
    } catch (e) {
      setUsageError(errorMessage(e));
    }
  }, []);

  useEffect(() => {
    setData(null);
    load();
    loadUsage();
    setHello(greeting());
  }, [load, loadUsage]);

  // Live progress: refresh while jobs are running (pauses when the tab is hidden).
  const activeJobs = data?.jobs.active.length ?? 0;
  useEffect(() => {
    if (!activeJobs) return;
    const t = setInterval(() => {
      if (document.visibilityState === "visible") load();
    }, 3000);
    return () => {
      clearInterval(t);
      loadUsage();
    };
  }, [activeJobs, load, loadUsage]);

  const writable = canWrite(ws.role);
  const first = (me.user.name || me.user.email.split("@")[0]).split(" ")[0];
  const empty = data && data.counts.conversations === 0 && data.counts.files === 0 && data.knowledge.documents === 0;

  return (
    <div className="mx-auto flex w-full max-w-6xl flex-col gap-5 px-4 py-6 sm:px-6 sm:py-8">
      <div className="flex flex-col gap-4 lg:flex-row lg:items-end lg:justify-between">
        <div className="min-w-0">
          <h1 className="text-2xl font-bold tracking-tight">
            {hello}, {first}
          </h1>
          <p className="mt-1 text-sm text-muted">
            {ws.name}
            {data ? ` · ${data.counts.members} member${data.counts.members === 1 ? "" : "s"}` : ""}
          </p>
        </div>
        <div className="flex flex-wrap gap-2" role="group" aria-label="Quick actions">
          {writable ? (
            <Link href="/" className="btn btn-primary">
              <IconPlus size={16} /> New chat
            </Link>
          ) : null}
          {writable ? (
            <Link href={`/w/${ws.id}/files`} className="btn btn-secondary">
              <IconUpload size={16} /> Upload files
            </Link>
          ) : null}
          {writable ? (
            <Link href={`/w/${ws.id}/knowledge`} className="btn btn-secondary">
              <IconBook size={16} /> Add knowledge
            </Link>
          ) : null}
          {canManage(ws.role) ? (
            <Link href={`/w/${ws.id}/settings#members`} className="btn btn-secondary">
              <IconUserPlus size={16} /> Invite people
            </Link>
          ) : null}
          <button type="button" className="btn btn-secondary" onClick={() => window.dispatchEvent(new Event(OPEN_SEARCH_EVENT))}>
            <IconSearch size={16} /> Search <span className="kbd hidden text-[0.7rem] sm:inline">{mod}K</span>
          </button>
        </div>
      </div>

      <Invitations />
      <Onboarding workspace={ws} />

      {error ? (
        <ErrorState title="Couldn't load the workspace home" message={error} onRetry={load} />
      ) : !data ? (
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4" role="status" aria-label="Loading the workspace home">
          {[0, 1, 2, 3].map((i) => (
            <div key={i} className="skeleton h-24 rounded-xl" />
          ))}
        </div>
      ) : (
        <>
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <Stat label="Conversations" value={formatNumber(data.counts.conversations)} sub={data.counts.answers_running ? `${data.counts.answers_running} answering now` : undefined} />
            <Stat label="Files" value={formatNumber(data.counts.files)} sub={formatBytes(data.counts.files_bytes)} href={`/w/${ws.id}/files`} />
            <Stat
              label="Knowledge documents"
              value={formatNumber(data.knowledge.documents)}
              sub={`${data.knowledge.collections} collection${data.knowledge.collections === 1 ? "" : "s"} · ${compactNumber(data.knowledge.chunks)} passages`}
              href={`/w/${ws.id}/knowledge`}
            />
            <Stat label="Jobs running" value={formatNumber(data.jobs.active.length)} sub={data.jobs.active.length ? "Updating live" : "Nothing in progress"} />
          </div>

          {data.knowledge.failed || data.knowledge.indexing ? (
            <Alert kind={data.knowledge.failed ? "warning" : "info"}>
              {data.knowledge.indexing ? `${data.knowledge.indexing} document${data.knowledge.indexing === 1 ? " is" : "s are"} being indexed. ` : ""}
              {data.knowledge.failed ? `${data.knowledge.failed} document${data.knowledge.failed === 1 ? "" : "s"} could not be indexed. ` : ""}
              <Link href={`/w/${ws.id}/knowledge`}>Open Knowledge</Link>
            </Alert>
          ) : null}

          {empty ? <Tour ws={ws} /> : null}

          <div className="grid gap-4 lg:grid-cols-2">
            <Card
              title="Recent conversations"
              action={
                writable ? (
                  <Link href="/" className="text-xs">
                    New chat
                  </Link>
                ) : null
              }
            >
              {data.conversations.length === 0 ? (
                <EmptyState className="py-8" icon={<IconChat size={20} />} title="No conversations yet">
                  {writable ? "Start one with “New chat”." : "Nothing has been discussed here yet."}
                </EmptyState>
              ) : (
                <ul>
                  {data.conversations.map((c) => (
                    <li key={c.id}>
                      <Link href={`/c/${c.id}`} className="flex items-center gap-3 rounded-lg px-2 py-2 text-sm text-fg no-underline hover:bg-surface-2">
                        <IconChat size={15} className="shrink-0 text-muted" />
                        <span className="min-w-0 flex-1 truncate">{c.title || "New conversation"}</span>
                        <span className="shrink-0 text-xs text-muted">{relativeTime(c.updated_at)}</span>
                      </Link>
                    </li>
                  ))}
                </ul>
              )}
            </Card>
            <Card
              title="Recent files"
              action={
                <Link href={`/w/${ws.id}/files`} className="text-xs">
                  All files
                </Link>
              }
            >
              {data.files.length === 0 ? (
                <EmptyState className="py-8" icon={<IconFile size={20} />} title="No files yet">
                  {writable ? "Upload files, or attach them to a chat message." : "No one has added files yet."}
                </EmptyState>
              ) : (
                <ul>
                  {data.files.map((f) => (
                    <li key={f.id}>
                      <Link
                        href={`/w/${ws.id}/files?asset=${encodeURIComponent(f.id)}`}
                        className="flex items-center gap-3 rounded-lg px-2 py-2 text-sm text-fg no-underline hover:bg-surface-2"
                      >
                        <IconFile size={15} className="shrink-0 text-muted" />
                        <span className="min-w-0 flex-1 truncate">{f.name}</span>
                        <span className="hidden shrink-0 text-xs text-muted sm:inline">{ASSET_KIND_LABELS[f.kind] ?? f.kind}</span>
                        <span className="shrink-0 text-xs text-muted">{formatBytes(f.size_bytes)}</span>
                      </Link>
                    </li>
                  ))}
                </ul>
              )}
            </Card>
          </div>

          <div className="grid gap-4 lg:grid-cols-3">
            <Card title={<span className="inline-flex items-center gap-2"><IconActivity size={15} /> Jobs</span>}>
              {data.jobs.active.length === 0 && data.jobs.recent.length === 0 ? (
                <EmptyState className="py-8" icon={<IconGauge size={20} />} title="No jobs yet">
                  Indexing, media and other long tasks show their progress here.
                </EmptyState>
              ) : (
                <div aria-live="polite">
                  {data.jobs.active.length ? (
                    <ul aria-label="Running jobs">
                      {data.jobs.active.map((j) => (
                        <JobRow key={j.id} job={j} ws={ws.id} />
                      ))}
                    </ul>
                  ) : null}
                  {data.jobs.recent.length ? (
                    <>
                      <div className="px-2 pb-1 pt-2 text-xs font-semibold text-subtle">Recently finished</div>
                      <ul aria-label="Recently finished jobs">
                        {data.jobs.recent.map((j) => (
                          <JobRow key={j.id} job={j} ws={ws.id} />
                        ))}
                      </ul>
                    </>
                  ) : null}
                </div>
              )}
            </Card>
            <Card
              title={<span className="inline-flex items-center gap-2"><IconBook size={15} /> Knowledge</span>}
              action={
                <Link href={`/w/${ws.id}/knowledge`} className="text-xs">
                  Open
                </Link>
              }
            >
              <dl className="grid grid-cols-2 gap-3 p-2 text-sm">
                {(
                  [
                    ["Collections", data.knowledge.collections],
                    ["Documents", data.knowledge.documents],
                    ["Ready", data.knowledge.ready],
                    ["Indexing", data.knowledge.indexing],
                    ["Failed", data.knowledge.failed],
                    ["Passages", data.knowledge.chunks],
                  ] as const
                ).map(([k, v]) => (
                  <div key={k} className="rounded-lg bg-surface-2 px-3 py-2">
                    <dt className="text-xs text-muted">{k}</dt>
                    <dd className={`text-lg font-semibold tabular-nums ${k === "Failed" && v ? "text-danger" : ""}`}>
                      {k === "Failed" && v ? <IconAlert size={14} className="mr-1 inline" /> : null}
                      {formatNumber(v)}
                    </dd>
                  </div>
                ))}
              </dl>
            </Card>
            <UsageCard usage={usage} error={usageError} onRetry={loadUsage} />
          </div>
        </>
      )}
    </div>
  );
}

export function HomePage({ workspaceId }: { workspaceId: string }) {
  const ws = useRouteWorkspace(workspaceId);
  useEffect(() => {
    document.title = ws ? `${ws.name} · Home · Virelo` : "Home · Virelo";
  }, [ws]);
  return (
    <>
      <TopBar title={ws ? `${ws.name} · Home` : "Home"} />
      <div className="scroll-thin min-h-0 flex-1 overflow-y-auto">
        {ws ? (
          <Home ws={ws} />
        ) : (
          <div className="mx-auto flex w-full max-w-3xl flex-col gap-5 px-4 py-6 sm:px-6 sm:py-8">
            <Invitations />
            <EmptyState
              icon={<IconHome size={22} />}
              title="Workspace not found"
              action={
                <Link href="/" className="btn btn-primary">
                  Back to chat
                </Link>
              }
            >
              It may have been deleted, or you&apos;re no longer a member.
            </EmptyState>
          </div>
        )}
      </div>
    </>
  );
}

/** /home: the current workspace's home, or (without a workspace) invitations and the first steps. */
export function CurrentHome() {
  const { workspace } = useApp();
  if (workspace) return <HomePage workspaceId={workspace.id} />;
  return (
    <>
      <TopBar title="Home" />
      <div className="scroll-thin min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto flex w-full max-w-3xl flex-col gap-5 px-4 py-6 sm:px-6 sm:py-8">
          <h1 className="text-2xl font-bold tracking-tight">Welcome to Virelo</h1>
          <Invitations />
          <Onboarding workspace={null} />
        </div>
      </div>
    </>
  );
}

