// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { Fragment, useCallback, useEffect, useId, useRef, useState, type ReactNode } from "react";
import { api, errorMessage } from "@/lib/api";
import { useApp } from "@/lib/app-context";
import {
  MENTION_RE,
  mentionToken,
  personLabel,
  type Comment,
  type CommentTargetType,
  type Person,
  type Thread,
  type ThreadList,
} from "@/lib/collab";
import { formatDateTime, relativeTime } from "@/lib/format";
import { IconPencil, IconTrash } from "../icons";
import { Alert, Avatar, ConfirmDialog, EmptyState, ErrorState } from "../ui";
import { IconComment, IconReply } from "./icons";

/* ------------------------------------------------------------------ body rendering */

/** Plain text with `@[Name](id)` tokens shown as mention chips. Never interpreted as HTML or Markdown. */
export function CommentBody({ body, meId }: { body: string; meId?: string }) {
  const out: ReactNode[] = [];
  let last = 0;
  for (const m of body.matchAll(MENTION_RE)) {
    const at = m.index ?? 0;
    if (at > last) out.push(<Fragment key={`t${last}`}>{body.slice(last, at)}</Fragment>);
    out.push(
      <span
        key={`m${at}`}
        className={`rounded px-1 font-medium ${m[2] === meId ? "bg-accent text-white" : "bg-accent-soft text-accent-soft-fg"}`}
      >
        @{m[1]}
      </span>,
    );
    last = at + m[0].length;
  }
  if (last < body.length) out.push(<Fragment key={`t${last}`}>{body.slice(last)}</Fragment>);
  return <div className="whitespace-pre-wrap break-words text-sm">{out}</div>;
}

/* ------------------------------------------------------------------ composer with @mentions */

const TRIGGER = /(^|\s)@([^\s@[\]()]{0,40})$/;

function MentionComposer({ workspaceId, initial = "", placeholder, submitLabel, onSubmit, onCancel, autoFocus = false, label }: {
  workspaceId: string;
  initial?: string;
  placeholder: string;
  submitLabel: string;
  onSubmit: (body: string) => Promise<void>;
  onCancel?: () => void;
  autoFocus?: boolean;
  label: string;
}) {
  const [text, setText] = useState(initial);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState<string | null>(null);
  const [people, setPeople] = useState<Person[]>([]);
  const [active, setActive] = useState(0);
  const ref = useRef<HTMLTextAreaElement>(null);
  const listId = useId();
  const req = useRef(0);

  useEffect(() => {
    if (autoFocus) {
      const el = ref.current;
      el?.focus();
      el?.setSelectionRange(el.value.length, el.value.length);
    }
  }, [autoFocus]);

  useEffect(() => {
    if (query === null) {
      setPeople([]);
      return;
    }
    const id = ++req.current;
    const t = setTimeout(async () => {
      try {
        const r = await api<Person[]>(`/workspaces/${workspaceId}/mentionable?q=${encodeURIComponent(query)}`);
        if (id === req.current) {
          setPeople(r);
          setActive(0);
        }
      } catch {
        if (id === req.current) setPeople([]);
      }
    }, 150);
    return () => clearTimeout(t);
  }, [query, workspaceId]);

  const detect = (value: string, caret: number) => {
    const m = TRIGGER.exec(value.slice(0, caret));
    setQuery(m ? m[2] : null);
  };

  const pick = (p: Person) => {
    const el = ref.current;
    if (!el) return;
    const caret = el.selectionStart ?? text.length;
    const before = text.slice(0, caret);
    const m = TRIGGER.exec(before);
    if (!m) return;
    const start = caret - m[2].length - 1;
    const token = `${mentionToken(p)} `;
    const next = text.slice(0, start) + token + text.slice(caret);
    setText(next);
    setQuery(null);
    requestAnimationFrame(() => {
      el.focus();
      const pos = start + token.length;
      el.setSelectionRange(pos, pos);
    });
  };

  const submit = async () => {
    const body = text.trim();
    if (!body || busy) return;
    setBusy(true);
    setError(null);
    try {
      await onSubmit(body);
      setText("");
      setQuery(null);
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  const open = query !== null && people.length > 0;
  const onKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (open) {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        setActive((a) => (a + 1) % people.length);
        return;
      }
      if (e.key === "ArrowUp") {
        e.preventDefault();
        setActive((a) => (a - 1 + people.length) % people.length);
        return;
      }
      if (e.key === "Enter" || e.key === "Tab") {
        e.preventDefault();
        pick(people[active]);
        return;
      }
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        setQuery(null);
        return;
      }
    }
    if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) {
      e.preventDefault();
      submit();
    } else if (e.key === "Escape" && onCancel) {
      e.preventDefault();
      e.stopPropagation();
      onCancel();
    }
  };

  return (
    <div className="flex flex-col gap-2">
      <div className="relative">
        <textarea
          ref={ref}
          className="input min-h-[4.5rem] resize-y py-2 text-sm"
          rows={3}
          value={text}
          placeholder={placeholder}
          aria-label={label}
          maxLength={10000}
          role="combobox"
          aria-autocomplete="list"
          aria-expanded={open}
          aria-controls={open ? listId : undefined}
          aria-activedescendant={open ? `${listId}-${active}` : undefined}
          onChange={(e) => {
            setText(e.target.value);
            detect(e.target.value, e.target.selectionStart ?? e.target.value.length);
          }}
          onClick={(e) => detect(text, e.currentTarget.selectionStart ?? text.length)}
          onBlur={() => setTimeout(() => setQuery(null), 150)}
          onKeyDown={onKeyDown}
          disabled={busy}
        />
        {open ? (
          <ul id={listId} role="listbox" aria-label="Mention a member" className="menu absolute inset-x-0 top-full z-30 mt-1 max-h-56 overflow-y-auto">
            {people.map((p, i) => (
              <li
                key={p.id}
                id={`${listId}-${i}`}
                role="option"
                aria-selected={i === active}
                className={`menu-item cursor-pointer ${i === active ? "bg-surface-3" : ""}`}
                onMouseDown={(e) => {
                  e.preventDefault();
                  pick(p);
                }}
                onMouseEnter={() => setActive(i)}
              >
                <Avatar name={p.name} email={p.email} size={22} />
                <span className="min-w-0 flex-1 truncate">
                  {personLabel(p)} <span className="text-xs text-muted">{p.email}</span>
                </span>
              </li>
            ))}
          </ul>
        ) : null}
      </div>
      {error ? <Alert kind="danger">{error}</Alert> : null}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-xs text-subtle">Type @ to mention someone. Ctrl+Enter to send.</span>
        <div className="flex gap-2">
          {onCancel ? (
            <button type="button" className="btn btn-ghost btn-sm" onClick={onCancel} disabled={busy}>
              Cancel
            </button>
          ) : null}
          <button type="button" className="btn btn-primary btn-sm" onClick={submit} disabled={busy || !text.trim()} aria-busy={busy}>
            {busy ? <span className="spinner" aria-hidden="true" /> : null}
            {submitLabel}
          </button>
        </div>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ a single comment */

function CommentItem({ c, workspaceId, meId, canModerate, highlight, onChanged, onDelete, onReply }: {
  c: Comment;
  workspaceId: string;
  meId: string;
  canModerate: boolean;
  highlight: boolean;
  onChanged: (c: Comment) => void;
  onDelete: (c: Comment) => void;
  onReply?: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const mine = c.author?.id === meId;

  useEffect(() => {
    if (highlight) ref.current?.scrollIntoView({ block: "center", behavior: "smooth" });
  }, [highlight]);

  return (
    <div
      ref={ref}
      id={`comment-${c.id}`}
      className={`flex gap-2.5 rounded-lg p-2 ${highlight ? "bg-accent-soft/50 ring-1 ring-accent" : ""}`}
    >
      <span className="mt-0.5">
        {c.author ? <Avatar name={c.author.name} email={c.author.email} size={28} /> : <Avatar email="?" size={28} />}
      </span>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-baseline gap-x-2 text-xs">
          <span className="text-sm font-semibold">{personLabel(c.author)}</span>
          <time className="text-subtle" dateTime={c.created_at ?? undefined} title={formatDateTime(c.created_at)}>
            {relativeTime(c.created_at)}
          </time>
          {c.edited_at && !c.deleted ? <span className="text-subtle" title={`Edited ${formatDateTime(c.edited_at)}`}>(edited)</span> : null}
        </div>
        {c.deleted ? (
          <p className="text-sm italic text-muted">This comment was deleted.</p>
        ) : editing ? (
          <div className="mt-1">
            <MentionComposer
              workspaceId={workspaceId}
              initial={c.body}
              placeholder="Edit your comment"
              label="Edit comment"
              submitLabel="Save"
              autoFocus
              onCancel={() => setEditing(false)}
              onSubmit={async (body) => {
                const r = await api<Comment>(`/comments/${c.id}`, { method: "PATCH", body: { body } });
                onChanged(r);
                setEditing(false);
              }}
            />
          </div>
        ) : (
          <CommentBody body={c.body} meId={meId} />
        )}
        {!c.deleted && !editing ? (
          <div className="mt-1 flex flex-wrap gap-1">
            {onReply ? (
              <button type="button" className="btn btn-ghost btn-sm h-7 px-2 text-xs" onClick={onReply}>
                <IconReply size={13} /> Reply
              </button>
            ) : null}
            {mine ? (
              <button type="button" className="btn btn-ghost btn-sm h-7 px-2 text-xs" onClick={() => setEditing(true)}>
                <IconPencil size={13} /> Edit
              </button>
            ) : null}
            {mine || canModerate ? (
              <button type="button" className="btn btn-ghost btn-sm h-7 px-2 text-xs text-danger" onClick={() => onDelete(c)}>
                <IconTrash size={13} /> Delete
              </button>
            ) : null}
          </div>
        ) : null}
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ panel */

/**
 * Comment threads on a conversation (optionally one message), a file or a knowledge document. Members read them;
 * owners, admins and members write; authors edit and delete their own; owners and admins can remove any.
 */
export function CommentsPanel({ workspaceId, targetType, targetId, messageId, highlightId, onCount, onOpenMessage, emptyHint }: {
  workspaceId: string;
  targetType: CommentTargetType;
  targetId: string;
  messageId?: string | null;
  highlightId?: string | null;
  onCount?: (n: number) => void;
  /** Shown on message threads when listing a whole conversation. */
  onOpenMessage?: (messageId: string) => void;
  emptyHint?: string;
}) {
  const { me } = useApp();
  const [data, setData] = useState<ThreadList | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [replyTo, setReplyTo] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<Comment | null>(null);
  const req = useRef(0);
  const countRef = useRef(onCount);
  countRef.current = onCount;

  const load = useCallback(async () => {
    const id = ++req.current;
    setError(null);
    try {
      const p = new URLSearchParams({ target_type: targetType, target_id: targetId });
      if (messageId) p.set("message_id", messageId);
      const r = await api<ThreadList>(`/comments?${p}`);
      if (id !== req.current) return;
      setData(r);
      countRef.current?.(r.count);
    } catch (e) {
      if (id === req.current) setError(errorMessage(e));
    }
  }, [targetType, targetId, messageId]);

  useEffect(() => {
    setData(null);
    setReplyTo(null);
    load();
  }, [load]);

  const post = async (body: string, parentId: string | null) => {
    await api<Comment>("/comments", {
      method: "POST",
      body: { target_type: targetType, target_id: targetId, message_id: parentId ? null : (messageId ?? null), parent_id: parentId, body },
    });
    setReplyTo(null);
    await load();
  };

  const replace = (c: Comment) =>
    setData((d) =>
      d
        ? {
            ...d,
            threads: d.threads.map((t) =>
              t.id === c.id ? { ...t, ...c } : { ...t, replies: t.replies.map((r) => (r.id === c.id ? c : r)) },
            ),
          }
        : d,
    );

  const meId = me?.user.id ?? "";

  if (error) return <ErrorState title="Couldn't load comments" message={error} onRetry={load} />;
  if (!data)
    return (
      <div className="space-y-3 p-1" role="status" aria-label="Loading comments">
        {[0, 1].map((i) => (
          <div key={i} className="skeleton h-14" />
        ))}
      </div>
    );

  return (
    <div className="flex flex-col gap-4">
      {data.threads.length === 0 ? (
        <EmptyState icon={<IconComment size={20} />} title="No comments yet" className="py-6">
          {data.can_comment ? (emptyHint ?? "Start a thread. Mention a member with @ to notify them.") : "Nobody has commented here yet."}
        </EmptyState>
      ) : (
        <ul className="flex flex-col gap-3" aria-label="Comment threads">
          {data.threads.map((t: Thread) => (
            <li key={t.id} className="rounded-xl border border-border bg-surface p-1.5">
              {!messageId && t.message_id && onOpenMessage ? (
                <button
                  type="button"
                  className="btn btn-ghost btn-sm mb-0.5 h-6 px-2 text-xs text-muted"
                  onClick={() => onOpenMessage(t.message_id as string)}
                >
                  On a message: show it
                </button>
              ) : null}
              <CommentItem
                c={t}
                workspaceId={workspaceId}
                meId={meId}
                canModerate={data.can_moderate}
                highlight={highlightId === t.id}
                onChanged={replace}
                onDelete={setDeleting}
                onReply={data.can_comment ? () => setReplyTo(t.id) : undefined}
              />
              {t.replies.length ? (
                <ul className="ml-7 flex flex-col gap-1 border-l border-border pl-2" aria-label="Replies">
                  {t.replies.map((r) => (
                    <li key={r.id}>
                      <CommentItem
                        c={r}
                        workspaceId={workspaceId}
                        meId={meId}
                        canModerate={data.can_moderate}
                        highlight={highlightId === r.id}
                        onChanged={replace}
                        onDelete={setDeleting}
                      />
                    </li>
                  ))}
                </ul>
              ) : null}
              {replyTo === t.id ? (
                <div className="ml-7 mt-1 border-l border-border pb-1 pl-3 pr-1">
                  <MentionComposer
                    workspaceId={workspaceId}
                    placeholder={`Reply to ${personLabel(t.author)}`}
                    label="Reply"
                    submitLabel="Reply"
                    autoFocus
                    onCancel={() => setReplyTo(null)}
                    onSubmit={(body) => post(body, t.id)}
                  />
                </div>
              ) : null}
            </li>
          ))}
        </ul>
      )}
      {data.can_comment ? (
        <MentionComposer
          key={`${targetId}:${messageId ?? ""}`}
          workspaceId={workspaceId}
          placeholder={messageId ? "Comment on this message" : "Add a comment"}
          label="New comment"
          submitLabel="Comment"
          onSubmit={(body) => post(body, null)}
        />
      ) : (
        <p className="text-xs text-muted">Viewers can read comments but not write them.</p>
      )}
      <ConfirmDialog
        open={deleting !== null}
        onClose={() => setDeleting(null)}
        title="Delete comment?"
        confirmLabel="Delete"
        danger
        onConfirm={async () => {
          if (!deleting) return;
          await api(`/comments/${deleting.id}`, { method: "DELETE" });
          await load();
        }}
      >
        {deleting && deleting.author?.id !== meId
          ? "You are removing someone else's comment as a workspace admin. This is recorded in the audit log."
          : "The comment is removed for everyone. Replies to it stay."}
      </ConfirmDialog>
    </div>
  );
}
