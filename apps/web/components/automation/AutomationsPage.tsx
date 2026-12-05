// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, errorMessage } from "@/lib/api";
import { useApp, useRouteWorkspace } from "@/lib/app-context";
import {
  blankGraph,
  TRIGGER_LABEL,
  type Automation,
  type AutomationApproval,
  type TemplateSummary,
} from "@/lib/automation";
import { relativeTime } from "@/lib/format";
import { canManage, canWrite, type Workspace } from "@/lib/types";
import { TopBar } from "../AppShell";
import { IconClock, IconPlus, IconRefresh, IconTrash } from "../icons";
import { Alert, ConfirmDialog, Dialog, EmptyState, ErrorState, Field, PageHeader, SubmitButton } from "../ui";
import { IconFlow, IconWebhook } from "./icons";
import { ApprovalCard, SecretsPanel, StatusBadge, Switch, WebhookDialog } from "./shared";

/* ------------------------------------------------------------------ new automation */

function NewAutomationDialog({ open, workspaceId, onClose }: { open: boolean; workspaceId: string; onClose: () => void }) {
  const router = useRouter();
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [template, setTemplate] = useState<string>("");
  const [templates, setTemplates] = useState<TemplateSummary[] | null>(null);
  const [templatesError, setTemplatesError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setName("");
    setDescription("");
    setTemplate("");
    setError(null);
    setBusy(false);
    if (templates === null) {
      api<TemplateSummary[]>("/automation/templates")
        .then(setTemplates)
        .catch((e) => setTemplatesError(errorMessage(e)));
    }
  }, [open, templates]);

  const pick = (id: string) => {
    setTemplate(id);
    const t = templates?.find((x) => x.id === id);
    if (t) {
      if (!name.trim() || templates?.some((x) => x.name === name)) setName(t.name);
      if (!description.trim() || templates?.some((x) => x.description === description)) setDescription(t.description);
    }
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!name.trim()) return;
    setBusy(true);
    setError(null);
    try {
      const body: Record<string, unknown> = { name: name.trim(), description: description.trim() };
      if (template) body.template_id = template;
      else body.graph = blankGraph();
      const a = await api<Automation>(`/workspaces/${workspaceId}/automations`, { body });
      router.push(`/w/${workspaceId}/automations/${a.id}`);
    } catch (err) {
      setError(errorMessage(err));
      setBusy(false);
    }
  };

  return (
    <Dialog open={open} onClose={() => !busy && onClose()} wide title="New automation" description="Start from scratch or from a template. Nothing runs until you run or enable it.">
      <form onSubmit={submit} className="flex flex-col gap-4 pb-1">
        {error ? <Alert kind="danger">{error}</Alert> : null}
        <fieldset className="flex flex-col gap-2">
          <legend className="label">Start from</legend>
          <div className="grid gap-2 sm:grid-cols-2">
            <TemplateOption id="" title="Blank workflow" about="A manual trigger; add steps yourself." checked={template === ""} onPick={pick} />
            {templates?.map((t) => (
              <TemplateOption key={t.id} id={t.id} title={t.name} about={t.description} checked={template === t.id} onPick={pick} />
            ))}
          </div>
          {templates === null && !templatesError ? <div className="skeleton h-16" role="status" aria-label="Loading templates" /> : null}
          {templatesError ? <p className="hint">Templates are unavailable: {templatesError}</p> : null}
        </fieldset>
        <Field label="Name" htmlFor="auto-name">
          <input id="auto-name" className="input" value={name} maxLength={200} onChange={(e) => setName(e.target.value)} required placeholder="e.g. Morning research digest" />
        </Field>
        <Field label="Description (optional)" htmlFor="auto-desc">
          <textarea id="auto-desc" className="textarea min-h-20" value={description} maxLength={4000} onChange={(e) => setDescription(e.target.value)} />
        </Field>
        <div className="flex justify-end gap-2">
          <button type="button" className="btn btn-secondary" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <SubmitButton busy={busy} disabled={!name.trim()}>
            Create and edit
          </SubmitButton>
        </div>
      </form>
    </Dialog>
  );
}

function TemplateOption({ id, title, about, checked, onPick }: { id: string; title: string; about: string; checked: boolean; onPick: (id: string) => void }) {
  return (
    <label
      className={`flex cursor-pointer gap-2.5 rounded-xl border p-3 text-sm ${checked ? "border-accent bg-accent-soft/50" : "border-border bg-surface hover:bg-surface-2"}`}
    >
      <input type="radio" name="auto-template" className="mt-1" checked={checked} onChange={() => onPick(id)} />
      <span className="min-w-0">
        <span className="block font-semibold">{title}</span>
        <span className="mt-0.5 block text-xs text-muted">{about}</span>
      </span>
    </label>
  );
}

/* ------------------------------------------------------------------ list */

function AutomationRow({ a, ws, writable, onChanged, onDelete, onWebhook, onError }: {
  a: Automation;
  ws: Workspace;
  writable: boolean;
  onChanged: (a: Automation) => void;
  onDelete: () => void;
  onWebhook: (url: string) => void;
  onError: (message: string) => void;
}) {
  const [busy, setBusy] = useState(false);
  const triggers = a.triggers;
  const toggle = async (enabled: boolean) => {
    setBusy(true);
    try {
      const next = await api<Automation>(`/automations/${a.id}/enabled`, { body: { enabled } });
      onChanged({ ...a, ...next, graph: undefined, problems: undefined, triggers: a.triggers, valid: a.valid });
      if (next.webhook_url) onWebhook(next.webhook_url);
    } catch (e) {
      onError(`${a.name}: ${errorMessage(e)}`);
    } finally {
      setBusy(false);
    }
  };
  return (
    <li className="flex flex-wrap items-center gap-x-4 gap-y-2 px-4 py-3.5 sm:px-5">
      <div className="min-w-0 flex-1 basis-64">
        <Link href={`/w/${ws.id}/automations/${a.id}`} className="font-semibold text-fg no-underline hover:underline">
          {a.name}
        </Link>
        {a.description ? <p className="mt-0.5 line-clamp-2 text-sm text-muted">{a.description}</p> : null}
        <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
          {triggers?.schedule ? (
            <span className="badge badge-teal">
              <IconClock size={12} /> Schedule
            </span>
          ) : null}
          {triggers?.webhook ? (
            <span className="badge badge-accent">
              <IconWebhook size={12} /> Webhook
            </span>
          ) : null}
          {a.valid === false ? <span className="badge badge-danger">Needs fixing</span> : null}
          {a.schedule_error ? <span className="badge badge-warning" title={a.schedule_error}>Schedule problem</span> : null}
          <span className="text-xs text-subtle">v{a.version}</span>
        </div>
      </div>
      <div className="flex min-w-40 flex-col items-start gap-0.5 text-sm">
        {a.last_run ? (
          <>
            <StatusBadge status={a.last_run.status} />
            <span className="text-xs text-muted">
              {TRIGGER_LABEL[a.last_run.trigger] ?? a.last_run.trigger} · {relativeTime(a.last_run.created_at)}
            </span>
          </>
        ) : (
          <span className="text-xs text-muted">Never run</span>
        )}
      </div>
      <div className="flex items-center gap-2">
        <Switch
          checked={a.enabled}
          onChange={toggle}
          busy={busy}
          disabled={!writable || (!a.enabled && a.valid === false)}
          label={a.enabled ? `Disable triggers of ${a.name}` : `Enable triggers of ${a.name}`}
        />
        <span className="w-16 text-xs text-muted">{a.enabled ? "Enabled" : "Disabled"}</span>
        {writable ? (
          <button type="button" className="icon-btn" aria-label={`Delete ${a.name}`} onClick={onDelete}>
            <IconTrash size={16} />
          </button>
        ) : null}
      </div>
    </li>
  );
}

function AutomationsView({ ws }: { ws: Workspace }) {
  const writable = canWrite(ws.role);
  const manage = canManage(ws.role);
  const isAdmin = useApp().me.user.is_superadmin;
  const [items, setItems] = useState<Automation[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [approvals, setApprovals] = useState<AutomationApproval[]>([]);
  const [creating, setCreating] = useState(false);
  const [deleting, setDeleting] = useState<Automation | null>(null);
  const [webhookUrl, setWebhookUrl] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const [list, pending] = await Promise.all([
        api<Automation[]>(`/workspaces/${ws.id}/automations`),
        api<AutomationApproval[]>(`/workspaces/${ws.id}/automation-approvals?status=pending`).catch(() => [] as AutomationApproval[]),
      ]);
      setItems(list);
      setApprovals(pending);
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [ws.id]);

  useEffect(() => {
    load();
  }, [load]);

  return (
    <div className="scroll-thin min-h-0 flex-1 overflow-y-auto">
      <div className="mx-auto flex w-full max-w-5xl flex-col gap-5 px-4 py-6 sm:px-6 sm:py-8">
        <PageHeader
          title="Automations"
          description={
            writable
              ? "Workflows that run on a schedule, from a webhook or on demand: search, ask an agent, call APIs, wait for approval and email the result."
              : "Workflows in this workspace. You have read-only access."
          }
          actions={
            <>
              <button type="button" className="btn btn-ghost" onClick={load} aria-label="Refresh">
                <IconRefresh size={16} />
              </button>
              {writable ? (
                <button type="button" className="btn btn-primary" onClick={() => setCreating(true)}>
                  <IconPlus size={16} /> New automation
                </button>
              ) : null}
            </>
          }
        />

        {actionError ? (
          <Alert kind="danger" action={<button type="button" className="btn btn-ghost btn-sm" onClick={() => setActionError(null)}>Dismiss</button>}>
            {actionError}
          </Alert>
        ) : null}

        {approvals.length ? (
          <section className="card" aria-labelledby="approvals-title">
            <div className="border-b border-border px-5 py-4">
              <h2 id="approvals-title" className="text-base font-semibold">
                Waiting for approval
              </h2>
              <p className="mt-0.5 text-sm text-muted">These runs are paused until someone approves or rejects them.</p>
            </div>
            <div className="flex flex-col gap-3 p-4">
              {approvals.map((ap) => (
                <ApprovalCard
                  key={ap.id}
                  approval={ap}
                  writable={writable}
                  manage={manage || isAdmin}
                  showAutomation
                  onDecided={(d) => setApprovals((list) => list.filter((x) => x.id !== d.id))}
                />
              ))}
            </div>
          </section>
        ) : null}

        {error ? (
          <ErrorState title="Couldn't load automations" message={error} onRetry={load} className="card" />
        ) : items === null ? (
          <div className="flex flex-col gap-2" role="status" aria-label="Loading automations">
            <div className="skeleton h-20" />
            <div className="skeleton h-20" />
          </div>
        ) : items.length === 0 ? (
          <EmptyState
            className="card"
            icon={<IconFlow size={22} />}
            title="No automations yet"
            action={
              writable ? (
                <button type="button" className="btn btn-primary" onClick={() => setCreating(true)}>
                  <IconPlus size={16} /> New automation
                </button>
              ) : undefined
            }
          >
            {writable
              ? "Start from a template such as a daily research digest, or build your own workflow step by step."
              : "Nobody has created an automation in this workspace yet."}
          </EmptyState>
        ) : (
          <ul className="card divide-y divide-border" aria-label="Automations">
            {items.map((a) => (
              <AutomationRow
                key={a.id}
                a={a}
                ws={ws}
                writable={writable}
                onChanged={(next) => setItems((list) => list?.map((x) => (x.id === next.id ? { ...x, ...next } : x)) ?? null)}
                onDelete={() => setDeleting(a)}
                onWebhook={setWebhookUrl}
                onError={setActionError}
              />
            ))}
          </ul>
        )}

        {writable ? <SecretsPanel workspaceId={ws.id} manage={manage} /> : null}
      </div>

      <NewAutomationDialog open={creating} workspaceId={ws.id} onClose={() => setCreating(false)} />
      <WebhookDialog url={webhookUrl} onClose={() => setWebhookUrl(null)} />
      <ConfirmDialog
        open={deleting !== null}
        onClose={() => setDeleting(null)}
        danger
        title="Delete automation?"
        confirmLabel="Delete automation"
        onConfirm={async () => {
          if (!deleting) return;
          await api(`/automations/${deleting.id}`, { method: "DELETE" });
          const gone = deleting.id;
          setItems((list) => list?.filter((x) => x.id !== gone) ?? null);
        }}
      >
        <span className="font-semibold text-fg">{deleting?.name}</span>, its versions and its run history will be deleted. Runs in progress
        are cancelled and its schedule and webhook stop.
      </ConfirmDialog>
    </div>
  );
}

export function AutomationsPage({ workspaceId }: { workspaceId: string }) {
  const ws = useRouteWorkspace(workspaceId);
  return (
    <>
      <TopBar title={ws ? `${ws.name} · Automations` : "Automations"} />
      {ws ? (
        <AutomationsView key={ws.id} ws={ws} />
      ) : (
        <WorkspaceMissing />
      )}
    </>
  );
}

export function WorkspaceMissing() {
  return (
    <EmptyState
      className="flex-1"
      icon={<IconFlow size={22} />}
      title="Workspace not found"
      action={
        <Link href="/" className="btn btn-primary">
          Back to chat
        </Link>
      }
    >
      It may have been deleted, or you&apos;re no longer a member.
    </EmptyState>
  );
}
