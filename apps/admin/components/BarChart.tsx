// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useId, useMemo, useState } from "react";

export type BarDatum = { label: string; value: number };

/**
 * Single-series column chart (one value per day). The title names the series, so there is no legend. Each column
 * has a hover/focus tooltip with a hit target the full height of the plot, and the data is always available as a
 * table under "Show as table".
 */
export function BarChart({ title, data, format, height = 170, emptyLabel = "No data in this period." }: {
  title: string;
  data: BarDatum[];
  format: (v: number) => string;
  height?: number;
  emptyLabel?: string;
}) {
  const [active, setActive] = useState<number | null>(null);
  const id = useId();
  const max = useMemo(() => Math.max(0, ...data.map((d) => d.value)), [data]);
  const total = useMemo(() => data.reduce((a, d) => a + d.value, 0), [data]);
  const ticks = data.length > 1 ? [0, Math.floor((data.length - 1) / 2), data.length - 1] : [0];

  return (
    <figure className="card m-0 p-4" aria-labelledby={`${id}-t`}>
      <figcaption className="flex items-baseline justify-between gap-3">
        <span id={`${id}-t`} className="text-sm font-semibold">
          {title}
        </span>
        <span className="text-sm text-muted tabular-nums">Total {format(total)}</span>
      </figcaption>
      {max <= 0 ? (
        <p className="mt-3 text-sm text-muted">{emptyLabel}</p>
      ) : (
        <div className="mt-3">
          <div className="flex gap-2">
            <div className="flex w-14 shrink-0 flex-col justify-between text-right text-[0.7rem] text-subtle tabular-nums" style={{ height }} aria-hidden="true">
              <span>{format(max)}</span>
              <span>0</span>
            </div>
            <div className="relative min-w-0 flex-1" style={{ height }}>
              <div className="absolute inset-x-0 top-0 border-t border-dashed border-border" aria-hidden="true" />
              <div className="absolute inset-x-0 bottom-0 border-t border-border" aria-hidden="true" />
              <div className="absolute inset-0 flex items-end gap-[2px]" role="list" aria-label={title}>
                {data.map((d, i) => {
                  const pct = (d.value / max) * 100;
                  return (
                    <div
                      key={d.label}
                      role="listitem"
                      tabIndex={0}
                      aria-label={`${d.label}: ${format(d.value)}`}
                      className="group relative flex h-full min-w-0 flex-1 cursor-default items-end outline-none"
                      onMouseEnter={() => setActive(i)}
                      onMouseLeave={() => setActive((a) => (a === i ? null : a))}
                      onFocus={() => setActive(i)}
                      onBlur={() => setActive((a) => (a === i ? null : a))}
                    >
                      <div
                        className="w-full rounded-t-[4px] group-focus-visible:outline group-focus-visible:outline-2 group-focus-visible:outline-offset-1"
                        style={{
                          height: `${Math.max(pct, d.value > 0 ? 1.5 : 0)}%`,
                          background: active === i ? "var(--accent-hover)" : "var(--accent)",
                          outlineColor: "var(--ring)",
                        }}
                      />
                    </div>
                  );
                })}
              </div>
              {active !== null && data[active] ? (
                <div
                  className="pointer-events-none absolute -top-2 z-10 -translate-x-1/2 -translate-y-full whitespace-nowrap rounded-md border border-border bg-surface px-2 py-1 text-xs shadow-md"
                  style={{ left: `${((active + 0.5) / data.length) * 100}%` }}
                  role="status"
                >
                  <div className="text-muted">{data[active].label}</div>
                  <div className="font-semibold tabular-nums">{format(data[active].value)}</div>
                </div>
              ) : null}
            </div>
          </div>
          <div className="relative ml-16 mt-1 h-4 text-[0.7rem] text-subtle" aria-hidden="true">
            {ticks.map((t) => (
              <span
                key={t}
                className="absolute -translate-x-1/2 whitespace-nowrap"
                style={{ left: `${((t + 0.5) / data.length) * 100}%` }}
              >
                {data[t]?.label.slice(5)}
              </span>
            ))}
          </div>
        </div>
      )}
      <details className="mt-2 text-sm">
        <summary className="cursor-pointer text-muted">Show as table</summary>
        <div className="scroll-thin mt-2 max-h-56 overflow-auto">
          <table className="table">
            <thead>
              <tr>
                <th scope="col">Day</th>
                <th scope="col" className="text-right">
                  {title}
                </th>
              </tr>
            </thead>
            <tbody>
              {data.map((d) => (
                <tr key={d.label}>
                  <td>{d.label}</td>
                  <td className="text-right tabular-nums">{format(d.value)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </figure>
  );
}

/** Every day from `since` to today (UTC) as YYYY-MM-DD, so days without events show as zero. */
export function dayRange(sinceIso: string, days: number): string[] {
  const start = new Date(sinceIso);
  const out: string[] = [];
  for (let i = 0; i < days; i++) {
    const d = new Date(Date.UTC(start.getUTCFullYear(), start.getUTCMonth(), start.getUTCDate() + i));
    out.push(d.toISOString().slice(0, 10));
  }
  return out;
}
