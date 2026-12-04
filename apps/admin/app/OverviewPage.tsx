// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import type { ReactNode } from "react";
import { IconExternal, IconInfo, IconMonitor, IconRefresh } from "@/components/icons";
import { Alert, EmptyState, ErrorState, PageHeader } from "@/components/ui";
import { useApi, useInterval } from "@/lib/hooks";
import { compactNumber, formatDuration, formatNumber } from "@/lib/format";
import type { Gpu, Overview, Service } from "@/lib/types";

const QUICK_LINKS = [
  { href: "/ops/grafana/", label: "Grafana", detail: "Dashboards, metrics and logs" },
  { href: "/ops/temporal/", label: "Temporal", detail: "Workflows and durable jobs" },
  { href: "/ops/traefik/dashboard/", label: "Traefik", detail: "Routing and proxy status" },
  { href: "/api/docs", label: "API docs", detail: "Interactive OpenAPI reference" },
];

function StatCard({ label, value, children, href, tone }: {
  label: string;
  value: ReactNode;
  children?: ReactNode;
  href?: string;
  tone?: "warning" | "danger";
}) {
  const ring = tone === "warning" ? "var(--warning)" : tone === "danger" ? "var(--danger)" : undefined;
  const body = (
    <>
      <div className="text-xs font-semibold uppercase tracking-wide text-muted">{label}</div>
      <div className="mt-1.5 text-2xl font-bold tracking-tight text-fg tabular-nums">{value}</div>
      {children ? <div className="mt-2 text-sm text-muted">{children}</div> : null}
    </>
  );
  const style = ring ? { borderColor: `color-mix(in srgb, ${ring} 45%, var(--border))` } : undefined;
  if (href) {
    return (
      <Link href={href} className="card block p-4 no-underline transition-shadow hover:shadow-md" style={style}>
        {body}
      </Link>
    );
  }
  return (
    <div className="card p-4" style={style}>
      {body}
    </div>
  );
}

function StatSkeleton() {
  return (
    <div className="card p-4" aria-hidden="true">
      <div className="skeleton h-3 w-20" />
      <div className="skeleton mt-3 h-7 w-16" />
      <div className="skeleton mt-3 h-3 w-32" />
    </div>
  );
}

function OverviewStats() {
  const { data, error, loading, reload } = useApi<Overview>("/api/admin/overview");
  useInterval(() => void reload(true), 30_000);

  if (error && !data) {
    return (
      <div className="card">
        <ErrorState title="Couldn't load the overview" message={error} onRetry={() => void reload()} />
      </div>
    );
  }
  if (loading && !data) {
    return (
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
        {Array.from({ length: 8 }, (_, i) => (
          <StatSkeleton key={i} />
        ))}
      </div>
    );
  }
  if (!data) return null;

  const users = data.users ?? {};
  const totalUsers = Object.values(users).reduce((a, b) => a + (b ?? 0), 0);
  const pending = users.pending_approval ?? 0;
  const runs = data.runs_24h ?? {};
  const totalRuns = Object.values(runs).reduce((a, b) => a + (b ?? 0), 0);
  const failedRuns = (runs.failed ?? 0) + (runs.cancelled ?? 0);

  return (
    <div className="flex flex-col gap-4">
      {pending > 0 ? (
        <Alert
          kind="warning"
          title={`${pending} ${pending === 1 ? "person is" : "people are"} waiting for approval`}
          action={
            <Link href="/users" className="btn btn-secondary btn-sm">
              Review
            </Link>
          }
        >
          They confirmed their email address and can't sign in until an administrator approves them.
        </Alert>
      ) : null}
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <StatCard label="Users" value={formatNumber(totalUsers)} href="/users" tone={pending > 0 ? "warning" : undefined}>
          <span className="flex flex-wrap gap-x-3 gap-y-0.5">
            <span>{formatNumber(users.active ?? 0)} active</span>
            {pending ? <span className="font-semibold text-warning">{pending} pending approval</span> : null}
            {users.suspended ? <span>{users.suspended} suspended</span> : null}
            {users.pending_verification ? <span>{users.pending_verification} unverified</span> : null}
          </span>
        </StatCard>
        <StatCard label="Workspaces" value={formatNumber(data.workspaces)} />
        <StatCard label="Conversations" value={formatNumber(data.conversations)} />
        <StatCard label="Runs · 24 h" value={formatNumber(totalRuns)} href="/runs" tone={failedRuns > 0 && runs.failed ? "danger" : undefined}>
          <span className="flex flex-wrap gap-x-3 gap-y-0.5">
            <span>{runs.succeeded ?? 0} succeeded</span>
            {runs.failed ? <span className="text-danger">{runs.failed} failed</span> : null}
            {runs.cancelled ? <span>{runs.cancelled} cancelled</span> : null}
            {(runs.running ?? 0) + (runs.queued ?? 0) > 0 ? <span className="text-teal">{(runs.running ?? 0) + (runs.queued ?? 0)} in progress</span> : null}
          </span>
        </StatCard>
        <StatCard label="Tokens · 24 h" value={compactNumber((data.tokens_24h?.input ?? 0) + (data.tokens_24h?.output ?? 0))}>
          {formatNumber(data.tokens_24h?.input ?? 0)} in · {formatNumber(data.tokens_24h?.output ?? 0)} out
        </StatCard>
        <StatCard label="Avg. run time · 24 h" value={formatDuration(data.avg_run_seconds_24h)}>
          Successful runs only
        </StatCard>
        <StatCard label="Email problems" value={formatNumber(data.email_problems)} href="/email" tone={data.email_problems > 0 ? "danger" : undefined}>
          {data.email_problems > 0 ? "Messages failed or not configured" : "All messages delivered or queued"}
        </StatCard>
        <StatCard label="Public URL" value={<span className="block truncate text-base font-semibold">{data.public_url || "—"}</span>}>
          Used in emailed links
        </StatCard>
      </div>
    </div>
  );
}

function Bar({ value, label }: { value: number; label: string }) {
  const v = Math.max(0, Math.min(100, value));
  const color = v >= 90 ? "var(--danger)" : v >= 70 ? "var(--warning)" : "var(--accent)";
  return (
    <div className="h-2 w-full overflow-hidden rounded-full bg-surface-3" role="meter" aria-label={label} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(v)}>
      <div className="h-full rounded-full transition-[width] duration-500" style={{ width: `${v}%`, background: color }} />
    </div>
  );
}

function GpuCard({ gpu }: { gpu: Gpu }) {
  const used = gpu.mem_used_mib;
  const total = used !== undefined && gpu.mem_free_mib !== undefined ? used + gpu.mem_free_mib : undefined;
  const memPct = used !== undefined && total ? (used / total) * 100 : undefined;
  const gib = (mib: number) => (mib / 1024).toFixed(1);
  return (
    <div className="card p-4">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="text-xs font-semibold uppercase tracking-wide text-muted">GPU {gpu.index}</div>
          <div className="mt-0.5 truncate font-semibold" title={gpu.uuid || undefined}>
            {gpu.name || "Unknown model"}
          </div>
        </div>
        {gpu.temp_c !== undefined ? (
          <span className={`badge ${gpu.temp_c >= 85 ? "badge-danger" : gpu.temp_c >= 75 ? "badge-warning" : "badge-teal"}`}>{Math.round(gpu.temp_c)} °C</span>
        ) : null}
      </div>
      <div className="mt-4 space-y-3 text-sm">
        <div>
          <div className="mb-1 flex justify-between">
            <span className="text-muted">Utilisation</span>
            <span className="font-medium tabular-nums">{gpu.util !== undefined ? `${Math.round(gpu.util)}%` : "—"}</span>
          </div>
          <Bar value={gpu.util ?? 0} label={`GPU ${gpu.index} utilisation`} />
        </div>
        <div>
          <div className="mb-1 flex justify-between">
            <span className="text-muted">Memory</span>
            <span className="font-medium tabular-nums">
              {used !== undefined && total !== undefined ? `${gib(used)} / ${gib(total)} GiB` : "—"}
            </span>
          </div>
          <Bar value={memPct ?? 0} label={`GPU ${gpu.index} memory used`} />
        </div>
        <div className="flex justify-between">
          <span className="text-muted">Power</span>
          <span className="font-medium tabular-nums">{gpu.power_w !== undefined ? `${Math.round(gpu.power_w)} W` : "—"}</span>
        </div>
      </div>
    </div>
  );
}

function Gpus() {
  const { data, error, loading, reload } = useApi<Gpu[]>("/api/admin/gpus");
  useInterval(() => void reload(true), 10_000);
  return (
    <section aria-labelledby="gpus-h">
      <div className="mb-3 flex items-center justify-between gap-3">
        <h2 id="gpus-h" className="text-lg font-semibold">
          GPUs
        </h2>
        <span className="flex items-center gap-2 text-xs text-muted">
          <span className="pulse-dot" aria-hidden="true" />
          Refreshes every 10 s
        </span>
      </div>
      {error && !data ? (
        <div className="card">
          <ErrorState title="Couldn't load GPU metrics" message={error} onRetry={() => void reload()} />
        </div>
      ) : loading && !data ? (
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-3">
          {[0, 1].map((i) => (
            <div key={i} className="card p-4" aria-hidden="true">
              <div className="skeleton h-3 w-14" />
              <div className="skeleton mt-2 h-4 w-40" />
              <div className="skeleton mt-5 h-2 w-full" />
              <div className="skeleton mt-4 h-2 w-full" />
            </div>
          ))}
        </div>
      ) : !data || data.length === 0 ? (
        <div className="card">
          <EmptyState icon={<IconMonitor size={22} />} title="GPU metrics unavailable">
            No GPU samples were returned by Prometheus. This is expected on CPU-only hosts; otherwise check that the DCGM exporter is running.
          </EmptyState>
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-3">
          {data.map((g) => (
            <GpuCard key={g.uuid || g.index} gpu={g} />
          ))}
        </div>
      )}
    </section>
  );
}

function Services() {
  const { data, error, loading, reload } = useApi<Service[]>("/api/admin/services");
  const down = data?.filter((s) => !s.ok).length ?? 0;
  return (
    <section className="card" aria-labelledby="svc-h">
      <div className="flex items-center justify-between gap-3 border-b border-border px-5 py-4">
        <div>
          <h2 id="svc-h" className="text-base font-semibold">
            Service health
          </h2>
          <p className="mt-0.5 text-sm text-muted">
            {data ? (down === 0 ? "All services are responding." : `${down} of ${data.length} services are not responding.`) : "Probing services…"}
          </p>
        </div>
        <button type="button" className="btn btn-secondary btn-sm" onClick={() => void reload(true)} disabled={loading}>
          {loading ? <span className="spinner" aria-hidden="true" /> : <IconRefresh size={14} />}
          Refresh
        </button>
      </div>
      {error && !data ? (
        <ErrorState title="Couldn't check services" message={error} onRetry={() => void reload()} />
      ) : !data ? (
        <ul className="divide-y divide-border" aria-hidden="true">
          {Array.from({ length: 6 }, (_, i) => (
            <li key={i} className="flex items-center gap-3 px-5 py-3.5">
              <div className="skeleton h-4 w-4 rounded-full" />
              <div className="skeleton h-4 w-48" />
            </li>
          ))}
        </ul>
      ) : (
        <ul className="divide-y divide-border">
          {data.map((s) => (
            <li key={s.name} className="flex flex-col gap-1 px-5 py-3 sm:flex-row sm:items-center sm:gap-4">
              <div className="flex min-w-0 flex-1 items-center gap-3">
                <span
                  className="h-2.5 w-2.5 shrink-0 rounded-full"
                  style={{ background: s.ok ? "var(--success)" : "var(--danger)" }}
                  aria-hidden="true"
                />
                <span className="font-medium capitalize">{s.name}</span>
                <span className={`badge ${s.ok ? "badge-success" : "badge-danger"}`}>{s.ok ? "OK" : "Down"}</span>
              </div>
              <div className="min-w-0 truncate pl-5 text-sm text-muted sm:max-w-[45%] sm:pl-0" title={s.detail}>
                {s.detail}
              </div>
              <div className="w-20 shrink-0 pl-5 text-sm tabular-nums text-muted sm:pl-0 sm:text-right">
                {s.latency_ms !== null ? `${s.latency_ms} ms` : "—"}
              </div>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function QuickLinks() {
  return (
    <section className="card" aria-labelledby="ops-h">
      <div className="border-b border-border px-5 py-4">
        <h2 id="ops-h" className="text-base font-semibold">
          Operations tools
        </h2>
        <p className="mt-0.5 text-sm text-muted">Open in a new tab. Protected by the same administrator sign-in.</p>
      </div>
      <ul className="p-2">
        {QUICK_LINKS.map((l) => (
          <li key={l.href}>
            <a
              href={l.href}
              target="_blank"
              rel="noopener noreferrer"
              className="flex items-center justify-between gap-3 rounded-lg px-3 py-2.5 text-fg no-underline hover:bg-surface-2 hover:text-fg"
            >
              <span>
                <span className="block font-medium">{l.label}</span>
                <span className="block text-sm text-muted">{l.detail}</span>
              </span>
              <IconExternal size={16} className="shrink-0 text-muted" />
              <span className="sr-only">(opens in a new tab)</span>
            </a>
          </li>
        ))}
        <li>
          <a href="/" className="flex items-center justify-between gap-3 rounded-lg px-3 py-2.5 text-fg no-underline hover:bg-surface-2 hover:text-fg">
            <span>
              <span className="block font-medium">Virelo app</span>
              <span className="block text-sm text-muted">Back to conversations</span>
            </span>
          </a>
        </li>
      </ul>
    </section>
  );
}

export function OverviewPage() {
  return (
    <div className="flex flex-col gap-8">
      <PageHeader title="Overview" description="Health and activity of this Virelo installation." />
      <OverviewStats />
      <Gpus />
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
        <div className="lg:col-span-2">
          <Services />
        </div>
        <QuickLinks />
      </div>
      <p className="flex items-center gap-2 text-xs text-subtle">
        <IconInfo size={12} />
        Figures cover the whole installation. Every administrative change is recorded in the audit log.
      </p>
    </div>
  );
}
