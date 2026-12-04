// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useCallback, useEffect, useMemo, useState, type DragEvent } from "react";
import { api, errorMessage } from "@/lib/api";
import { dayKey, EDITABLE, fromLocalInput, postTime, STATUS_LABEL, toLocalInput, type SocialPost } from "@/lib/social";
import { IconChevronRight, IconPlus } from "../icons";
import { Alert, Dialog, ErrorState, LoadingState } from "../ui";
import { PlatformMark } from "./shared";
import type { SocialCtx } from "./SocialPage";

type View = "month" | "week";
const WEEKDAYS = Array.from({ length: 7 }, (_, i) =>
  new Date(2024, 0, 1 + i).toLocaleDateString(undefined, { weekday: "short" }),
); // 2024-01-01 is a Monday

function startOfWeek(d: Date): Date {
  const x = new Date(d.getFullYear(), d.getMonth(), d.getDate());
  x.setDate(x.getDate() - ((x.getDay() + 6) % 7)); // weeks start on Monday
  return x;
}

function range(view: View, anchor: Date): { start: Date; days: Date[] } {
  const start = view === "week" ? startOfWeek(anchor) : startOfWeek(new Date(anchor.getFullYear(), anchor.getMonth(), 1));
  const count = view === "week" ? 7 : 42;
  return { start, days: Array.from({ length: count }, (_, i) => new Date(start.getFullYear(), start.getMonth(), start.getDate() + i)) };
}

const CHIP: Record<string, string> = {
  draft: "border-border bg-surface",
  pending_approval: "border-warning/60 bg-warning-soft",
  scheduled: "border-info/50 bg-info-soft",
  publishing: "border-accent/60 bg-accent-soft",
  published: "border-success/50 bg-success-soft",
  failed: "border-danger/60 bg-danger-soft",
};

export function CalendarTab({ ctx }: { ctx: SocialCtx }) {
  const [view, setView] = useState<View>("month");
  const [anchor, setAnchor] = useState(() => new Date());
  const [posts, setPosts] = useState<SocialPost[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [moveError, setMoveError] = useState<string | null>(null);
  const [moving, setMoving] = useState<SocialPost | null>(null);
  const [dragOver, setDragOver] = useState<string | null>(null);
  const { start, days } = useMemo(() => range(view, anchor), [view, anchor]);
  const byAccount = useMemo(() => Object.fromEntries(ctx.accounts.map((a) => [a.id, a])), [ctx.accounts]);

  const load = useCallback(async () => {
    setError(null);
    const end = new Date(days[days.length - 1]);
    end.setDate(end.getDate() + 1);
    try {
      const q = new URLSearchParams({ start: start.toISOString(), end: end.toISOString(), limit: "500" });
      setPosts(await api<SocialPost[]>(`/workspaces/${ctx.ws.id}/social/posts?${q}`));
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [ctx.ws.id, start, days]);

  useEffect(() => {
    load();
  }, [load]);

  const grouped = useMemo(() => {
    const out: Record<string, SocialPost[]> = {};
    for (const p of posts ?? []) {
      const t = postTime(p);
      if (!t) continue;
      (out[dayKey(new Date(t))] ??= []).push(p);
    }
    return out;
  }, [posts]);

  const movable = (p: SocialPost) => ctx.writable && EDITABLE.includes(p.status);

  const reschedule = async (p: SocialPost, at: Date) => {
    setMoveError(null);
    try {
      await api(`/social/posts/${p.id}/reschedule`, { body: { scheduled_at: at.toISOString() } });
      await load();
    } catch (e) {
      setMoveError(errorMessage(e));
    }
  };

  const onDrop = (e: DragEvent, day: Date) => {
    e.preventDefault();
    setDragOver(null);
    const id = e.dataTransfer.getData("text/x-social-post");
    const p = posts?.find((x) => x.id === id);
    if (!p || !p.scheduled_at) return;
    const old = new Date(p.scheduled_at);
    const at = new Date(day.getFullYear(), day.getMonth(), day.getDate(), old.getHours(), old.getMinutes());
    if (dayKey(at) !== dayKey(old)) reschedule(p, at);
  };

  const step = (dir: number) => {
    const d = new Date(anchor);
    if (view === "week") d.setDate(d.getDate() + 7 * dir);
    else d.setMonth(d.getMonth() + dir, 1);
    setAnchor(d);
  };

  const title =
    view === "month"
      ? anchor.toLocaleDateString(undefined, { month: "long", year: "numeric" })
      : `${days[0].toLocaleDateString(undefined, { day: "numeric", month: "short" })} – ${days[6].toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" })}`;
  const today = dayKey(new Date());

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2">
        <div className="flex items-center gap-1">
          <button type="button" className="icon-btn" onClick={() => step(-1)} aria-label={view === "month" ? "Previous month" : "Previous week"}>
            <IconChevronRight size={18} className="rotate-180" />
          </button>
          <button type="button" className="btn btn-secondary btn-sm" onClick={() => setAnchor(new Date())}>
            Today
          </button>
          <button type="button" className="icon-btn" onClick={() => step(1)} aria-label={view === "month" ? "Next month" : "Next week"}>
            <IconChevronRight size={18} />
          </button>
        </div>
        <h2 className="text-base font-semibold" aria-live="polite">
          {title}
        </h2>
        <div className="ml-auto flex gap-1" role="group" aria-label="Calendar view">
          {(["month", "week"] as const).map((v) => (
            <button key={v} type="button" className={`btn btn-sm ${view === v ? "btn-primary" : "btn-secondary"}`} aria-pressed={view === v} onClick={() => setView(v)}>
              {v === "month" ? "Month" : "Week"}
            </button>
          ))}
        </div>
      </div>
      {ctx.writable ? <p className="hint">Drag a scheduled post to another day to move it (it keeps its time), or use “Move” on a post.</p> : null}
      {moveError ? <Alert kind="danger">{moveError}</Alert> : null}
      {error ? (
        <ErrorState message={error} onRetry={load} />
      ) : posts === null ? (
        <LoadingState label="Loading the calendar…" />
      ) : (
        <div className="overflow-x-auto">
          <div className="grid min-w-[44rem] grid-cols-7 gap-px overflow-hidden rounded-xl border border-border bg-border">
            {WEEKDAYS.map((d) => (
              <div key={d} className="bg-surface-2 px-2 py-1.5 text-xs font-semibold text-muted">
                {d}
              </div>
            ))}
            {days.map((day) => {
              const key = dayKey(day);
              const inMonth = view === "week" || day.getMonth() === anchor.getMonth();
              const list = (grouped[key] ?? []).sort((a, b) => (postTime(a) ?? "").localeCompare(postTime(b) ?? ""));
              return (
                <div
                  key={key}
                  className={`flex flex-col gap-1 bg-surface p-1.5 ${view === "week" ? "min-h-64" : "min-h-28"} ${inMonth ? "" : "opacity-60"} ${dragOver === key ? "ring-2 ring-inset ring-accent" : ""}`}
                  onDragOver={(e) => {
                    if (!e.dataTransfer.types.includes("text/x-social-post")) return;
                    e.preventDefault();
                    setDragOver(key);
                  }}
                  onDragLeave={() => setDragOver((k) => (k === key ? null : k))}
                  onDrop={(e) => onDrop(e, day)}
                >
                  <div className="flex items-center justify-between">
                    <span className={`text-xs ${key === today ? "rounded-full bg-accent px-1.5 font-semibold text-accent-contrast" : "text-muted"}`}>{day.getDate()}</span>
                    {ctx.writable && key >= today ? (
                      <button
                        type="button"
                        className="icon-btn h-6 w-6 opacity-60 hover:opacity-100"
                        aria-label={`New post on ${day.toLocaleDateString()}`}
                        onClick={() => ctx.edit(null, new Date(day.getFullYear(), day.getMonth(), day.getDate(), key === today ? Math.min(23, new Date().getHours() + 1) : 10, 0).toISOString())}
                      >
                        <IconPlus size={14} />
                      </button>
                    ) : null}
                  </div>
                  {list.map((p) => {
                    const t = postTime(p);
                    const plats = [...new Set(p.targets.map((x) => byAccount[x.account_id]?.platform).filter(Boolean))];
                    return (
                      <div
                        key={p.id}
                        draggable={movable(p) && Boolean(p.scheduled_at)}
                        onDragStart={(e) => {
                          e.dataTransfer.setData("text/x-social-post", p.id);
                          e.dataTransfer.effectAllowed = "move";
                        }}
                        className={`group rounded-md border px-1.5 py-1 text-xs ${CHIP[p.status]} ${movable(p) ? "cursor-grab" : ""}`}
                      >
                        <button type="button" className="block w-full text-left" onClick={() => ctx.edit(p.id)} aria-label={`${STATUS_LABEL[p.status]} post at ${t ? new Date(t).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : ""}: ${p.body.slice(0, 60)}`}>
                          <span className="flex items-center gap-1">
                            <span className="tabular-nums text-muted">{t ? new Date(t).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : ""}</span>
                            {plats.map((k) => (k ? <PlatformMark key={k} platform={k} size={12} /> : null))}
                            {p.dry_run ? <span className="text-muted">dry</span> : null}
                          </span>
                          <span className="line-clamp-2">{p.body || "(no text)"}</span>
                        </button>
                        {movable(p) ? (
                          <button type="button" className="mt-0.5 text-[0.7rem] text-muted underline opacity-0 focus:opacity-100 group-hover:opacity-100" onClick={() => setMoving(p)}>
                            Move
                          </button>
                        ) : null}
                      </div>
                    );
                  })}
                </div>
              );
            })}
          </div>
        </div>
      )}
      <MoveDialog post={moving} onClose={() => setMoving(null)} onMove={reschedule} />
    </div>
  );
}

function MoveDialog({ post, onClose, onMove }: { post: SocialPost | null; onClose: () => void; onMove: (p: SocialPost, at: Date) => Promise<void> }) {
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (post) setValue(toLocalInput(post.scheduled_at));
    setBusy(false);
  }, [post]);
  const iso = fromLocalInput(value);
  return (
    <Dialog
      open={post !== null}
      onClose={() => !busy && onClose()}
      title="Move post"
      footer={
        <>
          <button type="button" className="btn btn-secondary" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <button
            type="button"
            className="btn btn-primary"
            disabled={!iso || busy}
            onClick={async () => {
              if (!post || !iso) return;
              setBusy(true);
              await onMove(post, new Date(iso));
              onClose();
            }}
          >
            Move
          </button>
        </>
      }
    >
      <label className="label" htmlFor="move-at">
        New date and time (your time zone)
      </label>
      <input id="move-at" type="datetime-local" className="input" value={value} onChange={(e) => setValue(e.target.value)} />
    </Dialog>
  );
}
