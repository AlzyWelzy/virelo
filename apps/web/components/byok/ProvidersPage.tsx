// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { useCallback, useEffect, useId, useState, type FormEvent } from "react";
import { api, ApiError, errorMessage } from "@/lib/api";
import { useApp } from "@/lib/app-context";
import { ACK_TEXT, type AIProvider, type ProviderKind, type ProviderKindId, type ProvidersResponse, type WorkspaceModels } from "@/lib/byok";
import { relativeTime } from "@/lib/format";
import { useJobStream } from "@/lib/jobs";
import type { Job } from "@/lib/types";
import { TopBar } from "../AppShell";
import { PasswordInput } from "../PasswordInput";
import { IconArrowLeft, IconBrain, IconDots, IconKey, IconPlus, IconRefresh, IconTrash } from "../icons";
import { Alert, ConfirmDialog, Dialog, DropdownMenu, EmptyState, ErrorState, Field, LoadingState, PageHeader, Section, SubmitButton } from "../ui";
import { ExternalBadge, WorkspaceModelSelect } from "./shared";

const STATUS: Record<AIProvider["status"], { label: string; cls: string }> = {
  untested: { label: "Not tested", cls: "" },
  testing: { label: "Testing…", cls: "badge-info" },
  ok: { label: "Working", cls: "badge-success" },
  failed: { label: "Failed", cls: "badge-danger" },
};

/* ------------------------------------------------------------------ add / edit */

function ProviderDialog({ open, onClose, workspaceId, kinds, provider, onSaved }: {
  open: boolean;
  onClose: () => void;
  workspaceId: string;
  kinds: ProviderKind[];
  provider: AIProvider | null;
  onSaved: (p: AIProvider) => void;
}) {
  const uid = useId();
  const allowed = kinds.filter((k) => k.allowed);
  const [kind, setKind] = useState<ProviderKindId>("openai_compatible");
  const [name, setName] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [key, setKey] = useState("");
  const [models, setModels] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    const first = allowed[0]?.kind ?? "openai_compatible";
    setKind(provider?.kind ?? first);
    setName(provider?.name ?? "");
    setBaseUrl(provider?.base_url ?? "");
    setKey("");
    setModels("");
    setError(null);
    setBusy(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, provider]);

  const spec = kinds.find((k) => k.kind === kind);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const body: Record<string, unknown> = { name: name.trim() };
      if (spec?.needs_base_url) body.base_url = baseUrl.trim();
      if (key.trim()) body.api_key = key.trim();
      const saved = provider
        ? await api<AIProvider>(`/ai-providers/${provider.id}`, { method: "PATCH", body })
        : await api<AIProvider>(`/workspaces/${workspaceId}/ai-providers`, {
            body: { ...body, kind, models: models.split(/[\s,]+/).map((m) => m.trim()).filter(Boolean) },
          });
      setKey("");
      onSaved(saved);
      onClose();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const id = (s: string) => `${uid}-${s}`;
  return (
    <Dialog open={open} onClose={busy ? () => {} : onClose} title={provider ? `Edit ${provider.name}` : "Add an AI provider"} wide>
      <form onSubmit={submit} className="flex flex-col gap-4 pb-5" aria-label={provider ? `Edit ${provider.name}` : "Add an AI provider"}>
        {!provider ? (
          <Field label="Provider" htmlFor={id("kind")} hint={spec?.about}>
            <select id={id("kind")} className="input" value={kind} onChange={(e) => setKind(e.target.value as ProviderKindId)} disabled={busy}>
              {allowed.map((k) => (
                <option key={k.kind} value={k.kind}>
                  {k.label}
                </option>
              ))}
            </select>
          </Field>
        ) : (
          <p className="text-sm text-muted">
            {provider.kind_label}
            {provider.endpoint ? ` · ${provider.endpoint}` : ""}
          </p>
        )}
        <Field label="Name" htmlFor={id("name")} hint="How the workspace sees this provider, for example “Team OpenAI”.">
          <input id={id("name")} className="input" required maxLength={100} value={name} onChange={(e) => setName(e.target.value)} disabled={busy} />
        </Field>
        {spec?.needs_base_url ? (
          <Field
            label="Base URL"
            htmlFor={id("url")}
            hint="The server's OpenAI-compatible API root, for example https://models.example.org/v1. Servers on a private network work only if an administrator allows that host."
          >
            <input id={id("url")} className="input" type="url" inputMode="url" required maxLength={500} placeholder="https://" value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} disabled={busy} />
          </Field>
        ) : spec?.endpoint ? (
          <p className="text-xs text-muted">Requests go to {spec.endpoint} only.</p>
        ) : null}
        <Field
          label={provider ? "Replace API key (optional)" : spec?.key_required === false ? "API key (optional)" : "API key"}
          htmlFor={id("key")}
          hint={
            provider?.key_hint
              ? `Current key ends in ${provider.key_hint.replace("…", "")}. Leave empty to keep it. Keys are stored encrypted and never shown again.`
              : "Stored encrypted. It is never shown again, only its last four characters."
          }
        >
          <PasswordInput
            id={id("key")}
            autoComplete="off"
            spellCheck={false}
            required={!provider && spec?.key_required !== false}
            maxLength={4000}
            value={key}
            onChange={(e) => setKey(e.target.value)}
            disabled={busy}
          />
        </Field>
        {!provider ? (
          <Field label="Models (optional)" htmlFor={id("models")} hint="Model names separated by commas, for example gpt-4o-mini. You can also add them after testing the key.">
            <input id={id("models")} className="input" value={models} onChange={(e) => setModels(e.target.value)} disabled={busy} />
          </Field>
        ) : null}
        {error ? <Alert kind="danger">{error}</Alert> : null}
        <div className="flex justify-end gap-2">
          <button type="button" className="btn btn-secondary" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <SubmitButton busy={busy} disabled={!name.trim() || (!provider && !allowed.length)}>
            {provider ? "Save" : "Add provider"}
          </SubmitButton>
        </div>
      </form>
    </Dialog>
  );
}

/* ------------------------------------------------------------------ one provider */

function ProviderCard({ p, canManage, enabled, onChanged, onEdit, onDelete }: {
  p: AIProvider;
  canManage: boolean;
  enabled: boolean;
  onChanged: () => void;
  onEdit: () => void;
  onDelete: () => void;
}) {
  const uid = useId();
  const [jobId, setJobId] = useState<string | null>(null);
  const [newModel, setNewModel] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  useJobStream(jobId, (j: Job | null) => {
    setJobId(null);
    if (j && j.status === "succeeded") setNotice("The key works.");
    else if (j) setError(j.error || "The test failed.");
    onChanged();
  });

  const act = async (label: string, fn: () => Promise<unknown>) => {
    setBusy(label);
    setError(null);
    setNotice(null);
    try {
      await fn();
      onChanged();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(null);
    }
  };

  const test = (model?: string) =>
    act("test", async () => {
      const r = await api<{ job: Job }>(`/ai-providers/${p.id}/test`, { body: model ? { model } : {} });
      setJobId(r.job.id);
    });

  const addModel = (e: FormEvent) => {
    e.preventDefault();
    const m = newModel.trim();
    if (!m) return;
    act("add", async () => {
      await api(`/ai-providers/${p.id}/models`, { body: { model: m } });
      setNewModel("");
    });
  };

  const st = STATUS[jobId ? "testing" : p.status];
  const testing = jobId !== null || p.status === "testing";
  const enabledModels = p.models.filter((m) => m.enabled);
  const id = (s: string) => `${uid}-${s}`;
  return (
    <li className="rounded-xl border border-border p-4" aria-label={p.name}>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h3 className="flex flex-wrap items-center gap-2 font-semibold">
            {p.name}
            <span className={`badge ${st.cls}`}>{st.label}</span>
            {!p.enabled ? <span className="badge">Disabled</span> : null}
          </h3>
          <p className="mt-0.5 text-sm text-muted">
            {p.kind_label}
            {p.endpoint ? ` · ${p.endpoint}` : ""}
          </p>
          <p className="mt-1 flex items-center gap-1.5 text-xs text-muted">
            <IconKey size={12} />
            {p.key_set ? `Key ending in ${(p.key_hint ?? "").replace("…", "") || "(short key)"}` : "No key"}
            {p.last_tested_at ? ` · tested ${relativeTime(p.last_tested_at)}` : ""}
          </p>
        </div>
        {canManage ? (
          <div className="flex items-center gap-1.5">
            <button type="button" className="btn btn-secondary btn-sm" onClick={() => test(enabledModels[0]?.model)} disabled={!enabled || !p.usable || testing || busy !== null} aria-busy={testing}>
              {testing ? <span className="spinner" aria-hidden="true" /> : <IconRefresh size={14} />} Test
            </button>
            <DropdownMenu align="right" label={`Actions for ${p.name}`} trigger={<IconDots size={18} />}>
              {(close) => (
                <>
                  <button type="button" role="menuitem" className="menu-item" onClick={() => { close(); onEdit(); }}>
                    Edit name, URL or key
                  </button>
                  <button
                    type="button"
                    role="menuitem"
                    className="menu-item"
                    disabled={!p.enabled && !enabled}
                    onClick={() => {
                      close();
                      act("toggle", () => api(`/ai-providers/${p.id}`, { method: "PATCH", body: { enabled: !p.enabled } }));
                    }}
                  >
                    {p.enabled ? "Disable" : "Enable"}
                  </button>
                  <div className="menu-sep" />
                  <button type="button" role="menuitem" className="menu-item text-danger" onClick={() => { close(); onDelete(); }}>
                    <IconTrash size={16} /> Remove provider and key
                  </button>
                </>
              )}
            </DropdownMenu>
          </div>
        ) : null}
      </div>

      {p.unavailable_reason && enabled ? (
        <Alert kind="warning" className="mt-3">
          {p.unavailable_reason}
        </Alert>
      ) : null}
      {p.status === "failed" && p.last_error && !jobId ? (
        <Alert kind="danger" className="mt-3" title="Last test failed">
          {p.last_error}
        </Alert>
      ) : null}
      {error ? (
        <Alert kind="danger" className="mt-3">
          {error}
        </Alert>
      ) : null}
      {notice ? (
        <Alert kind="success" className="mt-3">
          {notice}
        </Alert>
      ) : null}

      <div className="mt-4">
        <h4 className="text-sm font-semibold">Models</h4>
        {p.models.length === 0 ? (
          <p className="mt-1 text-sm text-muted">No models yet. {canManage ? "Add one below; testing the key lists what the provider offers." : ""}</p>
        ) : (
          <ul className="mt-2 divide-y divide-border rounded-lg border border-border">
            {p.models.map((m) => (
              <li key={m.id} className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-sm">
                <span className="min-w-0">
                  <span className="font-medium">{m.label}</span>
                  {m.label !== m.model ? <span className="ml-1.5 text-xs text-muted">{m.model}</span> : null}
                  {!m.enabled ? <span className="badge ml-2">Disabled</span> : null}
                </span>
                {canManage ? (
                  <span className="flex items-center gap-1">
                    <button type="button" className="btn btn-ghost btn-sm" disabled={busy !== null || testing || !p.usable || !m.enabled} onClick={() => test(m.model)}>
                      Test
                    </button>
                    <button
                      type="button"
                      className="btn btn-ghost btn-sm"
                      disabled={busy !== null}
                      onClick={() => act("model", () => api(`/ai-models/${m.id}`, { method: "PATCH", body: { enabled: !m.enabled } }))}
                    >
                      {m.enabled ? "Disable" : "Enable"}
                    </button>
                    <button
                      type="button"
                      className="icon-btn"
                      aria-label={`Remove model ${m.model}`}
                      disabled={busy !== null}
                      onClick={() => act("model", () => api(`/ai-models/${m.id}`, { method: "DELETE" }))}
                    >
                      <IconTrash size={15} />
                    </button>
                  </span>
                ) : null}
              </li>
            ))}
          </ul>
        )}
        {canManage && enabled ? (
          <form onSubmit={addModel} className="mt-3 flex flex-wrap items-end gap-2" aria-label={`Add a model to ${p.name}`}>
            <div className="min-w-48 flex-1">
              <label className="label" htmlFor={id("model")}>
                Add a model
              </label>
              <input
                id={id("model")}
                className="input"
                list={p.available_models.length ? id("models") : undefined}
                placeholder={p.available_models[0] ?? "model name"}
                maxLength={200}
                value={newModel}
                onChange={(e) => setNewModel(e.target.value)}
              />
              {p.available_models.length ? (
                <datalist id={id("models")}>
                  {p.available_models.map((m) => (
                    <option key={m} value={m} />
                  ))}
                </datalist>
              ) : null}
            </div>
            <SubmitButton busy={busy === "add"} className="btn btn-secondary" disabled={!newModel.trim()}>
              <IconPlus size={14} /> Add
            </SubmitButton>
          </form>
        ) : null}
        {p.available_models.length ? (
          <p className="mt-1.5 text-xs text-muted">The provider lists {p.available_models.length} model{p.available_models.length === 1 ? "" : "s"}.</p>
        ) : null}
      </div>
    </li>
  );
}

/* ------------------------------------------------------------------ workspace default */

function DefaultModel({ workspaceId, data, canManage, onSaved }: {
  workspaceId: string;
  data: ProvidersResponse;
  canManage: boolean;
  onSaved: () => void;
}) {
  const uid = useId();
  const [value, setValue] = useState(data.default_model_id ?? "");
  const [models, setModels] = useState<WorkspaceModels | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);

  useEffect(() => {
    setValue(data.default_model_id ?? "");
    api<WorkspaceModels>(`/workspaces/${workspaceId}/ai-models`)
      .then(setModels)
      .catch((e) => setError(errorMessage(e)));
  }, [workspaceId, data]);

  const save = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    setSaved(false);
    try {
      await api(`/workspaces/${workspaceId}/ai-settings`, { method: "PUT", body: { default_model_id: value || null } });
      setSaved(true);
      onSaved();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Section title="Default model" description="Used for new chats in this workspace unless a conversation or its agent chooses another model.">
      <form onSubmit={save} className="flex flex-col gap-3" aria-label="Default model">
        <Field label="Workspace default" htmlFor={`${uid}-default`} hint="The local model keeps every message on this server.">
          <WorkspaceModelSelect id={`${uid}-default`} value={value} onChange={(v) => { setValue(v); setSaved(false); }} models={models} disabled={!canManage || busy} />
        </Field>
        {error ? <Alert kind="danger">{error}</Alert> : null}
        {saved ? <Alert kind="success">Saved.</Alert> : null}
        {canManage ? (
          <div>
            <SubmitButton busy={busy} disabled={(data.default_model_id ?? "") === value}>
              Save default
            </SubmitButton>
          </div>
        ) : null}
      </form>
    </Section>
  );
}

/* ------------------------------------------------------------------ page */

export function ProvidersPage({ workspaceId }: { workspaceId: string }) {
  const { workspaces, workspace: current, setWorkspaceId } = useApp();
  const [data, setData] = useState<ProvidersResponse | null>(null);
  const [state, setState] = useState<"loading" | "ready" | "error" | "notfound">("loading");
  const [error, setError] = useState("");
  const [dialog, setDialog] = useState<{ provider: AIProvider | null } | null>(null);
  const [deleting, setDeleting] = useState<AIProvider | null>(null);
  const ws = workspaces.find((w) => w.id === workspaceId);

  const load = useCallback(async () => {
    try {
      setData(await api<ProvidersResponse>(`/workspaces/${workspaceId}/ai-providers`));
      setState("ready");
    } catch (e) {
      if (e instanceof ApiError && (e.status === 404 || e.status === 422)) setState("notfound");
      else {
        setError(errorMessage(e));
        setState("error");
      }
    }
  }, [workspaceId]);

  useEffect(() => {
    setState("loading");
    load();
  }, [load]);

  useEffect(() => {
    if (state === "ready" && current?.id !== workspaceId && workspaces.some((w) => w.id === workspaceId)) setWorkspaceId(workspaceId);
  }, [state, current?.id, workspaceId, workspaces, setWorkspaceId]);

  // Keep a running key test's status fresh.
  useEffect(() => {
    if (!data?.providers.some((p) => p.status === "testing")) return;
    const t = setInterval(load, 3000);
    return () => clearInterval(t);
  }, [data, load]);

  const canManage = data?.can_manage ?? false;
  const enabled = data?.enabled ?? false;
  const anyAllowed = data?.kinds.some((k) => k.allowed) ?? false;

  return (
    <>
      <TopBar title={ws ? `${ws.name} · AI providers` : "AI providers"}>
        <Link href="/" className="btn btn-ghost btn-sm">
          <IconArrowLeft size={15} /> <span className="hidden sm:inline">Back to chat</span>
        </Link>
      </TopBar>
      <div className="scroll-thin min-h-0 flex-1 overflow-y-auto">
        {state === "loading" ? (
          <LoadingState label="Loading AI providers…" className="h-full" />
        ) : state === "notfound" ? (
          <EmptyState className="h-full" icon={<IconBrain size={22} />} title="Workspace not found" action={<Link href="/" className="btn btn-primary">Back to chat</Link>}>
            It may have been deleted, or you&apos;re not a member.
          </EmptyState>
        ) : state === "error" || !data ? (
          <ErrorState className="h-full" title="Couldn't load AI providers" message={error} onRetry={load} />
        ) : (
          <div className="mx-auto flex w-full max-w-3xl flex-col gap-6 px-4 py-6 sm:px-6 sm:py-8">
            <PageHeader
              title="AI providers"
              description="Bring your own key for external models. The local model on this server stays the default."
              actions={
                canManage && enabled && anyAllowed ? (
                  <button type="button" className="btn btn-primary" onClick={() => setDialog({ provider: null })}>
                    <IconPlus size={16} /> Add provider
                  </button>
                ) : null
              }
            />
            {!enabled ? (
              <Alert kind="info" title="External AI providers are switched off on this installation">
                Everything runs on the local model. An administrator can switch external providers on in the admin console. Keys already stored here are kept, encrypted, but are not used while the switch is off.
              </Alert>
            ) : (
              <Alert kind="warning" title="Data leaves this server when an external model is used">
                {ACK_TEXT}
              </Alert>
            )}
            {!canManage ? <p className="text-sm text-muted">Only workspace owners and admins can add providers and keys. You can choose these models in chats.</p> : null}

            <Section title="Providers" description="Each provider's key is stored encrypted for this workspace only and is never shown again.">
              {data.providers.length === 0 ? (
                <EmptyState
                  icon={<IconBrain size={22} />}
                  title="No external providers"
                  action={
                    canManage && enabled && anyAllowed ? (
                      <button type="button" className="btn btn-secondary" onClick={() => setDialog({ provider: null })}>
                        <IconPlus size={16} /> Add provider
                      </button>
                    ) : null
                  }
                >
                  {enabled ? (anyAllowed ? "Add an OpenAI-compatible server or a hosted provider with your own key." : "An administrator has not allowed any provider type.") : "Chats use the local model."}
                </EmptyState>
              ) : (
                <ul className="flex flex-col gap-3">
                  {data.providers.map((p) => (
                    <ProviderCard
                      key={p.id}
                      p={p}
                      canManage={canManage}
                      enabled={enabled}
                      onChanged={load}
                      onEdit={() => setDialog({ provider: p })}
                      onDelete={() => setDeleting(p)}
                    />
                  ))}
                </ul>
              )}
            </Section>

            <DefaultModel workspaceId={workspaceId} data={data} canManage={canManage} onSaved={load} />

            <p className="flex flex-wrap items-center gap-2 text-xs text-muted">
              <ExternalBadge /> marks external models wherever you can choose a model: chats, agents and evaluations.
            </p>
          </div>
        )}
      </div>
      {data ? (
        <ProviderDialog
          open={dialog !== null}
          onClose={() => setDialog(null)}
          workspaceId={workspaceId}
          kinds={data.kinds}
          provider={dialog?.provider ?? null}
          onSaved={load}
        />
      ) : null}
      <ConfirmDialog
        open={deleting !== null}
        onClose={() => setDeleting(null)}
        onConfirm={async () => {
          if (!deleting) return;
          try {
            await api(`/ai-providers/${deleting.id}`, { method: "DELETE" });
          } catch (e) {
            throw new Error(errorMessage(e));
          }
          await load();
        }}
        title={deleting ? `Remove ${deleting.name}?` : "Remove provider?"}
        confirmLabel="Remove"
        danger
      >
        Its key and models are deleted. Conversations and agents that chose one of its models use the local model again.
      </ConfirmDialog>
    </>
  );
}
