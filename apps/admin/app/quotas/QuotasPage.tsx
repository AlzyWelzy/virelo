// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useEffect, useMemo, useState, type FormEvent } from "react";
import { UserStatusBadge } from "@/components/badges";
import { IconSearch, IconSliders } from "@/components/icons";
import { QUOTA_FIELDS, QuotaFields, UserQuotaDialog, formatQuota, parseQuotas, toStrings } from "@/components/QuotaEditor";
import { Alert, EmptyState, ErrorState, PageHeader, Section, SubmitButton } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { formatNumber } from "@/lib/format";
import { useApi, useDebounced } from "@/lib/hooks";
import type { QuotaDefaults, QuotaKey, QuotaUser, QuotaValues } from "@/lib/types";

/** What each effective limit is compared with in the users table. */
const USED: { key: QuotaKey; label: string; used: (u: QuotaUser["used"]) => number; fmt?: (v: number) => string }[] = [
  { key: "max_storage_gb", label: "Storage", used: (u) => u.storage_gb, fmt: (v) => `${v.toFixed(v < 10 ? 2 : 1)} GB` },
  { key: "max_concurrent_jobs", label: "Active jobs", used: (u) => u.active_jobs },
  { key: "max_concurrent_runs", label: "Active answers", used: (u) => u.active_runs },
  { key: "daily_tokens", label: "Tokens (24 h)", used: (u) => u.tokens_24h },
  { key: "max_workspaces", label: "Workspaces", used: (u) => u.owned_workspaces },
];

function DefaultsForm({ defaults, onSaved }: { defaults: QuotaDefaults; onSaved: (d: QuotaDefaults) => void }) {
  const [values, setValues] = useState<Record<string, string>>(() => toStrings(defaults.installation));
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setValues(toStrings(defaults.installation));
  }, [defaults.installation]);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setSaved(false);
    let body: QuotaValues;
    try {
      body = parseQuotas(values);
    } catch (err) {
      setError(errorMessage(err));
      return;
    }
    setBusy(true);
    try {
      const d = await api<QuotaDefaults>("/api/admin/quotas/defaults", { method: "PUT", body });
      onSaved(d);
      setSaved(true);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <form onSubmit={submit} className="card flex flex-col gap-4 p-5" noValidate>
      <QuotaFields
        idBase="qd"
        values={values}
        onChange={(k, v) => {
          setSaved(false);
          setValues((s) => ({ ...s, [k]: v }));
        }}
        fallback={defaults.builtin}
        fallbackLabel="Built-in"
      />
      {error ? <Alert kind="danger">{error}</Alert> : null}
      {saved ? <Alert kind="success">Installation defaults saved. They apply to new requests straight away.</Alert> : null}
      <div className="flex flex-wrap justify-end gap-2">
        <button
          type="button"
          className="btn btn-secondary"
          disabled={busy}
          onClick={() => {
            setValues(toStrings({}));
            setSaved(false);
          }}
        >
          Clear all (use built-in)
        </button>
        <SubmitButton busy={busy}>Save defaults</SubmitButton>
      </div>
    </form>
  );
}

export function QuotasPage() {
  const defaults = useApi<QuotaDefaults>("/api/admin/quotas/defaults");
  const [search, setSearch] = useState("");
  const q = useDebounced(search.trim(), 300);
  const users = useApi<QuotaUser[]>(`/api/admin/quotas/users${q ? `?q=${encodeURIComponent(q)}` : ""}`);
  const [editing, setEditing] = useState<QuotaUser | null>(null);
  const [current, setCurrent] = useState<QuotaDefaults | null>(null);
  const d = current ?? defaults.data;
  const overrides = useMemo(
    () => (users.data ?? []).filter((u) => Object.values(u.quotas ?? {}).some((v) => v !== null && v !== undefined)).length,
    [users.data],
  );

  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        title="Quotas"
        description="Limits that keep one person from using the whole server. Installation defaults apply to everyone; a user's own values override them."
      />
      <Alert kind="info">Quotas exist to share this server fairly. They are not billing, and nothing is charged or reported elsewhere.</Alert>

      <Section
        title="Installation defaults"
        description="Leave a field blank to use the built-in value shown as its placeholder. Changes are written to the audit log."
      >
        {defaults.error && !d ? (
          <div className="card">
            <ErrorState title="Couldn't load the defaults" message={defaults.error} onRetry={() => void defaults.reload()} />
          </div>
        ) : !d ? (
          <div className="skeleton h-72 w-full" aria-hidden="true" />
        ) : (
          <DefaultsForm
            defaults={d}
            onSaved={(next) => {
              setCurrent(next);
              void users.reload(true);
            }}
          />
        )}
      </Section>

      <Section title="Per-user limits" description={`Effective limit and current use. ${formatNumber(overrides)} listed users have their own values.`}>
        <div className="flex flex-col gap-3">
          <div className="relative max-w-md">
            <label htmlFor="quota-q" className="sr-only">
              Search users
            </label>
            <IconSearch size={16} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-subtle" />
            <input id="quota-q" className="input pl-9" placeholder="Email or name" value={search} onChange={(e) => setSearch(e.target.value)} />
          </div>
          <div className="card overflow-hidden">
            {users.error && !users.data ? (
              <ErrorState title="Couldn't load users" message={users.error} onRetry={() => void users.reload()} />
            ) : !users.data ? (
              <div className="flex flex-col gap-3 p-4" aria-hidden="true">
                {Array.from({ length: 6 }, (_, i) => (
                  <div key={i} className="skeleton h-9 w-full" />
                ))}
              </div>
            ) : users.data.length === 0 ? (
              <EmptyState icon={<IconSliders size={22} />} title="No users match">
                {q ? "Try another search." : "Users appear here once they sign up."}
              </EmptyState>
            ) : (
              <div className="scroll-thin overflow-x-auto">
                <table className="table min-w-[60rem]">
                  <thead>
                    <tr>
                      <th scope="col">User</th>
                      {USED.map((c) => (
                        <th key={c.key} scope="col" className="text-right">
                          {c.label}
                        </th>
                      ))}
                      <th scope="col">
                        <span className="sr-only">Actions</span>
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {users.data.map((u) => {
                      const own = QUOTA_FIELDS.filter((f) => u.quotas?.[f.key] !== null && u.quotas?.[f.key] !== undefined);
                      return (
                        <tr key={u.id}>
                          <td className="max-w-[18rem]">
                            <div className="flex items-center gap-2">
                              <span className="truncate" title={u.email}>
                                {u.email}
                              </span>
                              <UserStatusBadge status={u.status} />
                            </div>
                            {own.length > 0 ? (
                              <div className="truncate text-xs text-muted" title={own.map((f) => f.label).join(", ")}>
                                Own values: {own.map((f) => f.label).join(", ")}
                              </div>
                            ) : (
                              <div className="text-xs text-subtle">Installation defaults</div>
                            )}
                          </td>
                          {USED.map((c) => {
                            const limit = u.effective?.[c.key];
                            const used = c.used(u.used);
                            const over = limit !== null && limit !== undefined && used >= limit;
                            return (
                              <td key={c.key} className="whitespace-nowrap text-right tabular-nums">
                                <span className={over ? "font-semibold text-danger" : ""}>{c.fmt ? c.fmt(used) : formatNumber(used)}</span>
                                <span className="text-muted"> / {formatQuota(c.key, limit)}</span>
                                {over ? <span className="sr-only"> (at limit)</span> : null}
                              </td>
                            );
                          })}
                          <td className="text-right">
                            <button type="button" className="btn btn-ghost btn-sm" onClick={() => setEditing(u)}>
                              Edit
                            </button>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </div>
      </Section>

      <UserQuotaDialog user={editing} defaults={d?.effective ?? {}} onClose={() => setEditing(null)} onSaved={() => void users.reload(true)} />
    </div>
  );
}
