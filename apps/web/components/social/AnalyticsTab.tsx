// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { api, errorMessage } from "@/lib/api";
import { formatDateTime, formatNumber } from "@/lib/format";
import type { Analytics } from "@/lib/social";
import { IconExternal } from "../icons";
import { EmptyState, ErrorState, LoadingState, Section } from "../ui";
import { IconHeart } from "./icons";
import { AccountLabel, PlatformMark } from "./shared";
import type { SocialCtx } from "./SocialPage";

const RANGES = [7, 30, 90] as const;

export function AnalyticsTab({ ctx }: { ctx: SocialCtx }) {
  const [days, setDays] = useState<(typeof RANGES)[number]>(30);
  const [data, setData] = useState<Analytics | null>(null);
  const [error, setError] = useState<string | null>(null);
  const byId = useMemo(() => Object.fromEntries(ctx.accounts.map((a) => [a.id, a])), [ctx.accounts]);

  const load = useCallback(async () => {
    setError(null);
    setData(null);
    try {
      setData(await api<Analytics>(`/workspaces/${ctx.ws.id}/social/analytics?days=${days}`));
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [ctx.ws.id, days]);

  useEffect(() => {
    load();
  }, [load]);

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-2">
        <div className="flex gap-1" role="group" aria-label="Period">
          {RANGES.map((d) => (
            <button key={d} type="button" className={`btn btn-sm ${days === d ? "btn-primary" : "btn-secondary"}`} aria-pressed={days === d} onClick={() => setDays(d)}>
              {d} days
            </button>
          ))}
        </div>
        <p className="hint ml-auto">Counts come from the platforms, read once a day (or on request from the queue). Dry runs are not counted.</p>
      </div>
      {error ? (
        <ErrorState message={error} onRetry={load} />
      ) : data === null ? (
        <LoadingState label="Loading engagement…" />
      ) : data.accounts.length === 0 ? (
        <EmptyState icon={<IconHeart size={22} />} title="Nothing published in this period">
          Engagement shows up here after posts are published.
        </EmptyState>
      ) : (
        <>
          <Section title="By account">
            <div className="overflow-x-auto">
              <table className="w-full min-w-[32rem] text-sm">
                <thead>
                  <tr className="text-left text-xs text-muted">
                    <th className="py-1.5 font-medium">Account</th>
                    <th className="py-1.5 text-right font-medium">Posts</th>
                    <th className="py-1.5 text-right font-medium">Likes</th>
                    <th className="py-1.5 text-right font-medium">Reposts</th>
                    <th className="py-1.5 text-right font-medium">Replies</th>
                    <th className="py-1.5 text-right font-medium">Views</th>
                  </tr>
                </thead>
                <tbody>
                  {data.accounts.map((r) => (
                    <tr key={r.account_id} className="border-t border-border">
                      <td className="py-2">{byId[r.account_id] ? <AccountLabel account={byId[r.account_id]} compact /> : "Removed account"}</td>
                      <td className="py-2 text-right tabular-nums">{formatNumber(r.posts)}</td>
                      <td className="py-2 text-right tabular-nums">{formatNumber(r.likes)}</td>
                      <td className="py-2 text-right tabular-nums">{formatNumber(r.reposts)}</td>
                      <td className="py-2 text-right tabular-nums">{formatNumber(r.replies)}</td>
                      <td className="py-2 text-right tabular-nums">{r.views ? formatNumber(r.views) : "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Section>
          <Section title="Top posts">
            <ol className="flex flex-col divide-y divide-border">
              {data.top.map((t) => (
                <li key={`${t.post_id}-${t.account_id}`} className="flex flex-wrap items-start gap-3 py-2.5 text-sm">
                  {t.platform ? <PlatformMark platform={t.platform} size={18} /> : null}
                  <div className="min-w-0 flex-1">
                    <p className="line-clamp-2">{t.text || "(no text)"}</p>
                    <p className="mt-0.5 text-xs text-muted">
                      {t.handle} · {formatDateTime(t.published_at)} · {t.metrics.likes ?? 0} likes, {t.metrics.reposts ?? 0} reposts, {t.metrics.replies ?? 0} replies
                    </p>
                  </div>
                  {t.url ? (
                    <a href={t.url} target="_blank" rel="noopener noreferrer" className="icon-btn" aria-label="Open the post on the platform">
                      <IconExternal size={16} />
                    </a>
                  ) : null}
                </li>
              ))}
            </ol>
          </Section>
        </>
      )}
    </div>
  );
}
