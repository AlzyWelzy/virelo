// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, errorMessage } from "@/lib/api";
import { formatDate, relativeTime } from "@/lib/format";
import type { ApiKey, NewApiKey } from "@/lib/types";
import { IconKey, IconPlus } from "../icons";
import { Alert, ConfirmDialog, CopyButton, Dialog, EmptyState, ErrorState, Field, Section, SubmitButton } from "../ui";

export function ApiKeys() {
  const [keys, setKeys] = useState<ApiKey[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [name, setName] = useState("");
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
  }, [load]);

  const create = async (e: FormEvent) => {
    e.preventDefault();
    if (!name.trim()) return;
    setBusy(true);
    setError(null);
    try {
      const k = await api<NewApiKey>("/auth/api-keys", { body: { name: name.trim() } });
      setCreating(false);
      setName("");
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
      description="Use the Virelo API from scripts and other tools. A key acts as you: it sees the same workspaces and can do what you can."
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
              setName("");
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

      <Dialog open={creating} onClose={() => (busy ? undefined : setCreating(false))} title="Create API key">
        <form onSubmit={create} className="flex flex-col gap-4 pb-5">
          {error ? <Alert kind="danger">{error}</Alert> : null}
          <Field label="Name" htmlFor="api-key-name" hint="What the key is for, e.g. “Backup script”.">
            <input id="api-key-name" className="input" maxLength={200} required value={name} onChange={(e) => setName(e.target.value)} autoFocus />
          </Field>
          <div className="flex justify-end gap-2">
            <button type="button" className="btn btn-secondary" onClick={() => setCreating(false)} disabled={busy}>
              Cancel
            </button>
            <SubmitButton busy={busy} disabled={!name.trim()}>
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
            <Alert kind="warning">Anyone with this key can act as you. If it leaks, revoke it here.</Alert>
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
