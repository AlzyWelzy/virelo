// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { useState, type FormEvent } from "react";
import { IconArrowLeft, IconCheck, IconRefresh, IconSparkle } from "@/components/icons";
import { ActionResultBadge, SeverityBadge } from "@/components/ops";
import { Alert, ConfirmDialog, Dialog, ErrorState, Field, LoadingState, PageHeader, Section, SubmitButton } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { formatDateTime, relativeTime } from "@/lib/format";
import { useApi, useInterval } from "@/lib/hooks";
import { PROTECTED_SERVICES, type IncidentDetail, type IncidentEvent } from "@/lib/ops";

const EVENT_LABEL: Record<IncidentEvent["kind"], { label: string; cls: string }> = {
  opened: { label: "Opened", cls: "badge badge-danger" },
  observation: { label: "Observed", cls: "badge" },
  escalated: { label: "Escalated", cls: "badge badge-warning" },
  action: { label: "Action", cls: "badge badge-accent" },
  alert: { label: "Alert", cls: "badge badge-info" },
  analysis: { label: "Analysis", cls: "badge badge-teal" },
  note: { label: "Note", cls: "badge" },
  resolved: { label: "Resolved", cls: "badge badge-success" },
};

function AnalysisCard({ inc, onAsk, asking }: { inc: IncidentDetail; onAsk: () => void; asking: boolean }) {
  const a = inc.analysis || {};
  const has = Boolean(a.summary);
  return (
    <Section
      title="Ops agent"
      description="Written by the local language model from the incident timeline, metrics and service logs. It may be wrong; it never changes anything by itself."
    >
      {a.error ? (
        <Alert kind="warning" className="mb-4">
          {a.error}
        </Alert>
      ) : null}
      {has ? (
        <div className="flex flex-col gap-4 text-sm">
          <div>
            <div className="text-xs font-semibold uppercase tracking-wide text-muted">Summary</div>
            <p className="mt-1 whitespace-pre-wrap">{a.summary}</p>
          </div>
          {a.likely_cause ? (
            <div>
              <div className="text-xs font-semibold uppercase tracking-wide text-muted">Likely cause</div>
              <p className="mt-1 whitespace-pre-wrap">{a.likely_cause}</p>
            </div>
          ) : null}
          {a.suggested_fix ? (
            <div>
              <div className="text-xs font-semibold uppercase tracking-wide text-muted">Suggested fix</div>
              <p className="mt-1 whitespace-pre-wrap">{a.suggested_fix}</p>
            </div>
          ) : null}
          <p className="text-xs text-subtle">
            Confidence: {a.confidence ?? "—"} · {a.model ?? "local model"} · {a.generated_at ? relativeTime(a.generated_at) : ""}
            {a.seconds ? ` · ${a.seconds} s` : ""}
          </p>
        </div>
      ) : !a.error ? (
        <p className="text-sm text-muted">No analysis yet. Critical incidents are analysed automatically; you can also ask for one.</p>
      ) : null}
      <button type="button" className="btn btn-secondary mt-4" onClick={onAsk} disabled={asking}>
        {asking ? <span className="spinner" aria-hidden="true" /> : <IconSparkle size={14} />}
        {has ? "Analyse again" : "Ask the ops agent"}
      </button>
    </Section>
  );
}

function NoteForm({ id, onAdded }: { id: string; onAdded: () => void }) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!text.trim()) return setError("Write a note first.");
    setBusy(true);
    setError(null);
    try {
      await api(`/api/admin/ops/incidents/${id}/notes`, { body: { message: text.trim() } });
      setText("");
      onAdded();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };
  return (
    <form onSubmit={submit} className="flex flex-col gap-2" noValidate>
      <Field label="Add a note to the timeline" htmlFor="inc-note" error={error}>
        <textarea id="inc-note" className="textarea" rows={2} maxLength={4000} value={text} onChange={(e) => setText(e.target.value)} />
      </Field>
      <div>
        <SubmitButton busy={busy} className="btn btn-secondary">
          Add note
        </SubmitButton>
      </div>
    </form>
  );
}

export function IncidentDetailPage({ id }: { id: string }) {
  const { data: inc, error, reload } = useApi<IncidentDetail>(`/api/admin/ops/incidents/${encodeURIComponent(id)}`);
  const [notice, setNotice] = useState<{ kind: "success" | "danger" | "info"; text: string } | null>(null);
  const [asking, setAsking] = useState(false);
  const [resolveOpen, setResolveOpen] = useState(false);
  const [resolveNote, setResolveNote] = useState("");
  const [restartOpen, setRestartOpen] = useState(false);
  const [confirmProtected, setConfirmProtected] = useState(false);
  useInterval(() => void reload(true), inc?.status === "open" ? 10_000 : null);

  if (error && !inc) {
    return (
      <div className="card">
        <ErrorState title="Couldn't load this incident" message={error} onRetry={() => void reload()} />
      </div>
    );
  }
  if (!inc) return <LoadingState label="Loading incident…" />;

  const run = async (fn: () => Promise<unknown>, ok: string) => {
    setNotice(null);
    try {
      await fn();
      setNotice({ kind: "success", text: ok });
      await reload(true);
    } catch (e) {
      setNotice({ kind: "danger", text: errorMessage(e) });
    }
  };

  const ask = async () => {
    setAsking(true);
    await run(() => api(`/api/admin/ops/incidents/${inc.id}/analyze`, { method: "POST" }), "The ops agent is looking at it; the result appears here in a minute or two.");
    setAsking(false);
  };

  const isProtected = PROTECTED_SERVICES.has(inc.service);

  return (
    <div className="flex flex-col gap-6">
      <Link href="/incidents" className="inline-flex w-fit items-center gap-1.5 text-sm text-muted no-underline hover:text-fg">
        <IconArrowLeft size={14} /> All incidents
      </Link>
      <PageHeader
        title={inc.title}
        description={
          <span className="flex flex-wrap items-center gap-2">
            <SeverityBadge severity={inc.severity} />
            {inc.status === "open" ? <span className="badge badge-info">Open</span> : <span className="badge badge-success">Resolved{inc.resolution ? ` (${inc.resolution})` : ""}</span>}
            {inc.escalated && inc.status === "open" ? <span className="badge badge-danger">Needs an administrator</span> : null}
            {inc.acknowledged_at ? <span className="badge">Acknowledged {relativeTime(inc.acknowledged_at)}</span> : null}
            <span className="text-muted">
              {inc.component} · opened {formatDateTime(inc.opened_at)}
            </span>
          </span>
        }
        actions={
          inc.status === "open" ? (
            <>
              {!inc.acknowledged_at ? (
                <button type="button" className="btn btn-secondary" onClick={() => void run(() => api(`/api/admin/ops/incidents/${inc.id}/acknowledge`, { method: "POST" }), "Acknowledged.")}>
                  <IconCheck size={14} /> Acknowledge
                </button>
              ) : null}
              {inc.service ? (
                <button
                  type="button"
                  className="btn btn-secondary"
                  onClick={() => {
                    setConfirmProtected(false);
                    setRestartOpen(true);
                  }}
                >
                  <IconRefresh size={14} /> Restart {inc.service}
                </button>
              ) : null}
              <button type="button" className="btn btn-primary" onClick={() => setResolveOpen(true)}>
                Resolve
              </button>
            </>
          ) : null
        }
      />

      {notice ? (
        <Alert kind={notice.kind} action={<button type="button" className="btn btn-ghost btn-sm" onClick={() => setNotice(null)}>Dismiss</button>}>
          {notice.text}
        </Alert>
      ) : null}

      <div className="card p-5 text-sm">
        <div className="text-xs font-semibold uppercase tracking-wide text-muted">Latest observation</div>
        <p className="mt-1">{inc.summary}</p>
        <p className="mt-2 text-xs text-subtle">
          Seen {inc.observation_count} time{inc.observation_count === 1 ? "" : "s"}, last {relativeTime(inc.last_seen_at)} · automatic restarts: {inc.restart_attempts}
          {inc.in_maintenance ? " · during a maintenance window" : ""}
        </p>
      </div>

      <AnalysisCard inc={inc} onAsk={() => void ask()} asking={asking} />

      <Section title="Timeline" description="Every observation, automatic action, alert and note, newest first.">
        <ol className="flex flex-col gap-3">
          {inc.events.map((e) => (
            <li key={e.id} className="flex flex-col gap-1 border-b border-border pb-3 last:border-0 last:pb-0 sm:flex-row sm:gap-3">
              <time className="w-40 shrink-0 text-xs text-muted tabular-nums" dateTime={e.at} title={formatDateTime(e.at)}>
                {formatDateTime(e.at)}
              </time>
              <span className="shrink-0">
                <span className={EVENT_LABEL[e.kind]?.cls ?? "badge"}>{EVENT_LABEL[e.kind]?.label ?? e.kind}</span>
              </span>
              <span className="min-w-0 whitespace-pre-wrap break-words text-sm">
                {e.message}
                {e.by_admin ? <span className="ml-1 text-xs text-subtle">(administrator)</span> : null}
              </span>
            </li>
          ))}
        </ol>
        {inc.status === "open" ? (
          <div className="mt-5 border-t border-border pt-5">
            <NoteForm id={inc.id} onAdded={() => void reload(true)} />
          </div>
        ) : null}
      </Section>

      <Section title="Recovery actions" description="Restart requests sent to the recovery service for this incident, automatic or manual.">
        {inc.actions.length === 0 ? (
          <p className="text-sm text-muted">None.</p>
        ) : (
          <div className="scroll-thin overflow-x-auto">
            <table className="table min-w-[40rem]">
              <thead>
                <tr>
                  <th scope="col">When</th>
                  <th scope="col">Service</th>
                  <th scope="col">By</th>
                  <th scope="col">Result</th>
                  <th scope="col">Message</th>
                </tr>
              </thead>
              <tbody>
                {inc.actions.map((a) => (
                  <tr key={a.id}>
                    <td className="whitespace-nowrap">{formatDateTime(a.at)}</td>
                    <td className="font-mono text-xs">{a.service}</td>
                    <td>{a.automatic ? "Automatic" : "Administrator"}</td>
                    <td>
                      <ActionResultBadge result={a.result} />
                    </td>
                    <td className="text-sm text-muted">{a.message}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Section>

      <details className="card p-5 text-sm">
        <summary className="cursor-pointer font-medium">Raw details</summary>
        <pre className="mt-3 max-h-80 overflow-auto whitespace-pre-wrap rounded-md bg-surface-2 p-3 font-mono text-xs">{JSON.stringify(inc.details, null, 2)}</pre>
      </details>

      <Dialog
        open={resolveOpen}
        onClose={() => setResolveOpen(false)}
        title="Resolve this incident?"
        description="Resolve it once the problem is fixed. If the monitor still sees the problem, it opens a new incident."
        footer={
          <>
            <button type="button" className="btn btn-secondary" onClick={() => setResolveOpen(false)}>
              Cancel
            </button>
            <button
              type="button"
              className="btn btn-primary"
              onClick={async () => {
                setResolveOpen(false);
                await run(() => api(`/api/admin/ops/incidents/${inc.id}/resolve`, { body: { note: resolveNote.trim() } }), "Incident resolved.");
                setResolveNote("");
              }}
            >
              Resolve
            </button>
          </>
        }
      >
        <Field label="Note (optional)" htmlFor="resolve-note">
          <textarea id="resolve-note" className="textarea" rows={3} maxLength={2000} value={resolveNote} onChange={(e) => setResolveNote(e.target.value)} />
        </Field>
      </Dialog>

      <ConfirmDialog
        open={restartOpen}
        onClose={() => setRestartOpen(false)}
        title={`Restart ${inc.service}?`}
        confirmLabel="Restart"
        danger={isProtected}
        onConfirm={async () => {
          if (isProtected && !confirmProtected) throw new Error("Tick the box to confirm restarting a service that holds data.");
          const r = await api<{ message: string }>("/api/admin/ops/restart", {
            body: { service: inc.service, incident_id: inc.id, reason: `manual restart for incident ${inc.id}`, allow_protected: isProtected && confirmProtected },
          });
          setNotice({ kind: "info", text: r.message });
          void reload(true);
        }}
      >
        <p>
          The recovery service restarts the <code>{inc.service}</code> container. Users of that service may see errors for a short while. The request is recorded in
          the timeline and the audit log, and the recovery service may refuse it if the service was restarted moments ago.
        </p>
        {isProtected ? (
          <label className="mt-3 flex items-start gap-2 text-fg">
            <input type="checkbox" className="mt-1" checked={confirmProtected} onChange={(e) => setConfirmProtected(e.target.checked)} />
            <span>
              <strong>{inc.service}</strong> holds data. Restarting it interrupts every user and running job. I understand.
            </span>
          </label>
        ) : null}
      </ConfirmDialog>
    </div>
  );
}
