// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, errorMessage } from "@/lib/api";
import { formatDateTime, relativeTime } from "@/lib/format";
import { EDITABLE, TARGET_LABEL, totalMetrics, type PostStatus, type SocialPost } from "@/lib/social";
import type { Job } from "@/lib/types";
import { IconDownload, IconExternal, IconRefresh } from "../icons";
import { Alert, ConfirmDialog, Dialog, DropdownMenu, EmptyState, ErrorState, LoadingState } from "../ui";
import { IconCalendar, IconHeart, IconRepeat, IconReply } from "./icons";
import { AccountLabel, StatusBadge } from "./shared";
import type { SocialCtx } from "./SocialPage";

const FILTERS: { value: PostStatus | "all"; label: string }[] = [
  { value: "all", label: "All" },
  { value: "pending_approval", label: "Waiting for approval" },
  { value: "scheduled", label: "Scheduled" },
  { value: "publishing", label: "Publishing" },
  { value: "published", label: "Published" },
  { value: "failed", label: "Failed" },
  { value: "draft", label: "Drafts" },
];

function ReviewDialog({ post, approve, onClose, onDone }: {
  post: SocialPost | null;
  approve: boolean;
  onClose: () => void;
  onDone: () => Promise<void>;
}) {
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    setComment("");
    setBusy(false);
    setError(null);
  }, [post]);
  const submit = async () => {
    if (!post) return;
    setBusy(true);
    setError(null);
    try {
      await api(`/social/posts/${post.id}/${approve ? "approve" : "reject"}`, { body: { comment, version: post.version } });
      await onDone();
      onClose();
    } catch (e) {
      setError(errorMessage(e));
      setBusy(false);
    }
  };
  return (
    <Dialog
      open={post !== null}
      onClose={() => !busy && onClose()}
      title={approve ? "Approve this post?" : "Send this post back?"}
      description={approve ? "It will be published at its time (or now, if its time has passed)." : "It returns to drafts; the author sees your note."}
      footer={
        <>
          <button type="button" className="btn btn-secondary" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <button type="button" className={`btn ${approve ? "btn-primary" : "btn-danger"}`} onClick={submit} disabled={busy}>
            {busy ? <span className="spinner" aria-hidden="true" /> : null}
            {approve ? "Approve" : "Send back"}
          </button>
        </>
      }
    >
      {error ? <Alert kind="danger" className="mb-3">{error}</Alert> : null}
      <label className="label" htmlFor="review-note">
        Note for the author {approve ? "(optional)" : ""}
      </label>
      <textarea id="review-note" className="textarea min-h-20" value={comment} maxLength={2000} onChange={(e) => setComment(e.target.value)} />
    </Dialog>
  );
}

function PostCard({ ctx, post, focused, onChanged, onReview, onDelete, onError }: {
  ctx: SocialCtx;
  post: SocialPost;
  focused: boolean;
  onChanged: () => Promise<void>;
  onReview: (approve: boolean) => void;
  onDelete: () => void;
  onError: (m: string) => void;
}) {
  const ref = useRef<HTMLLIElement>(null);
  const [busy, setBusy] = useState(false);
  const byId = useMemo(() => Object.fromEntries(ctx.accounts.map((a) => [a.id, a])), [ctx.accounts]);
  useEffect(() => {
    if (focused) ref.current?.scrollIntoView({ block: "center" });
  }, [focused]);

  const run = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    try {
      await fn();
      await onChanged();
    } catch (e) {
      onError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };
  const editable = ctx.writable && EDITABLE.includes(post.status);
  const m = totalMetrics(post);
  const name = (id: string | null) => (id ? ctx.people[id] ?? "a former member" : null);

  return (
    <li ref={ref} className={`card p-4 ${focused ? "ring-2 ring-accent" : ""}`}>
      <div className="flex flex-wrap items-start gap-3">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2 text-xs text-muted">
            <StatusBadge status={post.status} />
            {post.dry_run ? <span className="badge">Dry run</span> : null}
            {post.via_api ? <span className="badge badge-teal">From an automation</span> : null}
            <span>
              {post.published_at
                ? `Published ${formatDateTime(post.published_at)}`
                : post.scheduled_at
                  ? `${post.status === "draft" ? "Planned for" : "For"} ${formatDateTime(post.scheduled_at)}`
                  : `Created ${relativeTime(post.created_at)}`}
            </span>
            {name(post.submitted_by) ? <span>by {name(post.submitted_by)}</span> : null}
            {post.reviewed_by && post.reviewed_at ? <span>· reviewed by {name(post.reviewed_by)}</span> : null}
          </div>
          <p className="mt-2 line-clamp-4 whitespace-pre-wrap text-sm">{post.body || "(no text)"}</p>
          {post.review_comment ? <p className="mt-1 text-xs text-muted">Reviewer: {post.review_comment}</p> : null}
          {post.error ? <p className="mt-1 text-sm text-danger">{post.error}</p> : null}
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          {ctx.manager && post.status === "pending_approval" ? (
            <>
              <button type="button" className="btn btn-primary btn-sm" disabled={busy} onClick={() => onReview(true)}>
                Approve
              </button>
              <button type="button" className="btn btn-secondary btn-sm" disabled={busy} onClick={() => onReview(false)}>
                Send back
              </button>
            </>
          ) : null}
          {editable ? (
            <button type="button" className="btn btn-secondary btn-sm" onClick={() => ctx.edit(post.id)}>
              Edit
            </button>
          ) : null}
          {ctx.writable && post.status === "failed" ? (
            <button type="button" className="btn btn-secondary btn-sm" disabled={busy} onClick={() => run(() => api(`/social/posts/${post.id}/retry`, { method: "POST" }))}>
              <IconRefresh size={14} /> Retry failed accounts
            </button>
          ) : null}
          <DropdownMenu label={`More actions for this post`} align="right" triggerClassName="btn btn-ghost btn-sm" trigger="More">
            {(close) => (
              <>
                {!editable ? (
                  <button type="button" role="menuitem" className="menu-item" onClick={() => { close(); ctx.edit(post.id); }}>
                    View
                  </button>
                ) : null}
                {ctx.writable && (post.status === "scheduled" || post.status === "pending_approval" || (post.status === "publishing" && post.targets.every((t) => t.status === "pending"))) ? (
                  <button type="button" role="menuitem" className="menu-item" onClick={() => { close(); run(() => api(`/social/posts/${post.id}/unschedule`, { method: "POST" })); }}>
                    Unschedule (back to draft)
                  </button>
                ) : null}
                {ctx.writable ? (
                  <button type="button" role="menuitem" className="menu-item" onClick={() => { close(); run(async () => { const p = await api<SocialPost>(`/social/posts/${post.id}/duplicate`, { method: "POST" }); ctx.edit(p.id); }); }}>
                    Duplicate
                  </button>
                ) : null}
                {(post.status === "published" || post.status === "failed") && !post.dry_run ? (
                  <button type="button" role="menuitem" className="menu-item" onClick={() => { close(); run(() => api<Job>(`/social/posts/${post.id}/metrics`, { method: "POST" })); }}>
                    Refresh engagement
                  </button>
                ) : null}
                <a role="menuitem" className="menu-item" href={`/api/social/posts/${post.id}/package`} onClick={close}>
                  <IconDownload size={14} /> Download publishing package
                </a>
                {ctx.writable && post.status !== "publishing" ? (
                  <button type="button" role="menuitem" className="menu-item menu-item-danger" onClick={() => { close(); onDelete(); }}>
                    Delete
                  </button>
                ) : null}
              </>
            )}
          </DropdownMenu>
        </div>
      </div>
      {post.targets.length ? (
        <ul className="mt-3 flex flex-col gap-1.5 border-t border-border pt-3">
          {post.targets.map((t) => {
            const a = byId[t.account_id];
            return (
              <li key={t.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm">
                {a ? <AccountLabel account={a} compact /> : <span className="text-muted">Removed account</span>}
                <span className={`text-xs ${t.status === "failed" ? "text-danger" : t.status === "published" ? "text-success" : "text-muted"}`}>
                  {TARGET_LABEL[t.status]}
                  {t.attempts > 1 ? ` after ${t.attempts} attempts` : ""}
                </span>
                {t.url ? (
                  <a href={t.url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-xs text-accent underline">
                    Open <IconExternal size={12} />
                  </a>
                ) : null}
                {t.status === "published" && !post.dry_run ? (
                  <span className="inline-flex items-center gap-2 text-xs text-muted" aria-label={`${t.metrics.likes ?? 0} likes, ${t.metrics.reposts ?? 0} reposts, ${t.metrics.replies ?? 0} replies`}>
                    <span className="inline-flex items-center gap-0.5"><IconHeart size={12} /> {t.metrics.likes ?? 0}</span>
                    <span className="inline-flex items-center gap-0.5"><IconRepeat size={12} /> {t.metrics.reposts ?? 0}</span>
                    <span className="inline-flex items-center gap-0.5"><IconReply size={12} /> {t.metrics.replies ?? 0}</span>
                  </span>
                ) : null}
                {t.error && t.status !== "published" ? <span className="basis-full pl-7 text-xs text-danger">{t.error}</span> : null}
              </li>
            );
          })}
        </ul>
      ) : null}
      {post.status === "published" && !post.dry_run && post.targets.length > 1 ? (
        <p className="mt-2 text-xs text-muted">
          In total: {m.likes} likes, {m.reposts} reposts, {m.replies} replies
        </p>
      ) : null}
    </li>
  );
}

export function QueueTab({ ctx, initialStatus, focus }: { ctx: SocialCtx; initialStatus: string | null; focus: string | null }) {
  const [filter, setFilter] = useState<PostStatus | "all">(
    FILTERS.some((f) => f.value === initialStatus) ? (initialStatus as PostStatus) : "all",
  );
  const [posts, setPosts] = useState<SocialPost[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [review, setReview] = useState<{ post: SocialPost; approve: boolean } | null>(null);
  const [deleting, setDeleting] = useState<SocialPost | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const q = filter === "all" ? "" : `?status=${filter}`;
      setPosts(await api<SocialPost[]>(`/workspaces/${ctx.ws.id}/social/posts${q}`));
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [ctx.ws.id, filter]);

  useEffect(() => {
    setPosts(null);
    load();
  }, [load]);

  // Keep moving posts fresh while something is about to publish.
  const busy = (posts ?? []).some(
    (p) => p.status === "publishing" || (p.status === "scheduled" && p.scheduled_at && new Date(p.scheduled_at).getTime() - Date.now() < 10 * 60_000),
  );
  useEffect(() => {
    if (!busy) return;
    const t = setInterval(load, 5000);
    return () => clearInterval(t);
  }, [busy, load]);

  const refresh = async () => {
    await load();
    await ctx.reload();
  };

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap gap-1.5" role="group" aria-label="Filter posts by status">
        {FILTERS.map((f) => (
          <button key={f.value} type="button" className={`btn btn-sm ${filter === f.value ? "btn-primary" : "btn-secondary"}`} aria-pressed={filter === f.value} onClick={() => setFilter(f.value)}>
            {f.label}
            {f.value !== "all" && ctx.settings.counts?.[f.value] ? <span className="ml-1 opacity-70">{ctx.settings.counts[f.value]}</span> : null}
          </button>
        ))}
      </div>
      {actionError ? (
        <Alert kind="danger" action={<button type="button" className="btn btn-ghost btn-sm" onClick={() => setActionError(null)}>Dismiss</button>}>
          {actionError}
        </Alert>
      ) : null}
      {error ? (
        <ErrorState message={error} onRetry={load} />
      ) : posts === null ? (
        <LoadingState label="Loading posts…" />
      ) : posts.length === 0 ? (
        <EmptyState
          icon={<IconCalendar size={22} />}
          title={filter === "all" ? "No posts yet" : "Nothing here"}
          action={
            ctx.writable ? (
              <button type="button" className="btn btn-primary" onClick={() => ctx.edit(null)}>
                Write a post
              </button>
            ) : null
          }
        >
          {filter === "pending_approval" ? "No post is waiting for approval." : "Posts you write, schedule and publish appear here."}
        </EmptyState>
      ) : (
        <ul className="flex flex-col gap-3">
          {posts.map((p) => (
            <PostCard
              key={p.id}
              ctx={ctx}
              post={p}
              focused={p.id === focus}
              onChanged={refresh}
              onReview={(approve) => setReview({ post: p, approve })}
              onDelete={() => setDeleting(p)}
              onError={setActionError}
            />
          ))}
        </ul>
      )}
      <ReviewDialog post={review?.post ?? null} approve={review?.approve ?? true} onClose={() => setReview(null)} onDone={refresh} />
      <ConfirmDialog
        open={deleting !== null}
        onClose={() => setDeleting(null)}
        onConfirm={async () => {
          if (!deleting) return;
          await api(`/social/posts/${deleting.id}`, { method: "DELETE" });
          await refresh();
        }}
        title="Delete this post?"
        confirmLabel="Delete"
        danger
      >
        It is removed from Virelo. Anything already published stays on the platforms.
      </ConfirmDialog>
    </div>
  );
}
