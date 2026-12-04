// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useCallback, useEffect, useState } from "react";
import { api, errorMessage } from "@/lib/api";
import type { Automation, AutomationVersion, Graph, Problem, WebhookToken } from "@/lib/automation";
import { formatDateTime, relativeTime } from "@/lib/format";
import { IconClock, IconRefresh } from "../icons";
import { Alert, ConfirmDialog } from "../ui";
import { IconWebhook } from "./icons";
import { Switch } from "./shared";

/* ------------------------------------------------------------------ triggers */

export function TriggersPanel({ automation, graph, writable, dirty, enabling, onToggle, onWebhookUrl, onChanged }: {
  automation: Automation;
  graph: Graph;
  writable: boolean;
  dirty: boolean;
  enabling: boolean;
  onToggle: (enabled: boolean) => void;
  onWebhookUrl: (url: string) => void;
  onChanged: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [revoking, setRevoking] = useState(false);
  const schedNode = graph.nodes.find((n) => n.type === "trigger.schedule");
  const hasWebhook = graph.nodes.some((n) => n.type === "trigger.webhook");
  const savedSchedule = automation.triggers?.schedule && typeof automation.triggers.schedule === "object" ? automation.triggers.schedule : null;

  const rotate = async () => {
    setBusy(true);
    setError(null);
    try {
      const t = await api<WebhookToken>(`/automations/${automation.id}/webhook-token`, { method: "POST" });
      onWebhookUrl(t.webhook_url);
      onChanged();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex flex-col gap-4 text-sm">
      <div className="rounded-xl border border-border p-3">
        <div className="flex items-center gap-3">
          <Switch
            checked={automation.enabled}
            onChange={onToggle}
            busy={enabling}
            disabled={!writable}
            label={automation.enabled ? "Disable schedule and webhook triggers" : "Enable schedule and webhook triggers"}
          />
          <div className="min-w-0 flex-1">
            <div className="font-semibold">{automation.enabled ? "Enabled" : "Disabled"}</div>
            <div className="text-xs text-muted">
              Schedules and webhooks start runs only while enabled. Manual and test runs always work for editors.
            </div>
          </div>
        </div>
        {dirty && writable ? <p className="mt-2 text-xs text-warning">Unsaved changes are saved first when you enable.</p> : null}
        {automation.run_as_email ? (
          <p className="mt-2 text-xs text-muted">
            Triggered runs act as <span className="font-semibold text-fg">{automation.run_as_email}</span> (whoever last saved or enabled it).
          </p>
        ) : null}
      </div>

      {error ? <Alert kind="danger">{error}</Alert> : null}

      <section aria-labelledby="trg-sched" className="flex flex-col gap-1.5">
        <h3 id="trg-sched" className="flex items-center gap-1.5 font-semibold">
          <IconClock size={15} /> Schedule
        </h3>
        {schedNode ? (
          <>
            <p className="text-muted">
              <span className="font-mono text-fg">{String(schedNode.config?.cron ?? "")}</span> ({String(schedNode.config?.timezone ?? "UTC")})
              {savedSchedule && (savedSchedule.cron !== schedNode.config?.cron || savedSchedule.timezone !== schedNode.config?.timezone)
                ? " · not saved yet"
                : ""}
            </p>
            {automation.schedule_error ? <Alert kind="warning">{automation.schedule_error}</Alert> : null}
            {automation.enabled && automation.next_runs?.length ? (
              <div>
                <div className="text-xs text-muted">Next runs</div>
                <ul className="text-xs">
                  {automation.next_runs.map((t) => (
                    <li key={t}>{formatDateTime(t)}</li>
                  ))}
                </ul>
              </div>
            ) : automation.enabled ? (
              <p className="text-xs text-muted">Next run times are not available yet.</p>
            ) : (
              <p className="text-xs text-muted">Enable the automation to start the schedule.</p>
            )}
          </>
        ) : (
          <p className="text-muted">No schedule. Add a Schedule trigger from the palette to run on a timetable.</p>
        )}
      </section>

      <section aria-labelledby="trg-hook" className="flex flex-col gap-1.5">
        <h3 id="trg-hook" className="flex items-center gap-1.5 font-semibold">
          <IconWebhook size={15} /> Webhook
        </h3>
        {hasWebhook || automation.webhook.configured ? (
          <>
            {automation.webhook.configured ? (
              <p className="text-muted">
                A secret URL exists, ending in <span className="font-mono text-fg">…{automation.webhook.hint}</span>. It is shown only when created.
              </p>
            ) : (
              <p className="text-muted">The secret URL is created when you enable the automation, or with the button below.</p>
            )}
            {!hasWebhook ? <p className="text-xs text-warning">The workflow has no Webhook trigger, so the URL does nothing.</p> : null}
            {writable ? (
              <div className="flex flex-wrap gap-2">
                <button type="button" className="btn btn-secondary btn-sm" onClick={rotate} disabled={busy}>
                  {busy ? <span className="spinner" aria-hidden="true" /> : <IconRefresh size={14} />}
                  {automation.webhook.configured ? "New URL" : "Create URL"}
                </button>
                {automation.webhook.configured ? (
                  <button type="button" className="btn btn-danger-ghost btn-sm" onClick={() => setRevoking(true)} disabled={busy}>
                    Revoke URL
                  </button>
                ) : null}
              </div>
            ) : null}
            {automation.webhook.configured && writable ? <p className="text-xs text-muted">A new URL replaces the old one immediately.</p> : null}
          </>
        ) : (
          <p className="text-muted">No webhook. Add a Webhook trigger to start runs from other systems.</p>
        )}
      </section>

      <ConfirmDialog
        open={revoking}
        onClose={() => setRevoking(false)}
        danger
        title="Revoke the webhook URL?"
        confirmLabel="Revoke URL"
        onConfirm={async () => {
          await api(`/automations/${automation.id}/webhook-token`, { method: "DELETE" });
          onChanged();
        }}
      >
        Requests to the current URL will get 404. You can create a new URL later.
      </ConfirmDialog>
    </div>
  );
}

/* ------------------------------------------------------------------ versions */

export function VersionsPanel({ automation, writable, refreshKey, onRestore }: {
  automation: Automation;
  writable: boolean;
  refreshKey: number;
  onRestore: (version: number, graph: Graph) => void;
}) {
  const [versions, setVersions] = useState<AutomationVersion[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<number | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      setVersions(await api<AutomationVersion[]>(`/automations/${automation.id}/versions`));
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [automation.id]);

  useEffect(() => {
    load();
  }, [load, refreshKey]);

  const restore = async (v: number) => {
    setBusy(v);
    setError(null);
    try {
      const res = await api<{ version: number; graph: Graph }>(`/automations/${automation.id}/versions/${v}`);
      onRestore(v, res.graph);
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="flex flex-col gap-2 text-sm">
      <p className="text-xs text-muted">Every save that changes the workflow creates a version. Runs record the version they used.</p>
      {error ? <Alert kind="danger">{error}</Alert> : null}
      {versions === null ? (
        error ? null : <div className="skeleton h-32" role="status" aria-label="Loading versions" />
      ) : (
        <ul className="flex flex-col gap-1">
          {versions.map((v) => (
            <li key={v.version} className="flex items-center gap-2 rounded-lg border border-border px-2.5 py-2">
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2">
                  <span className="font-semibold">v{v.version}</span>
                  {v.version === automation.version ? <span className="badge badge-accent">Current</span> : null}
                </div>
                <div className="truncate text-xs text-muted" title={v.note || undefined}>
                  {v.note ? `${v.note} · ` : ""}
                  {v.created_by ?? "unknown"} · <span title={formatDateTime(v.created_at)}>{relativeTime(v.created_at)}</span>
                </div>
              </div>
              {writable ? (
                <button type="button" className="btn btn-ghost btn-sm" onClick={() => restore(v.version)} disabled={busy !== null}>
                  {busy === v.version ? <span className="spinner" aria-hidden="true" /> : null}
                  Restore
                </button>
              ) : null}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/* ------------------------------------------------------------------ problems */

export function ProblemsList({ problems, labels, onSelect }: {
  problems: Problem[];
  labels: Map<string, string>;
  onSelect: (nodeId: string) => void;
}) {
  if (!problems.length) return null;
  return (
    <div className="rounded-lg border border-danger bg-danger-soft/30 p-2.5" role="region" aria-label="Problems">
      <div className="mb-1 text-sm font-semibold text-danger">
        {problems.length} problem{problems.length === 1 ? "" : "s"} to fix before it can run
      </div>
      <ul className="flex flex-col gap-0.5 text-sm">
        {problems.map((p, i) => (
          <li key={i}>
            {p.node_id && labels.has(p.node_id) ? (
              <button type="button" className="cursor-pointer border-0 bg-transparent p-0 text-left text-danger underline" onClick={() => onSelect(p.node_id!)}>
                {labels.get(p.node_id) || p.node_id}
              </button>
            ) : null}
            {p.node_id && labels.has(p.node_id) ? ": " : ""}
            <span className="text-fg">
              {p.field && p.field !== "id" ? `${p.field}: ` : ""}
              {p.message}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}
