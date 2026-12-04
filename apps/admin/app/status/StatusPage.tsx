// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useEffect, useMemo, useState, type FormEvent } from "react";
import { IconMonitor, IconRefresh, IconTrash } from "@/components/icons";
import { ActionResultBadge, ComponentStatusBadge } from "@/components/ops";
import { Alert, ConfirmDialog, CopyButton, EmptyState, ErrorState, Field, PageHeader, Section, SubmitButton } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { formatDateTime, relativeTime } from "@/lib/format";
import { useApi, useInterval } from "@/lib/hooks";
import {
  CATEGORY_LABELS,
  PROTECTED_SERVICES,
  type AlertWebhook,
  type MaintenanceWindow,
  type OpsAction,
  type OpsComponent,
  type OpsSummary,
  type StatusChange,
} from "@/lib/ops";

type Notice = { kind: "success" | "danger" | "info"; text: string } | null;

function NoticeBar({ notice, onClose }: { notice: Notice; onClose: () => void }) {
  if (!notice) return null;
  return (
    <Alert kind={notice.kind} action={<button type="button" className="btn btn-ghost btn-sm" onClick={onClose}>Dismiss</button>}>
      {notice.text}
    </Alert>
  );
}

/* ------------------------------------------------------------------ components */

function RestartDialog({ service, onClose, onDone }: { service: string | null; onClose: () => void; onDone: (msg: string) => void }) {
  const [confirm, setConfirm] = useState(false);
  useEffect(() => setConfirm(false), [service]);
  const prot = service ? PROTECTED_SERVICES.has(service) : false;
  return (
    <ConfirmDialog
      open={service !== null}
      onClose={onClose}
      title={`Restart ${service ?? ""}?`}
      confirmLabel="Restart"
      danger={prot}
      onConfirm={async () => {
        if (!service) return;
        if (prot && !confirm) throw new Error("Tick the box to confirm restarting a service that holds data.");
        const r = await api<{ message: string }>("/api/admin/ops/restart", {
          body: { service, reason: "manual restart from the service status page", allow_protected: prot && confirm },
        });
        onDone(r.message);
      }}
    >
      <p>
        The recovery service restarts the <code>{service}</code> container. Its users may see errors for a short while. The request is audited, and the recovery
        service refuses it if the service was restarted moments ago.
      </p>
      {prot ? (
        <label className="mt-3 flex items-start gap-2 text-fg">
          <input type="checkbox" className="mt-1" checked={confirm} onChange={(e) => setConfirm(e.target.checked)} />
          <span>
            <strong>{service}</strong> holds data. Restarting it interrupts every user and running job. I understand.
          </span>
        </label>
      ) : null}
    </ConfirmDialog>
  );
}

function ComponentsSection({ rows, onRestart }: { rows: OpsComponent[]; onRestart: (service: string) => void }) {
  const groups = useMemo(() => {
    const m = new Map<string, OpsComponent[]>();
    for (const r of rows) m.set(r.category, [...(m.get(r.category) ?? []), r]);
    return Array.from(m.entries());
  }, [rows]);
  if (!rows.length) {
    return (
      <div className="card">
        <EmptyState icon={<IconMonitor size={22} />} title="No checks recorded yet">
          The monitor runs every minute once the worker is up. Use “Check now” to run it immediately.
        </EmptyState>
      </div>
    );
  }
  return (
    <div className="flex flex-col gap-4">
      {groups.map(([cat, items]) => (
        <section key={cat} className="card overflow-hidden" aria-labelledby={`cat-${cat}`}>
          <h2 id={`cat-${cat}`} className="border-b border-border px-5 py-3 text-sm font-semibold">
            {CATEGORY_LABELS[cat] ?? cat}
          </h2>
          <div className="scroll-thin overflow-x-auto">
            <table className="table min-w-[48rem]">
              <thead>
                <tr>
                  <th scope="col">Component</th>
                  <th scope="col">Status</th>
                  <th scope="col">Detail</th>
                  <th scope="col">Since</th>
                  <th scope="col">
                    <span className="sr-only">Actions</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {items.map((c) => {
                  const svc = c.category === "service" ? c.component.replace(/^service:/, "") : c.service;
                  return (
                    <tr key={c.component}>
                      <td className="font-mono text-xs">{c.component}</td>
                      <td>
                        <ComponentStatusBadge status={c.status} />
                      </td>
                      <td className="max-w-[28rem] text-sm">{c.summary}</td>
                      <td className="whitespace-nowrap text-sm text-muted" title={formatDateTime(c.changed_at)}>
                        {relativeTime(c.changed_at)}
                      </td>
                      <td className="text-right">
                        {svc && (c.category === "service" || c.category === "endpoint") ? (
                          <button type="button" className="btn btn-ghost btn-sm" onClick={() => onRestart(svc)}>
                            Restart
                          </button>
                        ) : null}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </section>
      ))}
    </div>
  );
}

function HistorySection({ components }: { components: string[] }) {
  const [component, setComponent] = useState("");
  const [days, setDays] = useState(7);
  const { data, error, reload } = useApi<StatusChange[]>(
    `/api/admin/ops/status/history?days=${days}&limit=500${component ? `&component=${encodeURIComponent(component)}` : ""}`,
  );
  return (
    <Section title="Status history" description="Every change of a component's status, newest first (kept for 90 days).">
      <div className="mb-4 flex flex-wrap gap-2">
        <label htmlFor="hist-comp" className="sr-only">
          Component
        </label>
        <select id="hist-comp" className="select w-64" value={component} onChange={(e) => setComponent(e.target.value)}>
          <option value="">All components</option>
          {components.map((c) => (
            <option key={c} value={c}>
              {c}
            </option>
          ))}
        </select>
        <label htmlFor="hist-days" className="sr-only">
          Period
        </label>
        <select id="hist-days" className="select w-36" value={days} onChange={(e) => setDays(Number(e.target.value))}>
          <option value={1}>Last day</option>
          <option value={7}>Last 7 days</option>
          <option value={30}>Last 30 days</option>
          <option value={90}>Last 90 days</option>
        </select>
      </div>
      {error && !data ? (
        <ErrorState title="Couldn't load the history" message={error} onRetry={() => void reload()} />
      ) : !data ? (
        <div className="skeleton h-24 w-full" aria-hidden="true" />
      ) : data.length === 0 ? (
        <p className="text-sm text-muted">No status changes in this period.</p>
      ) : (
        <div className="scroll-thin max-h-[28rem] overflow-auto">
          <table className="table min-w-[40rem]">
            <thead>
              <tr>
                <th scope="col">When</th>
                <th scope="col">Component</th>
                <th scope="col">Change</th>
                <th scope="col">Detail</th>
              </tr>
            </thead>
            <tbody>
              {data.map((h, i) => (
                <tr key={`${h.at}-${h.component}-${i}`}>
                  <td className="whitespace-nowrap text-sm">{formatDateTime(h.at)}</td>
                  <td className="font-mono text-xs">{h.component}</td>
                  <td className="whitespace-nowrap">
                    {h.old_status ? <ComponentStatusBadge status={h.old_status} /> : <span className="text-subtle">new</span>} <span aria-hidden="true">→</span>
                    <span className="sr-only">to</span> <ComponentStatusBadge status={h.new_status} />
                  </td>
                  <td className="text-sm text-muted">{h.summary}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Section>
  );
}

function ActionsSection() {
  const { data, error, reload } = useApi<OpsAction[]>("/api/admin/ops/actions?limit=50");
  useInterval(() => void reload(true), 15_000);
  return (
    <Section
      title="Recovery actions"
      description="Every restart request sent to the recovery service. Automatic restarts are limited per service and in total per hour; past that, incidents escalate to you."
    >
      {error && !data ? (
        <ErrorState title="Couldn't load recovery actions" message={error} onRetry={() => void reload()} />
      ) : !data ? (
        <div className="skeleton h-24 w-full" aria-hidden="true" />
      ) : data.length === 0 ? (
        <p className="text-sm text-muted">No restarts so far.</p>
      ) : (
        <div className="scroll-thin overflow-x-auto">
          <table className="table min-w-[48rem]">
            <thead>
              <tr>
                <th scope="col">When</th>
                <th scope="col">Service</th>
                <th scope="col">By</th>
                <th scope="col">Result</th>
                <th scope="col">Reason / message</th>
              </tr>
            </thead>
            <tbody>
              {data.map((a) => (
                <tr key={a.id}>
                  <td className="whitespace-nowrap text-sm" title={formatDateTime(a.at)}>
                    {relativeTime(a.at)}
                  </td>
                  <td className="font-mono text-xs">{a.service}</td>
                  <td className="text-sm">{a.automatic ? "Automatic" : "Administrator"}</td>
                  <td>
                    <ActionResultBadge result={a.result} />
                  </td>
                  <td className="max-w-[30rem] text-sm">
                    <div>{a.reason}</div>
                    <div className="text-xs text-muted">{a.message}</div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Section>
  );
}

/* ------------------------------------------------------------------ job admission */

function AdmissionSection({ summary, onChanged }: { summary: OpsSummary; onChanged: () => void }) {
  const a = summary.admission;
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const toggle = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api("/api/admin/ops/admission", { method: "PUT", body: { paused: !a.paused, reason: reason.trim() } });
      setReason("");
      onChanged();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Section
      title="New background jobs"
      description="The monitor pauses new jobs when the data disk reaches 90% and resumes them below 85%. You can also pause them for maintenance. Running jobs continue."
    >
      <div className="flex flex-col gap-4">
        {a.paused ? (
          <Alert kind="warning" title={a.source === "disk" ? "Paused: the data disk is almost full" : "Paused by an administrator"}>
            {a.reason ? `${a.reason}. ` : ""}Since {formatDateTime(a.since)}.
          </Alert>
        ) : (
          <p className="text-sm">New jobs are being accepted.</p>
        )}
        <form onSubmit={toggle} className="flex flex-col gap-3 sm:flex-row sm:items-end" noValidate>
          {!a.paused ? (
            <Field label="Reason shown to users" htmlFor="adm-reason" className="flex-1">
              <input id="adm-reason" className="input" maxLength={300} value={reason} onChange={(e) => setReason(e.target.value)} placeholder="maintenance" />
            </Field>
          ) : null}
          <SubmitButton busy={busy} className={a.paused ? "btn btn-primary" : "btn btn-secondary"}>
            {a.paused ? "Resume new jobs" : "Pause new jobs"}
          </SubmitButton>
        </form>
        {a.paused && a.source === "disk" ? (
          <p className="text-xs text-muted">Resuming by hand while the disk is still above 90% only lasts until the next check pauses them again.</p>
        ) : null}
        {error ? <Alert kind="danger">{error}</Alert> : null}
      </div>
    </Section>
  );
}

/* ------------------------------------------------------------------ maintenance windows */

function MaintenanceSection({ onChanged }: { onChanged: () => void }) {
  const { data, error, reload } = useApi<MaintenanceWindow[]>("/api/admin/ops/maintenance");
  const [minutes, setMinutes] = useState("60");
  const [components, setComponents] = useState("");
  const [reason, setReason] = useState("");
  const [suppressRestarts, setSuppressRestarts] = useState(true);
  const [suppressAlerts, setSuppressAlerts] = useState(true);
  const [busy, setBusy] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [toDelete, setToDelete] = useState<MaintenanceWindow | null>(null);

  const create = async (e: FormEvent) => {
    e.preventDefault();
    const m = Number(minutes);
    if (!Number.isInteger(m) || m < 5 || m > 7 * 24 * 60) return setFormError("Duration must be between 5 minutes and 7 days.");
    const start = new Date();
    setBusy(true);
    setFormError(null);
    try {
      await api("/api/admin/ops/maintenance", {
        body: {
          starts_at: start.toISOString(),
          ends_at: new Date(start.getTime() + m * 60_000).toISOString(),
          reason: reason.trim(),
          components: components
            .split(",")
            .map((c) => c.trim())
            .filter(Boolean),
          suppress_restarts: suppressRestarts,
          suppress_alerts: suppressAlerts,
        },
      });
      setReason("");
      setComponents("");
      await reload(true);
      onChanged();
    } catch (err) {
      setFormError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Section
      title="Maintenance windows"
      description="While a window is active, automatic restarts and alerts are held back for the services it covers. Incidents are still recorded."
    >
      <div className="flex flex-col gap-5">
        {error && !data ? (
          <ErrorState title="Couldn't load maintenance windows" message={error} onRetry={() => void reload()} />
        ) : !data ? (
          <div className="skeleton h-12 w-full" aria-hidden="true" />
        ) : data.length === 0 ? (
          <p className="text-sm text-muted">No current or upcoming windows.</p>
        ) : (
          <ul className="flex flex-col gap-2">
            {data.map((w) => (
              <li key={w.id} className="flex flex-wrap items-center gap-3 rounded-lg border border-border p-3 text-sm">
                {w.active ? <span className="badge badge-warning">Active</span> : <span className="badge">Scheduled</span>}
                <span>
                  {formatDateTime(w.starts_at)} – {formatDateTime(w.ends_at)}
                </span>
                <span className="text-muted">{w.components.length ? w.components.join(", ") : "all services"}</span>
                {w.reason ? <span className="text-muted">· {w.reason}</span> : null}
                <span className="flex-1" />
                <button type="button" className="icon-btn" aria-label="End and delete this window" title="Delete" onClick={() => setToDelete(w)}>
                  <IconTrash size={16} />
                </button>
              </li>
            ))}
          </ul>
        )}
        <form onSubmit={create} className="grid gap-3 sm:grid-cols-2" noValidate>
          <Field label="Duration (minutes), starting now" htmlFor="mw-min">
            <input id="mw-min" className="input" inputMode="numeric" value={minutes} onChange={(e) => setMinutes(e.target.value)} />
          </Field>
          <Field label="Services or components" htmlFor="mw-comp" hint="Comma separated, e.g. llm, comfyui. Empty = everything.">
            <input id="mw-comp" className="input" value={components} onChange={(e) => setComponents(e.target.value)} placeholder="llm" />
          </Field>
          <Field label="Reason" htmlFor="mw-reason" className="sm:col-span-2">
            <input id="mw-reason" className="input" maxLength={1000} value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Model upgrade" />
          </Field>
          <div className="flex flex-wrap gap-4 text-sm sm:col-span-2">
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={suppressRestarts} onChange={(e) => setSuppressRestarts(e.target.checked)} /> Hold back automatic restarts
            </label>
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={suppressAlerts} onChange={(e) => setSuppressAlerts(e.target.checked)} /> Hold back alerts
            </label>
          </div>
          {formError ? (
            <Alert kind="danger" className="sm:col-span-2">
              {formError}
            </Alert>
          ) : null}
          <div className="sm:col-span-2">
            <SubmitButton busy={busy} className="btn btn-secondary">
              Start maintenance window
            </SubmitButton>
          </div>
        </form>
      </div>
      <ConfirmDialog
        open={toDelete !== null}
        onClose={() => setToDelete(null)}
        title="Delete this maintenance window?"
        confirmLabel="Delete"
        danger
        onConfirm={async () => {
          if (!toDelete) return;
          await api(`/api/admin/ops/maintenance/${toDelete.id}`, { method: "DELETE" });
          await reload(true);
          onChanged();
        }}
      >
        Automatic restarts and alerts resume immediately for the services it covered.
      </ConfirmDialog>
    </Section>
  );
}

/* ------------------------------------------------------------------ alert webhook */

function WebhookSection() {
  const { data, error, reload } = useApi<AlertWebhook>("/api/admin/ops/alert-webhook");
  const [enabled, setEnabled] = useState(false);
  const [format, setFormat] = useState<"json" | "chat">("json");
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<Notice>(null);
  const [secret, setSecret] = useState<string | null>(null);
  const [removeOpen, setRemoveOpen] = useState(false);

  useEffect(() => {
    if (data) {
      setEnabled(data.enabled);
      setFormat(data.format);
    }
  }, [data]);

  const save = async (rotate: boolean) => {
    setBusy(true);
    setNotice(null);
    try {
      const r = await api<AlertWebhook>("/api/admin/ops/alert-webhook", {
        method: "PUT",
        body: { enabled, format, url: url.trim() ? url.trim() : null, rotate_secret: rotate },
      });
      setUrl("");
      if (r.signing_secret) setSecret(r.signing_secret);
      setNotice({ kind: "success", text: "Saved." });
      await reload(true);
    } catch (err) {
      setNotice({ kind: "danger", text: errorMessage(err) });
    } finally {
      setBusy(false);
    }
  };

  const test = async () => {
    setBusy(true);
    setNotice(null);
    try {
      const r = await api<{ ok: boolean; status: number | null; error: string; ms: number }>("/api/admin/ops/alert-webhook/test", { method: "POST" });
      setNotice(r.ok ? { kind: "success", text: `Delivered (HTTP ${r.status}, ${r.ms} ms).` } : { kind: "danger", text: `Not delivered: ${r.error}` });
    } catch (err) {
      setNotice({ kind: "danger", text: errorMessage(err) });
    } finally {
      setBusy(false);
    }
  };

  return (
    <Section
      title="Alert webhook (optional)"
      description="Alerts always appear here and are emailed to administrators. You can also send them to one public HTTPS endpoint, such as a chat room's incoming webhook. Off by default."
    >
      {error && !data ? (
        <ErrorState title="Couldn't load the webhook settings" message={error} onRetry={() => void reload()} />
      ) : !data ? (
        <div className="skeleton h-24 w-full" aria-hidden="true" />
      ) : (
        <form
          className="flex flex-col gap-4"
          noValidate
          onSubmit={(e) => {
            e.preventDefault();
            void save(false);
          }}
        >
          <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} /> Send alerts to the webhook
          </label>
          <div className="grid gap-4 sm:grid-cols-2">
            <Field
              label="Webhook URL"
              htmlFor="wh-url"
              hint={data.url_set ? `Saved: ${data.url_hint} (stored encrypted, never shown again). Leave empty to keep it.` : "Public addresses only; internal and private addresses are refused."}
            >
              <input id="wh-url" type="url" className="input" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://chat.example.org/hooks/…" autoComplete="off" />
            </Field>
            <Field label="Body format" htmlFor="wh-format" hint="Both are signed with the Virelo-Signature header, like workspace webhooks.">
              <select id="wh-format" className="select" value={format} onChange={(e) => setFormat(e.target.value as "json" | "chat")}>
                <option value="json">JSON event</option>
                <option value="chat">Chat message ({"{"}&quot;text&quot;{"}"}, Slack-compatible)</option>
              </select>
            </Field>
          </div>
          {secret ? (
            <Alert kind="info" title="Signing secret: copy it now, it is not shown again">
              <span className="flex flex-wrap items-center gap-2">
                <code className="break-all">{secret}</code>
                <CopyButton text={secret} />
              </span>
            </Alert>
          ) : null}
          <NoticeBar notice={notice} onClose={() => setNotice(null)} />
          <div className="flex flex-wrap gap-2">
            <SubmitButton busy={busy}>Save</SubmitButton>
            {data.url_set ? (
              <>
                <button type="button" className="btn btn-secondary" disabled={busy} onClick={() => void test()}>
                  Send test alert
                </button>
                <button type="button" className="btn btn-secondary" disabled={busy} onClick={() => void save(true)}>
                  Rotate signing secret
                </button>
                <button type="button" className="btn btn-danger-ghost" disabled={busy} onClick={() => setRemoveOpen(true)}>
                  Remove
                </button>
              </>
            ) : null}
          </div>
        </form>
      )}
      <ConfirmDialog
        open={removeOpen}
        onClose={() => setRemoveOpen(false)}
        title="Remove the alert webhook?"
        confirmLabel="Remove"
        danger
        onConfirm={async () => {
          await api("/api/admin/ops/alert-webhook", { method: "DELETE" });
          setSecret(null);
          await reload(true);
        }}
      >
        The URL and signing secret are deleted. Email and in-app alerts continue.
      </ConfirmDialog>
    </Section>
  );
}

/* ------------------------------------------------------------------ page */

export function StatusPage() {
  const summary = useApi<OpsSummary>("/api/admin/ops/summary");
  const { data, error, reload } = useApi<OpsComponent[]>("/api/admin/ops/status");
  const [notice, setNotice] = useState<Notice>(null);
  const [checking, setChecking] = useState(false);
  const [restart, setRestart] = useState<string | null>(null);
  useInterval(() => {
    void reload(true);
    void summary.reload(true);
  }, 20_000);

  const checkNow = async () => {
    setChecking(true);
    setNotice(null);
    try {
      await api("/api/admin/ops/check-now", { method: "POST" });
      setNotice({ kind: "info", text: "Check started. Results appear here within a minute." });
      setTimeout(() => {
        void reload(true);
        void summary.reload(true);
      }, 15_000);
    } catch (e) {
      setNotice({ kind: "danger", text: errorMessage(e) });
    } finally {
      setChecking(false);
    }
  };

  const counts = summary.data?.components ?? {};
  const components = useMemo(() => (data ?? []).map((c) => c.component).sort(), [data]);

  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        title="Service status"
        description={
          <>
            Every container, health endpoint, disk, GPU, queue, job and backup the monitor checks.{" "}
            {summary.data ? `Last check ${relativeTime(summary.data.last_check_at)}.` : ""}
          </>
        }
        actions={
          <button type="button" className="btn btn-primary" onClick={() => void checkNow()} disabled={checking}>
            {checking ? <span className="spinner" aria-hidden="true" /> : <IconRefresh size={14} />}
            Check now
          </button>
        }
      />
      <NoticeBar notice={notice} onClose={() => setNotice(null)} />

      {summary.data ? (
        <div className="flex flex-wrap gap-2 text-sm" aria-label="Component counts">
          <span className="badge badge-success">{counts.ok ?? 0} OK</span>
          <span className="badge badge-warning">{counts.warning ?? 0} warning</span>
          <span className="badge badge-danger">{counts.critical ?? 0} critical</span>
          <span className="badge">{counts.unknown ?? 0} unknown</span>
          {summary.data.maintenance_active ? <span className="badge badge-info">Maintenance window active</span> : null}
        </div>
      ) : null}

      {error && !data ? (
        <div className="card">
          <ErrorState title="Couldn't load the service status" message={error} onRetry={() => void reload()} />
        </div>
      ) : !data ? (
        <div className="flex flex-col gap-3" aria-hidden="true">
          {Array.from({ length: 4 }, (_, i) => (
            <div key={i} className="skeleton h-32 w-full" />
          ))}
        </div>
      ) : (
        <ComponentsSection rows={data} onRestart={setRestart} />
      )}

      <HistorySection components={components} />
      <ActionsSection />
      {summary.data ? <AdmissionSection summary={summary.data} onChanged={() => void summary.reload(true)} /> : null}
      <MaintenanceSection onChanged={() => void summary.reload(true)} />
      <WebhookSection />

      <RestartDialog
        service={restart}
        onClose={() => setRestart(null)}
        onDone={(msg) => {
          setNotice({ kind: "info", text: msg });
        }}
      />
    </div>
  );
}
