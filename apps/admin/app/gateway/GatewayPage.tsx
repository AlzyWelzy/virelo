// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useState, type FormEvent } from "react";
import { IconPencil, IconPlus, IconTrash } from "@/components/icons";
import { Alert, ConfirmDialog, Dialog, ErrorState, Field, LoadingState, PageHeader, Section, SubmitButton } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { compactNumber, formatNumber } from "@/lib/format";
import { useApi } from "@/lib/hooks";

type Upstream = "llm" | "coder" | "embed" | "rerank";

type Alias = {
  alias: string;
  upstream: Upstream;
  served_model: string;
  model_id: string | null;
  description: string;
  defaults: Record<string, unknown>;
  enabled: boolean;
  sort: number;
  available: boolean;
  context_length: number | null;
};

type Usage = {
  alias: string;
  protocol: string;
  requests: number;
  errors: number;
  prompt_tokens: number;
  completion_tokens: number;
  ttft_p50_ms: number | null;
  ttft_p95_ms: number | null;
  users: number;
  rate_limited: number;
  busy: number;
};

type Overview = {
  aliases: Alias[];
  models: { id: string; task: string; repo: string; license: string; status: string }[];
  fim_formats: string[];
  usage_24h: Usage[];
};

const UPSTREAMS: { value: Upstream; label: string }[] = [
  { value: "llm", label: "Chat model server (llm)" },
  { value: "coder", label: "Autocomplete model server (coder)" },
  { value: "embed", label: "Embeddings (embed)" },
  { value: "rerank", label: "Reranker (rerank)" },
];

type Form = {
  alias: string;
  upstream: Upstream;
  served_model: string;
  model_id: string;
  description: string;
  reasoning_effort: string;
  fim: string;
  enabled: boolean;
  sort: string;
};

function toForm(a: Alias | null): Form {
  return {
    alias: a?.alias ?? "",
    upstream: a?.upstream ?? "llm",
    served_model: a?.served_model ?? "virelo-chat",
    model_id: a?.model_id ?? "",
    description: a?.description ?? "",
    reasoning_effort: typeof a?.defaults.reasoning_effort === "string" ? (a.defaults.reasoning_effort as string) : "",
    fim: typeof a?.defaults.fim === "string" ? (a.defaults.fim as string) : "",
    enabled: a?.enabled ?? true,
    sort: String(a?.sort ?? 100),
  };
}

const ALIAS_RE = /^[a-z0-9][a-z0-9._-]{1,63}$/;

export function GatewayPage() {
  const { data, error, reload } = useApi<Overview>("/api/admin/gateway");
  const [editing, setEditing] = useState<{ form: Form; isNew: boolean } | null>(null);
  const [deleting, setDeleting] = useState<Alias | null>(null);
  const [busy, setBusy] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);

  const set = <K extends keyof Form>(k: K, v: Form[K]) => setEditing((e) => (e ? { ...e, form: { ...e.form, [k]: v } } : e));

  const save = async (e: FormEvent) => {
    e.preventDefault();
    if (!editing) return;
    const f = editing.form;
    setBusy(true);
    setFormError(null);
    const defaults: Record<string, unknown> = {};
    if (f.reasoning_effort) defaults.reasoning_effort = f.reasoning_effort;
    if (f.fim) defaults.fim = f.fim;
    try {
      await api(`/api/admin/gateway/aliases/${encodeURIComponent(f.alias)}`, {
        method: "PUT",
        body: {
          upstream: f.upstream,
          served_model: f.served_model.trim(),
          model_id: f.model_id || null,
          description: f.description.trim(),
          defaults,
          enabled: f.enabled,
          sort: Number(f.sort) || 0,
        },
      });
      setEditing(null);
      await reload(true);
    } catch (err) {
      setFormError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const f = editing?.form;
  const aliasValid = !!f && ALIAS_RE.test(f.alias);

  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        title="Model gateway"
        description="The OpenAI- and Anthropic-compatible endpoints (/v1, /anthropic) that IDEs, coding agents and API clients use, with an API key."
        actions={
          <button
            type="button"
            className="btn btn-primary"
            disabled={!data}
            onClick={() => {
              setFormError(null);
              setEditing({ form: toForm(null), isNew: true });
            }}
          >
            <IconPlus size={16} />
            Add alias
          </button>
        }
      />
      {error && !data ? (
        <ErrorState title="Couldn't load the gateway" message={error} onRetry={() => void reload()} className="py-6" />
      ) : !data ? (
        <LoadingState />
      ) : (
        <>
          <Section
            title="Model aliases"
            description="Clients ask for an alias; the gateway sends the request to the model behind it. Repointing an alias changes it for every client within ten seconds, without touching their configuration."
          >
            <div className="overflow-x-auto rounded-xl border border-border">
              <table className="w-full text-left text-sm">
                <thead className="bg-surface-2 text-xs uppercase tracking-wide text-subtle">
                  <tr>
                    <th scope="col" className="px-4 py-2.5 font-semibold">Alias</th>
                    <th scope="col" className="px-4 py-2.5 font-semibold">Served by</th>
                    <th scope="col" className="hidden px-4 py-2.5 font-semibold md:table-cell">Defaults</th>
                    <th scope="col" className="px-4 py-2.5 font-semibold">Status</th>
                    <th scope="col" className="px-4 py-2.5"><span className="sr-only">Actions</span></th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border">
                  {data.aliases.map((a) => (
                    <tr key={a.alias} className={a.enabled ? undefined : "text-muted"}>
                      <td className="px-4 py-3">
                        <div className="font-mono text-xs font-semibold">{a.alias}</div>
                        {a.description ? <div className="text-xs text-muted">{a.description}</div> : null}
                      </td>
                      <td className="px-4 py-3">
                        <div className="font-mono text-xs">{a.served_model}</div>
                        <div className="text-xs text-muted">
                          {a.upstream}
                          {a.context_length ? ` · ${compactNumber(a.context_length)} context` : ""}
                        </div>
                      </td>
                      <td className="hidden px-4 py-3 font-mono text-xs md:table-cell">
                        {Object.keys(a.defaults).length ? Object.entries(a.defaults).map(([k, v]) => `${k}=${String(v)}`).join(" ") : "—"}
                      </td>
                      <td className="px-4 py-3">
                        {!a.enabled ? (
                          <span className="badge">Disabled</span>
                        ) : a.available ? (
                          <span className="badge badge-success">Available</span>
                        ) : (
                          <span className="badge badge-warning" title="Its model server is not answering or does not serve this model.">
                            Unavailable
                          </span>
                        )}
                      </td>
                      <td className="whitespace-nowrap px-4 py-3 text-right">
                        <button
                          type="button"
                          className="icon-btn"
                          aria-label={`Edit ${a.alias}`}
                          onClick={() => {
                            setFormError(null);
                            setEditing({ form: toForm(a), isNew: false });
                          }}
                        >
                          <IconPencil size={16} />
                        </button>
                        <button type="button" className="icon-btn" aria-label={`Delete ${a.alias}`} onClick={() => setDeleting(a)}>
                          <IconTrash size={16} />
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Section>

          <Section title="Last 24 hours" description="Requests through the gateway by alias and protocol. Prompts and outputs are never stored.">
            {data.usage_24h.length === 0 ? (
              <p className="text-sm text-muted">No requests yet.</p>
            ) : (
              <div className="overflow-x-auto rounded-xl border border-border">
                <table className="w-full text-left text-sm">
                  <thead className="bg-surface-2 text-xs uppercase tracking-wide text-subtle">
                    <tr>
                      <th scope="col" className="px-4 py-2.5 font-semibold">Alias</th>
                      <th scope="col" className="px-4 py-2.5 font-semibold">Protocol</th>
                      <th scope="col" className="px-4 py-2.5 text-right font-semibold">Requests</th>
                      <th scope="col" className="px-4 py-2.5 text-right font-semibold">Users</th>
                      <th scope="col" className="px-4 py-2.5 text-right font-semibold">Tokens in / out</th>
                      <th scope="col" className="px-4 py-2.5 text-right font-semibold">First token p50 / p95</th>
                      <th scope="col" className="px-4 py-2.5 text-right font-semibold">Errors</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border">
                    {data.usage_24h.map((u) => (
                      <tr key={`${u.alias}/${u.protocol}`}>
                        <td className="px-4 py-2.5 font-mono text-xs">{u.alias || "—"}</td>
                        <td className="px-4 py-2.5">{u.protocol}</td>
                        <td className="px-4 py-2.5 text-right tabular-nums">{formatNumber(u.requests)}</td>
                        <td className="px-4 py-2.5 text-right tabular-nums">{formatNumber(u.users)}</td>
                        <td className="px-4 py-2.5 text-right tabular-nums">
                          {compactNumber(u.prompt_tokens)} / {compactNumber(u.completion_tokens)}
                        </td>
                        <td className="px-4 py-2.5 text-right tabular-nums">
                          {u.ttft_p50_ms == null ? "—" : `${formatNumber(u.ttft_p50_ms)} / ${formatNumber(u.ttft_p95_ms)} ms`}
                        </td>
                        <td className="px-4 py-2.5 text-right tabular-nums" title={`${u.rate_limited} rate-limited, ${u.busy} busy`}>
                          {formatNumber(u.errors)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Section>
        </>
      )}

      <Dialog open={editing !== null} onClose={() => (busy ? undefined : setEditing(null))} title={editing?.isNew ? "Add model alias" : `Edit ${f?.alias ?? ""}`} wide>
        {f && data ? (
          <form onSubmit={save} className="flex flex-col gap-4 pb-5">
            {formError ? <Alert kind="danger">{formError}</Alert> : null}
            {editing?.isNew ? (
              <Field
                label="Alias"
                htmlFor="gw-alias"
                hint="Lower-case letters, digits, dots, dashes and underscores, e.g. virelo-coder-large."
                error={f.alias && !aliasValid ? "Not a valid alias name." : null}
              >
                <input id="gw-alias" className="input font-mono" value={f.alias} onChange={(e) => set("alias", e.target.value.trim())} autoFocus required />
              </Field>
            ) : null}
            <div className="grid gap-4 sm:grid-cols-2">
              <Field label="Model server" htmlFor="gw-upstream">
                <select id="gw-upstream" className="input" value={f.upstream} onChange={(e) => set("upstream", e.target.value as Upstream)}>
                  {UPSTREAMS.map((u) => (
                    <option key={u.value} value={u.value}>
                      {u.label}
                    </option>
                  ))}
                </select>
              </Field>
              <Field label="Served model name" htmlFor="gw-served" hint="The name the model server answers to (its /v1/models list).">
                <input id="gw-served" className="input font-mono" value={f.served_model} onChange={(e) => set("served_model", e.target.value)} required />
              </Field>
            </div>
            <Field label="Description" htmlFor="gw-desc">
              <input id="gw-desc" className="input" maxLength={300} value={f.description} onChange={(e) => set("description", e.target.value)} />
            </Field>
            <Field label="Registry model (licence and size shown to clients)" htmlFor="gw-model" hint="Empty: the installation's default model for this kind of server.">
              <select id="gw-model" className="input" value={f.model_id} onChange={(e) => set("model_id", e.target.value)}>
                <option value="">Default</option>
                {data.models.map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.id} ({m.task}, {m.license})
                  </option>
                ))}
              </select>
            </Field>
            <div className="grid gap-4 sm:grid-cols-3">
              {f.upstream === "llm" ? (
                <Field label="Reasoning effort" htmlFor="gw-effort" hint="Used when the client sets none.">
                  <select id="gw-effort" className="input" value={f.reasoning_effort} onChange={(e) => set("reasoning_effort", e.target.value)}>
                    <option value="">Model default</option>
                    <option value="low">Low</option>
                    <option value="medium">Medium</option>
                    <option value="high">High</option>
                  </select>
                </Field>
              ) : null}
              {f.upstream === "coder" ? (
                <Field label="Fill-in-the-middle format" htmlFor="gw-fim" hint="The model family's prompt format.">
                  <select id="gw-fim" className="input" value={f.fim} onChange={(e) => set("fim", e.target.value)}>
                    <option value="">qwen2.5-coder (default)</option>
                    {data.fim_formats.map((x) => (
                      <option key={x} value={x}>
                        {x}
                      </option>
                    ))}
                  </select>
                </Field>
              ) : null}
              <Field label="Order" htmlFor="gw-sort" hint="Lower comes first in model lists.">
                <input id="gw-sort" className="input" inputMode="numeric" value={f.sort} onChange={(e) => set("sort", e.target.value.replace(/\D/g, ""))} />
              </Field>
            </div>
            <label className="flex items-center gap-2 text-sm">
              <input type="checkbox" checked={f.enabled} onChange={(e) => set("enabled", e.target.checked)} />
              Enabled (disabled aliases are refused and not listed)
            </label>
            <div className="flex justify-end gap-2">
              <button type="button" className="btn btn-secondary" onClick={() => setEditing(null)} disabled={busy}>
                Cancel
              </button>
              <SubmitButton busy={busy} disabled={!aliasValid || !f.served_model.trim()}>
                Save
              </SubmitButton>
            </div>
          </form>
        ) : null}
      </Dialog>

      <ConfirmDialog
        open={deleting !== null}
        onClose={() => setDeleting(null)}
        title={`Delete ${deleting?.alias ?? ""}?`}
        confirmLabel="Delete alias"
        danger
        onConfirm={async () => {
          if (!deleting) return;
          await api(`/api/admin/gateway/aliases/${encodeURIComponent(deleting.alias)}`, { method: "DELETE" });
          await reload(true);
        }}
      >
        Clients that ask for this alias get &ldquo;model not found&rdquo; until it is added again. Keys limited to it lose access to it.
      </ConfirmDialog>
    </div>
  );
}
