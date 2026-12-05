// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useEffect, useState, type FormEvent } from "react";
import { Alert, ErrorState, Field, LoadingState, PageHeader, Section, Stat, SubmitButton } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { useApi } from "@/lib/hooks";

/** GET/PUT /api/admin/external-ai (routers/admin_external_ai.py). Keys are per workspace and never shown here. */
type Kind = { kind: string; label: string; about: string; endpoint: string | null; allowed: boolean };

type Settings = {
  enabled: boolean;
  allowed_kinds: string[];
  private_hosts: string[];
  kinds: Kind[];
  stats: {
    providers_by_kind: Record<string, number>;
    workspaces_with_providers: number;
    models: number;
    tokens_30d: { model: string; tokens: number }[];
  };
};

const fmt = new Intl.NumberFormat();

function PolicyForm({ data, onSaved }: { data: Settings; onSaved: () => void }) {
  const [enabled, setEnabled] = useState(data.enabled);
  const [kinds, setKinds] = useState<string[]>(data.allowed_kinds);
  const [hosts, setHosts] = useState(data.private_hosts.join("\n"));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);

  useEffect(() => {
    setEnabled(data.enabled);
    setKinds(data.allowed_kinds);
    setHosts(data.private_hosts.join("\n"));
  }, [data]);

  const toggleKind = (k: string, on: boolean) => {
    setSaved(false);
    setKinds((ks) => (on ? [...ks.filter((x) => x !== k), k] : ks.filter((x) => x !== k)));
  };

  const save = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    setSaved(false);
    try {
      await api("/api/admin/external-ai", {
        method: "PUT",
        body: { enabled, allowed_kinds: kinds, private_hosts: hosts.split(/[\s,]+/).map((h) => h.trim()).filter(Boolean) },
      });
      setSaved(true);
      onSaved();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <form onSubmit={save} className="flex flex-col gap-6" aria-label="External AI settings">
      <Section title="Installation switch" description="Off by default. While off, nothing is sent to any external provider; keys that workspaces stored are kept, encrypted, but not used.">
        <label htmlFor="ea-enabled" className="flex cursor-pointer items-start gap-3 rounded-lg border border-border p-3 hover:bg-surface-2">
          <input
            id="ea-enabled"
            type="checkbox"
            role="switch"
            className="mt-1 h-4 w-4"
            style={{ accentColor: "var(--accent)" }}
            checked={enabled}
            onChange={(e) => {
              setEnabled(e.target.checked);
              setSaved(false);
            }}
          />
          <span>
            <span className="block text-sm font-semibold">Allow external AI providers</span>
            <span className="block text-sm text-muted">Workspace owners and admins can then add their own API keys and choose external models.</span>
          </span>
        </label>
        {enabled ? (
          <Alert kind="warning" title="Data leaves this server" className="mt-4">
            When someone uses an external model, their messages, the conversation history, agent instructions and tool results (including excerpts from
            files and knowledge) are sent to that provider under the workspace&apos;s own account and the provider&apos;s terms. The local model stays
            the default; every user confirms this once before their first external request, and external models are marked “External” everywhere.
          </Alert>
        ) : null}
      </Section>

      <Section title="Allowed providers" description="Only these provider types can be added or used. Removing one stops its use at once.">
        <ul className="flex flex-col gap-2">
          {data.kinds.map((k) => (
            <li key={k.kind}>
              <label htmlFor={`ea-kind-${k.kind}`} className="flex cursor-pointer items-start gap-3 rounded-lg border border-border p-3 hover:bg-surface-2">
                <input
                  id={`ea-kind-${k.kind}`}
                  type="checkbox"
                  className="mt-1 h-4 w-4"
                  style={{ accentColor: "var(--accent)" }}
                  checked={kinds.includes(k.kind)}
                  onChange={(e) => toggleKind(k.kind, e.target.checked)}
                />
                <span className="min-w-0">
                  <span className="block text-sm font-semibold">
                    {k.label}
                    {data.stats.providers_by_kind[k.kind] ? (
                      <span className="badge ml-2">
                        {data.stats.providers_by_kind[k.kind]} configured
                      </span>
                    ) : null}
                  </span>
                  <span className="block text-sm text-muted">{k.about}</span>
                  <span className="block text-xs text-muted">{k.endpoint ? `Endpoint: ${k.endpoint}` : "Endpoint: the base URL a workspace enters"}</span>
                </span>
              </label>
            </li>
          ))}
        </ul>
      </Section>

      <Section
        title="Local servers"
        description="OpenAI-compatible base URLs must be public addresses. To let workspaces use a model server on your own network, list its exact host (optionally with :port). Nothing is allowed by default; plain http is accepted only for these hosts."
      >
        <Field label="Allowed local model servers" htmlFor="ea-hosts" hint="One per line, for example llm.lan or 10.0.0.12:8000.">
          <textarea
            id="ea-hosts"
            className="textarea min-h-24 font-mono text-sm"
            value={hosts}
            onChange={(e) => {
              setHosts(e.target.value);
              setSaved(false);
            }}
          />
        </Field>
      </Section>

      {error ? <Alert kind="danger">{error}</Alert> : null}
      <div className="flex items-center justify-end gap-3">
        {saved ? (
          <span className="text-sm text-muted" role="status">
            Saved
          </span>
        ) : null}
        <SubmitButton busy={busy}>Save</SubmitButton>
      </div>
    </form>
  );
}

export function ExternalAIPage() {
  const { data, error, loading, reload } = useApi<Settings>("/api/admin/external-ai");
  const total = data ? Object.values(data.stats.providers_by_kind).reduce((a, b) => a + b, 0) : 0;
  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        title="External AI"
        description="Bring-your-own-key access to external model providers. Workspaces add their own keys; this installation adds no default provider, proxy or telemetry."
      />
      {error ? (
        <ErrorState title="Couldn't load the External AI settings" message={error} onRetry={() => reload()} />
      ) : loading && !data ? (
        <LoadingState label="Loading External AI settings…" />
      ) : data ? (
        <>
          <div className="grid gap-3 sm:grid-cols-3">
            <Stat label="Status" value={data.enabled ? "On" : "Off"} tone={data.enabled ? "warning" : undefined} />
            <Stat label="Providers" value={fmt.format(total)}>
              in {fmt.format(data.stats.workspaces_with_providers)} workspace{data.stats.workspaces_with_providers === 1 ? "" : "s"}
            </Stat>
            <Stat label="Models" value={fmt.format(data.stats.models)} />
          </div>
          <PolicyForm data={data} onSaved={() => reload(true)} />
          <Section title="External tokens, last 30 days" description="Recorded per provider type and model, like local usage. Quotas apply to both.">
            {data.stats.tokens_30d.length === 0 ? (
              <p className="text-sm text-muted">No external usage.</p>
            ) : (
              <table className="w-full text-sm">
                <thead>
                  <tr className="text-left text-xs text-muted">
                    <th scope="col" className="py-1.5 font-medium">
                      Model
                    </th>
                    <th scope="col" className="py-1.5 text-right font-medium">
                      Tokens
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {data.stats.tokens_30d.map((t) => (
                    <tr key={t.model} className="border-t border-border">
                      <td className="py-1.5 font-mono text-xs">{t.model}</td>
                      <td className="py-1.5 text-right tabular-nums">{fmt.format(t.tokens)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </Section>
        </>
      ) : null}
    </div>
  );
}
