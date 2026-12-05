// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, errorMessage } from "@/lib/api";
import { formatDate, relativeTime } from "@/lib/format";
import type { ApiKey, ApiKeyOptions, NewApiKey } from "@/lib/types";
import { IconKey, IconPlus } from "../icons";
import { Alert, ConfirmDialog, CopyButton, Dialog, EmptyState, ErrorState, Field, Section, SubmitButton } from "../ui";

const PROTOCOL_LABELS: Record<string, string> = {
  openai_chat: "OpenAI Chat Completions",
  openai_responses: "OpenAI Responses",
  openai_completions: "OpenAI Completions",
  anthropic: "Anthropic Messages",
  embeddings: "Embeddings",
  rerank: "Rerank",
  fim: "Autocomplete (fill-in-the-middle)",
};

const EXPIRY = [
  { value: "", label: "Never" },
  { value: "7", label: "In 7 days" },
  { value: "30", label: "In 30 days" },
  { value: "90", label: "In 90 days" },
  { value: "365", label: "In a year" },
];

type Form = {
  name: string;
  kind: "api" | "inference";
  expires: string;
  models: string[];
  protocols: string[];
  rpm: string;
  tpd: string;
};

const EMPTY: Form = { name: "", kind: "inference", expires: "", models: [], protocols: [], rpm: "", tpd: "" };

function toggle(list: string[], v: string): string[] {
  return list.includes(v) ? list.filter((x) => x !== v) : [...list, v];
}

function limitsText(k: ApiKey): string {
  const parts: string[] = [];
  if (k.allowed_models.length) parts.push(k.allowed_models.join(", "));
  if (k.allowed_protocols.length) parts.push(k.allowed_protocols.map((p) => PROTOCOL_LABELS[p] ?? p).join(", "));
  if (k.requests_per_minute) parts.push(`${k.requests_per_minute}/min`);
  if (k.tokens_per_day) parts.push(`${k.tokens_per_day.toLocaleString()} tokens/day`);
  return parts.join(" · ");
}

export function ApiKeys() {
  const [keys, setKeys] = useState<ApiKey[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [form, setForm] = useState<Form>(EMPTY);
  const [options, setOptions] = useState<ApiKeyOptions | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [created, setCreated] = useState<NewApiKey | null>(null);
  const [revoking, setRevoking] = useState<ApiKey | null>(null);
  const [showRevoked, setShowRevoked] = useState(false);

  const load = useCallback(async () => {
    setLoadError(null);
    try {
      setKeys(await api<ApiKey[]>("/auth/api-keys"));
    } catch (e) {
      setLoadError(errorMessage(e));
    }
  }, []);

  useEffect(() => {
    load();
    api<ApiKeyOptions>("/auth/api-keys/options").then(setOptions, () => setOptions(null));
  }, [load]);

  const set = <K extends keyof Form>(k: K, v: Form[K]) => setForm((f) => ({ ...f, [k]: v }));
  const positive = (v: string) => (v.trim() ? Math.max(1, Math.floor(Number(v))) : null);

  const create = async (e: FormEvent) => {
    e.preventDefault();
    if (!form.name.trim()) return;
    setBusy(true);
    setError(null);
    try {
      const k = await api<NewApiKey>("/auth/api-keys", {
        body: {
          name: form.name.trim(),
          kind: form.kind,
          expires_in_days: form.expires ? Number(form.expires) : null,
          allowed_models: form.models,
          allowed_protocols: form.protocols,
          requests_per_minute: positive(form.rpm),
          tokens_per_day: positive(form.tpd),
        },
      });
      setCreating(false);
      setForm(EMPTY);
      setCreated(k);
      await load();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const active = keys?.filter((k) => !k.revoked_at) ?? [];
  const revoked = keys?.filter((k) => k.revoked_at) ?? [];
  const shown = showRevoked ? [...active, ...revoked] : active;

  return (
    <Section
      id="api-keys"
      title="API keys"
      description="Connect IDEs, coding agents and scripts. An inference key only reaches the models (OpenAI- and Anthropic-compatible endpoints); a full API key acts as you everywhere."
    >
      <div className="flex flex-col gap-4">
        {loadError ? (
          <ErrorState title="Couldn't load API keys" message={loadError} onRetry={load} className="py-6" />
        ) : !keys ? (
          <div className="skeleton h-14" role="status" aria-label="Loading API keys" />
        ) : shown.length === 0 ? (
          <EmptyState icon={<IconKey size={22} />} title="No API keys" className="py-6">
            Send a key as <code className="font-mono text-xs">Authorization: Bearer vk_…</code>. See the API documentation at{" "}
            <a href="/docs/api">/docs/api</a>.
          </EmptyState>
        ) : (
          <div className="overflow-x-auto rounded-xl border border-border">
            <table className="w-full text-left text-sm">
              <thead className="bg-surface-2 text-xs uppercase tracking-wide text-subtle">
                <tr>
                  <th scope="col" className="px-4 py-2.5 font-semibold">Name</th>
                  <th scope="col" className="px-4 py-2.5 font-semibold">Key</th>
                  <th scope="col" className="hidden px-4 py-2.5 font-semibold md:table-cell">Access</th>
                  <th scope="col" className="hidden px-4 py-2.5 font-semibold sm:table-cell">Created</th>
                  <th scope="col" className="hidden px-4 py-2.5 font-semibold sm:table-cell">Last used</th>
                  <th scope="col" className="px-4 py-2.5"><span className="sr-only">Actions</span></th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {shown.map((k) => (
                  <tr key={k.id} className={k.revoked_at ? "text-muted" : undefined}>
                    <td className="max-w-[12rem] truncate px-4 py-3 font-medium">{k.name}</td>
                    <td className="px-4 py-3 font-mono text-xs">{k.prefix}…</td>
                    <td className="hidden px-4 py-3 md:table-cell">
                      <span className="badge">{k.kind === "inference" ? "Models only" : "Full API"}</span>
                      {k.expires_at ? (
                        <span className="ml-2 text-xs text-muted">
                          {new Date(k.expires_at) < new Date() ? "Expired" : `Expires ${formatDate(k.expires_at)}`}
                        </span>
                      ) : null}
                      {limitsText(k) ? <div className="mt-1 max-w-[16rem] truncate text-xs text-muted" title={limitsText(k)}>{limitsText(k)}</div> : null}
                    </td>
                    <td className="hidden px-4 py-3 sm:table-cell">{formatDate(k.created_at)}</td>
                    <td className="hidden px-4 py-3 sm:table-cell">{k.last_used_at ? relativeTime(k.last_used_at) : "Never"}</td>
                    <td className="px-4 py-3 text-right">
                      {k.revoked_at ? (
                        <span className="badge">Revoked</span>
                      ) : (
                        <button type="button" className="btn btn-ghost btn-sm" onClick={() => setRevoking(k)}>
                          Revoke
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        <div className="flex flex-wrap items-center gap-3">
          <button
            type="button"
            className="btn btn-primary"
            disabled={!keys}
            onClick={() => {
              setError(null);
              setForm(EMPTY);
              setCreating(true);
            }}
          >
            <IconPlus size={16} />
            Create API key
          </button>
          {revoked.length ? (
            <button type="button" className="btn btn-ghost btn-sm" onClick={() => setShowRevoked((v) => !v)} aria-pressed={showRevoked}>
              {showRevoked ? "Hide" : "Show"} {revoked.length} revoked
            </button>
          ) : null}
        </div>
      </div>

      <Dialog open={creating} onClose={() => (busy ? undefined : setCreating(false))} title="Create API key" wide>
        <form onSubmit={create} className="flex flex-col gap-4 pb-5">
          {error ? <Alert kind="danger">{error}</Alert> : null}
          <Field label="Name" htmlFor="api-key-name" hint="What the key is for, e.g. “VS Code on my laptop”.">
            <input id="api-key-name" className="input" maxLength={200} required value={form.name} onChange={(e) => set("name", e.target.value)} autoFocus />
          </Field>
          <fieldset className="flex flex-col gap-2">
            <legend className="mb-1 text-sm font-medium">Access</legend>
            <label className="flex items-start gap-2 text-sm">
              <input type="radio" name="api-key-kind" className="mt-1" checked={form.kind === "inference"} onChange={() => set("kind", "inference")} />
              <span>
                <span className="font-medium">Models only</span>
                <span className="block text-muted">For IDEs and coding agents: the OpenAI- and Anthropic-compatible endpoints, nothing else. It cannot read your files, chats or settings.</span>
              </span>
            </label>
            <label className="flex items-start gap-2 text-sm">
              <input type="radio" name="api-key-kind" className="mt-1" checked={form.kind === "api"} onChange={() => set("kind", "api")} />
              <span>
                <span className="font-medium">Full API</span>
                <span className="block text-muted">Acts as you everywhere in the Virelo API (and the models). For your own scripts.</span>
              </span>
            </label>
          </fieldset>
          <Field label="Expires" htmlFor="api-key-expires">
            <select id="api-key-expires" className="input" value={form.expires} onChange={(e) => set("expires", e.target.value)}>
              {EXPIRY.map((o) => (
                <option key={o.value} value={o.value}>
                  {o.label}
                </option>
              ))}
            </select>
          </Field>
          <details className="rounded-lg border border-border px-3 py-2">
            <summary className="cursor-pointer text-sm font-medium">Limit what this key can use (optional)</summary>
            <div className="mt-3 flex flex-col gap-4">
              {options?.models.length ? (
                <fieldset>
                  <legend className="mb-1 text-sm font-medium">Models</legend>
                  <p className="mb-2 text-xs text-muted">None ticked: every model.</p>
                  <div className="grid gap-1 sm:grid-cols-2">
                    {options.models.map((m) => (
                      <label key={m.alias} className="flex items-start gap-2 text-sm" title={m.description}>
                        <input type="checkbox" className="mt-1" checked={form.models.includes(m.alias)} onChange={() => set("models", toggle(form.models, m.alias))} />
                        <span>
                          <span className="font-mono text-xs">{m.alias}</span>
                          {m.description ? <span className="block text-xs text-muted">{m.description}</span> : null}
                        </span>
                      </label>
                    ))}
                  </div>
                </fieldset>
              ) : null}
              <fieldset>
                <legend className="mb-1 text-sm font-medium">Endpoints</legend>
                <p className="mb-2 text-xs text-muted">None ticked: every endpoint.</p>
                <div className="grid gap-1 sm:grid-cols-2">
                  {(options?.protocols ?? Object.keys(PROTOCOL_LABELS)).map((p) => (
                    <label key={p} className="flex items-center gap-2 text-sm">
                      <input type="checkbox" checked={form.protocols.includes(p)} onChange={() => set("protocols", toggle(form.protocols, p))} />
                      {PROTOCOL_LABELS[p] ?? p}
                    </label>
                  ))}
                </div>
              </fieldset>
              <div className="grid gap-4 sm:grid-cols-2">
                <Field label="Requests per minute" htmlFor="api-key-rpm" hint="Empty: no per-key limit.">
                  <input id="api-key-rpm" className="input" type="number" min={1} max={100000} inputMode="numeric" value={form.rpm} onChange={(e) => set("rpm", e.target.value)} />
                </Field>
                <Field label="Tokens per day" htmlFor="api-key-tpd" hint="Empty: only your account's daily allowance.">
                  <input id="api-key-tpd" className="input" type="number" min={1} inputMode="numeric" value={form.tpd} onChange={(e) => set("tpd", e.target.value)} />
                </Field>
              </div>
            </div>
          </details>
          <div className="flex justify-end gap-2">
            <button type="button" className="btn btn-secondary" onClick={() => setCreating(false)} disabled={busy}>
              Cancel
            </button>
            <SubmitButton busy={busy} disabled={!form.name.trim()}>
              Create key
            </SubmitButton>
          </div>
        </form>
      </Dialog>

      <Dialog
        open={created !== null}
        onClose={() => setCreated(null)}
        title="Copy your new API key"
        description="This is the only time the key is shown. Store it somewhere safe, such as a password manager."
        footer={
          <button type="button" className="btn btn-primary" onClick={() => setCreated(null)}>
            Done
          </button>
        }
      >
        {created ? (
          <div className="flex flex-col gap-3">
            <div className="text-sm font-semibold">{created.name}</div>
            <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
              <code className="min-w-0 flex-1 break-all rounded-lg border border-border bg-surface-2 px-3 py-2 font-mono text-sm" aria-label="API key">
                {created.key}
              </code>
              <CopyButton text={created.key} label="Copy key" className="btn btn-secondary btn-sm" />
            </div>
            {options ? (
              <dl className="grid gap-1 text-sm sm:grid-cols-[max-content_1fr] sm:gap-x-3">
                <dt className="text-muted">OpenAI-compatible base URL</dt>
                <dd className="flex items-center gap-2 font-mono text-xs">
                  {options.openai_base_url}
                  <CopyButton text={options.openai_base_url} label="Copy" iconOnly />
                </dd>
                <dt className="text-muted">Anthropic-compatible base URL</dt>
                <dd className="flex items-center gap-2 font-mono text-xs">
                  {options.anthropic_base_url}
                  <CopyButton text={options.anthropic_base_url} label="Copy" iconOnly />
                </dd>
              </dl>
            ) : null}
            <Alert kind="warning">
              {created.kind === "inference"
                ? "Anyone with this key can use the models on your account’s allowance. If it leaks, revoke it here."
                : "Anyone with this key can act as you. If it leaks, revoke it here."}
            </Alert>
          </div>
        ) : null}
      </Dialog>

      <ConfirmDialog
        open={revoking !== null}
        onClose={() => setRevoking(null)}
        title={`Revoke “${revoking?.name ?? ""}”?`}
        confirmLabel="Revoke key"
        danger
        onConfirm={async () => {
          if (!revoking) return;
          await api(`/auth/api-keys/${revoking.id}`, { method: "DELETE" });
          await load();
        }}
      >
        Anything using this key stops working immediately. This can&apos;t be undone.
      </ConfirmDialog>
    </Section>
  );
}
