// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useCallback, useEffect, useId, useState, type FormEvent } from "react";
import { api, errorMessage } from "@/lib/api";
import {
  RUN_STATUS_LABEL,
  SECRET_NAME_RE,
  statusBadgeClass,
  type AutomationApproval,
  type AutomationSecret,
} from "@/lib/automation";
import { formatDateTime, relativeTime } from "@/lib/format";
import { IconKey, IconPlus, IconTrash } from "../icons";
import { Alert, ConfirmDialog, CopyButton, Dialog, EmptyState, Field, SubmitButton } from "../ui";

/* ------------------------------------------------------------------ small pieces */

export function StatusBadge({ status }: { status: string }) {
  return <span className={statusBadgeClass(status)}>{RUN_STATUS_LABEL[status] ?? status}</span>;
}

/** An accessible on/off switch. */
export function Switch({ checked, onChange, label, disabled, busy }: {
  checked: boolean;
  onChange: (next: boolean) => void;
  label: string;
  disabled?: boolean;
  busy?: boolean;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      title={label}
      disabled={disabled || busy}
      aria-busy={busy}
      onClick={() => onChange(!checked)}
      className={`relative inline-flex h-5 w-9 shrink-0 cursor-pointer items-center rounded-full border-0 transition-colors disabled:cursor-not-allowed disabled:opacity-55 ${
        checked ? "bg-accent" : "bg-border-strong"
      }`}
    >
      <span
        aria-hidden="true"
        className={`inline-block h-4 w-4 rounded-full bg-surface shadow transition-transform ${checked ? "translate-x-[1.125rem]" : "translate-x-0.5"}`}
      />
    </button>
  );
}

export function JsonBlock({ value, label }: { value: unknown; label?: string }) {
  const text = typeof value === "string" ? value : JSON.stringify(value, null, 2);
  return (
    <div className="relative">
      {label ? <div className="mb-1 text-[0.7rem] font-semibold uppercase tracking-wider text-subtle">{label}</div> : null}
      <pre className="scroll-thin max-h-72 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-border bg-surface-2 p-2.5 font-mono text-xs text-fg">
        {text}
      </pre>
    </div>
  );
}

/* ------------------------------------------------------------------ approvals */

export function ApprovalCard({ approval, writable, manage = false, onDecided, showAutomation = false }: {
  approval: AutomationApproval;
  writable: boolean;
  /** Workspace owner or admin (or installation administrator): may decide high-risk steps. */
  manage?: boolean;
  onDecided: (a: AutomationApproval) => void;
  showAutomation?: boolean;
}) {
  const id = useId();
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState<"approve" | "reject" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const expired = approval.expires_at ? new Date(approval.expires_at).getTime() < Date.now() : false;
  const pending = approval.status === "pending" && !expired;
  const highRisk = approval.risk === "high";

  const decide = async (approve: boolean) => {
    setBusy(approve ? "approve" : "reject");
    setError(null);
    try {
      const a = await api<AutomationApproval>(`/automation-approvals/${approval.id}/decide`, { body: { approve, comment: comment.trim() } });
      onDecided(a);
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="rounded-xl border border-warning bg-warning-soft/40 p-3.5" aria-labelledby={`${id}-t`}>
      <div className="flex flex-wrap items-start gap-2">
        <div className="min-w-0 flex-1">
          <div id={`${id}-t`} className="font-semibold">
            {approval.title}
          </div>
          <div className="mt-0.5 text-xs text-muted">
            {showAutomation && approval.automation_name ? <>{approval.automation_name} · </> : null}
            Step <span className="font-mono">{approval.node_id}</span> · requested {relativeTime(approval.created_at)}
            {approval.expires_at ? (
              <>
                {" "}
                · {expired ? "expired" : "expires"} {formatDateTime(approval.expires_at)}
              </>
            ) : null}
          </div>
        </div>
        <StatusBadge status={expired && approval.status === "pending" ? "expired" : approval.status} />
      </div>
      {approval.message ? <p className="mt-2 whitespace-pre-wrap break-words text-sm">{approval.message}</p> : null}
      {approval.status !== "pending" && approval.decided_by ? (
        <p className="mt-2 text-xs text-muted">
          {RUN_STATUS_LABEL[approval.status] ?? approval.status} by {approval.decided_by}
          {approval.comment ? <>: “{approval.comment}”</> : null}
        </p>
      ) : null}
      {pending && highRisk ? <p className="mt-2 text-xs font-medium text-warning">High-risk: the workflow then calls another service.</p> : null}
      {pending && writable && (manage || !highRisk) ? (
        <div className="mt-3 flex flex-col gap-2">
          {error ? <Alert kind="danger">{error}</Alert> : null}
          <label className="sr-only" htmlFor={`${id}-c`}>
            Comment (optional)
          </label>
          <input id={`${id}-c`} className="input" placeholder="Comment (optional)" maxLength={2000} value={comment} onChange={(e) => setComment(e.target.value)} />
          <div className="flex justify-end gap-2">
            <button type="button" className="btn btn-secondary btn-sm" onClick={() => decide(false)} disabled={busy !== null}>
              {busy === "reject" ? <span className="spinner" aria-hidden="true" /> : null}
              Reject
            </button>
            <button type="button" className="btn btn-primary btn-sm" onClick={() => decide(true)} disabled={busy !== null}>
              {busy === "approve" ? <span className="spinner" aria-hidden="true" /> : null}
              Approve
            </button>
          </div>
        </div>
      ) : pending && writable ? (
        <p className="mt-2 text-xs text-muted">Only workspace owners and admins can approve or reject high-risk steps.</p>
      ) : pending ? (
        <p className="mt-2 text-xs text-muted">Viewers can&apos;t approve or reject runs.</p>
      ) : null}
    </div>
  );
}

/* ------------------------------------------------------------------ webhook URL (shown once) */

export function WebhookDialog({ url, onClose }: { url: string | null; onClose: () => void }) {
  const curl = url ? `curl -X POST -H 'Content-Type: application/json' -d '{"hello":"world"}' ${url}` : "";
  return (
    <Dialog
      open={url !== null}
      onClose={onClose}
      wide
      title="Webhook URL"
      description="Anyone with this URL can start the workflow, so treat it like a password. It is shown only now; if you lose it, create a new one."
      footer={
        <button type="button" className="btn btn-primary" onClick={onClose}>
          Done
        </button>
      }
    >
      {url ? (
        <div className="flex flex-col gap-4">
          <Field label="URL" htmlFor="webhook-url">
            <div className="flex gap-2">
              <input id="webhook-url" className="input font-mono text-xs" readOnly value={url} onFocus={(e) => e.currentTarget.select()} />
              <CopyButton text={url} className="btn btn-secondary" />
            </div>
          </Field>
          <div>
            <div className="mb-1 flex items-center justify-between">
              <span className="label mb-0">Try it</span>
              <CopyButton text={curl} />
            </div>
            <pre className="scroll-thin overflow-x-auto rounded-lg border border-border bg-surface-2 p-2.5 font-mono text-xs">{curl}</pre>
            <p className="hint">
              The request body is available to the workflow as <code>{"{{ trigger.body }}"}</code>, with <code>trigger.headers</code> and{" "}
              <code>trigger.query</code>. Requests are rate limited.
            </p>
          </div>
        </div>
      ) : null}
    </Dialog>
  );
}

/* ------------------------------------------------------------------ secrets */

function parseHosts(text: string): string[] {
  return text
    .split(/[\s,]+/)
    .map((h) => h.trim().toLowerCase())
    .filter(Boolean);
}

const HOST_RE = /^(\*\.)?[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*$/;

function SecretDialog({ open, workspaceId, editing, onClose, onSaved }: {
  open: boolean;
  workspaceId: string;
  editing: AutomationSecret | null;
  onClose: () => void;
  onSaved: (s: AutomationSecret) => void;
}) {
  const [name, setName] = useState("");
  const [value, setValue] = useState("");
  const [hosts, setHosts] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (open) {
      setName(editing?.name ?? "");
      setValue("");
      setHosts((editing?.allowed_hosts ?? []).join("\n"));
      setError(null);
      setBusy(false);
    }
  }, [open, editing]);

  const hostList = parseHosts(hosts);
  const badHost = hostList.find((h) => !HOST_RE.test(h));
  const nameError = name && !SECRET_NAME_RE.test(name) ? "Use A–Z, 0–9 and _, starting with a letter (e.g. GITHUB_TOKEN)." : null;

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!SECRET_NAME_RE.test(name) || !value || hostList.length === 0 || badHost) return;
    setBusy(true);
    setError(null);
    try {
      const s = await api<AutomationSecret>(`/workspaces/${workspaceId}/automation-secrets/${encodeURIComponent(name)}`, {
        method: "PUT",
        body: { value, allowed_hosts: hostList },
      });
      onSaved({ ...s, allowed_hosts: s.allowed_hosts ?? hostList });
      onClose();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog
      open={open}
      onClose={() => !busy && onClose()}
      title={editing ? `Replace ${editing.name}` : "New secret"}
      description="Secrets are stored encrypted and can't be read back. HTTP request nodes can send them, as {{ secrets.NAME }}, only to the hosts you allow."
    >
      <form onSubmit={submit} className="flex flex-col gap-4 pb-1">
        {error ? <Alert kind="danger">{error}</Alert> : null}
        <Field label="Name" htmlFor="secret-name" error={nameError}>
          <input
            id="secret-name"
            className="input font-mono"
            value={name}
            maxLength={64}
            onChange={(e) => setName(e.target.value.toUpperCase())}
            disabled={!!editing}
            required
            autoFocus={!editing}
            placeholder="GITHUB_TOKEN"
            aria-invalid={!!nameError}
          />
        </Field>
        <Field label={editing ? "New value" : "Value"} htmlFor="secret-value" hint="Write-only: nobody can see it again after saving.">
          <input
            id="secret-value"
            className="input font-mono"
            type="password"
            autoComplete="off"
            value={value}
            maxLength={8000}
            onChange={(e) => setValue(e.target.value)}
            required
            autoFocus={!!editing}
          />
        </Field>
        <Field
          label="Allowed hosts"
          htmlFor="secret-hosts"
          error={badHost ? `“${badHost}” is not a host name.` : null}
          hint="One per line, e.g. api.github.com or *.example.com. Requests that use this secret to any other host are refused."
        >
          <textarea
            id="secret-hosts"
            className="textarea min-h-20 font-mono text-sm"
            value={hosts}
            onChange={(e) => setHosts(e.target.value)}
            required
            aria-invalid={!!badHost}
          />
        </Field>
        <div className="flex justify-end gap-2">
          <button type="button" className="btn btn-secondary" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <SubmitButton busy={busy} disabled={!SECRET_NAME_RE.test(name) || !value || hostList.length === 0 || !!badHost}>
            Save secret
          </SubmitButton>
        </div>
      </form>
    </Dialog>
  );
}

/** Workspace automation secrets. Writers see names and hosts; owners and admins add, replace and delete. */
export function SecretsPanel({ workspaceId, manage }: { workspaceId: string; manage: boolean }) {
  const [secrets, setSecrets] = useState<AutomationSecret[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [dialog, setDialog] = useState<{ editing: AutomationSecret | null } | null>(null);
  const [deleting, setDeleting] = useState<AutomationSecret | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      setSecrets(await api<AutomationSecret[]>(`/workspaces/${workspaceId}/automation-secrets`));
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [workspaceId]);

  useEffect(() => {
    load();
  }, [load]);

  return (
    <section className="card" aria-labelledby="secrets-title">
      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-border px-5 py-4">
        <div className="min-w-0">
          <h2 id="secrets-title" className="text-base font-semibold">
            Secrets
          </h2>
          <p className="mt-0.5 text-sm text-muted">
            API keys and tokens for HTTP request nodes. A secret is only sent to its allowed hosts and is hidden in run history.
          </p>
        </div>
        {manage ? (
          <button type="button" className="btn btn-secondary btn-sm" onClick={() => setDialog({ editing: null })}>
            <IconPlus size={14} /> New secret
          </button>
        ) : null}
      </div>
      <div className="p-2 sm:p-3">
        {error ? (
          <Alert kind="danger" action={<button type="button" className="btn btn-ghost btn-sm" onClick={load}>Retry</button>}>
            {error}
          </Alert>
        ) : secrets === null ? (
          <div className="skeleton m-2 h-16" role="status" aria-label="Loading secrets" />
        ) : secrets.length === 0 ? (
          <EmptyState icon={<IconKey size={20} />} title="No secrets" className="py-6">
            {manage ? "Add one to call APIs that need a key." : "Owners and admins can add secrets."}
          </EmptyState>
        ) : (
          <ul className="divide-y divide-border">
            {secrets.map((s) => (
              <li key={s.name} className="flex flex-wrap items-center gap-3 px-3 py-2.5">
                <IconKey size={15} className="shrink-0 text-muted" />
                <div className="min-w-0 flex-1">
                  <div className="font-mono text-sm font-semibold">{s.name}</div>
                  <div className="truncate text-xs text-muted" title={(s.allowed_hosts ?? []).join(", ")}>
                    {(s.allowed_hosts ?? []).length ? `Only to ${(s.allowed_hosts ?? []).join(", ")}` : "No allowed hosts"} · updated{" "}
                    {relativeTime(s.updated_at)}
                  </div>
                </div>
                {manage ? (
                  <div className="flex gap-1">
                    <button type="button" className="btn btn-ghost btn-sm" onClick={() => setDialog({ editing: s })}>
                      Replace
                    </button>
                    <button type="button" className="icon-btn" aria-label={`Delete ${s.name}`} onClick={() => setDeleting(s)}>
                      <IconTrash size={15} />
                    </button>
                  </div>
                ) : null}
              </li>
            ))}
          </ul>
        )}
      </div>
      <SecretDialog
        open={dialog !== null}
        workspaceId={workspaceId}
        editing={dialog?.editing ?? null}
        onClose={() => setDialog(null)}
        onSaved={(s) => setSecrets((list) => [...(list ?? []).filter((x) => x.name !== s.name), s].sort((a, b) => a.name.localeCompare(b.name)))}
      />
      <ConfirmDialog
        open={deleting !== null}
        onClose={() => setDeleting(null)}
        danger
        title="Delete secret?"
        confirmLabel="Delete secret"
        onConfirm={async () => {
          if (!deleting) return;
          await api(`/workspaces/${workspaceId}/automation-secrets/${encodeURIComponent(deleting.name)}`, { method: "DELETE" });
          const gone = deleting.name;
          setSecrets((list) => list?.filter((x) => x.name !== gone) ?? null);
        }}
      >
        Workflows that use <span className="font-mono font-semibold text-fg">{deleting?.name}</span> will fail until a secret with that name is
        added again.
      </ConfirmDialog>
    </section>
  );
}
