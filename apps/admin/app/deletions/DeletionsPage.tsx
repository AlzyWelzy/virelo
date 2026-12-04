// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useEffect, useState, type FormEvent } from "react";
import { IconRefresh, IconTrash } from "@/components/icons";
import { Alert, Dialog, EmptyState, ErrorState, Field, LoadingState, PageHeader, SubmitButton } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { formatDateTime, relativeTime } from "@/lib/format";
import { useApi, useInterval } from "@/lib/hooks";

type Deletion = {
  user_id: string;
  email: string | null;
  name: string | null;
  status: "pending" | "cancelled" | "purged";
  requested_at: string | null;
  purge_after: string | null;
  finished_at: string | null;
  stats: Record<string, unknown> | null;
};

type Filter = "" | "pending" | "cancelled" | "purged";

const FILTERS: { value: Filter; label: string }[] = [
  { value: "pending", label: "Scheduled" },
  { value: "", label: "All" },
  { value: "cancelled", label: "Cancelled" },
  { value: "purged", label: "Deleted" },
];

const BADGES: Record<Deletion["status"], { label: string; cls: string }> = {
  pending: { label: "Scheduled", cls: "badge badge-warning" },
  cancelled: { label: "Cancelled", cls: "badge" },
  purged: { label: "Deleted", cls: "badge badge-danger" },
};

function PurgeDialog({ target, onClose, onDone }: { target: Deletion | null; onClose: () => void; onDone: () => void }) {
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setTyped("");
    setError(null);
    setBusy(false);
  }, [target]);

  const email = target?.email ?? "";
  const ok = typed.trim().toLowerCase() === email.toLowerCase() && email !== "";

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!target || !ok) return;
    setBusy(true);
    setError(null);
    try {
      await api(`/api/admin/account-deletions/${target.user_id}/purge`, { method: "POST", body: { confirm_email: typed.trim() } });
      onDone();
      onClose();
    } catch (err) {
      setError(errorMessage(err));
      setBusy(false);
    }
  };

  return (
    <Dialog
      open={target !== null}
      onClose={() => !busy && onClose()}
      title="Delete this account now?"
      description="Skips the rest of the grace period. This can't be undone and is recorded in the audit log."
    >
      <form onSubmit={submit} className="flex flex-col gap-4 pb-5">
        <p className="text-sm text-muted">
          The account <span className="font-semibold text-fg">{email}</span>, its personal workspaces and their files are deleted.
          Shared workspaces pass to another admin or member.
        </p>
        <Field label="Type the email address to confirm" htmlFor="purge-confirm">
          <input id="purge-confirm" className="input" autoComplete="off" spellCheck={false} value={typed} onChange={(e) => setTyped(e.target.value)} />
        </Field>
        {error ? <Alert kind="danger">{error}</Alert> : null}
        <div className="flex flex-wrap justify-end gap-2">
          <button type="button" className="btn btn-secondary" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <SubmitButton busy={busy} disabled={!ok} className="btn btn-danger" busyLabel="Deleting…">
            Delete now
          </SubmitButton>
        </div>
      </form>
    </Dialog>
  );
}

export function DeletionsPage() {
  const [filter, setFilter] = useState<Filter>("pending");
  const [target, setTarget] = useState<Deletion | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const { data, error, loading, reload } = useApi<Deletion[]>(`/api/admin/account-deletions${filter ? `?status=${filter}` : ""}`);
  useInterval(() => void reload(true), notice ? 5000 : null);

  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        title="Account deletions"
        description="People who asked to delete their account. Each is deleted automatically when its 7-day grace period ends, unless they sign in again first."
        actions={
          <button type="button" className="btn btn-secondary" onClick={() => void reload(true)} disabled={loading}>
            {loading ? <span className="spinner" aria-hidden="true" /> : <IconRefresh size={14} />}
            Refresh
          </button>
        }
      />
      {notice ? (
        <Alert
          kind="success"
          action={
            <button type="button" className="btn btn-ghost btn-sm" onClick={() => setNotice(null)}>
              Dismiss
            </button>
          }
        >
          {notice}
        </Alert>
      ) : null}
      <div className="card overflow-hidden">
        <div className="flex flex-wrap gap-1.5 border-b border-border p-4" role="group" aria-label="Filter by status">
          {FILTERS.map((f) => (
            <button
              key={f.value || "all"}
              type="button"
              className={`btn btn-sm ${filter === f.value ? "btn-primary" : "btn-secondary"}`}
              aria-pressed={filter === f.value}
              onClick={() => setFilter(f.value)}
            >
              {f.label}
            </button>
          ))}
        </div>
        {error && !data ? (
          <ErrorState title="Couldn't load account deletions" message={error} onRetry={() => void reload()} />
        ) : !data ? (
          <LoadingState />
        ) : data.length === 0 ? (
          <EmptyState icon={<IconTrash size={22} />} title={filter === "pending" ? "No deletions scheduled" : "Nothing here"}>
            Accounts appear here when their owner asks to delete them from Settings.
          </EmptyState>
        ) : (
          <ul className="divide-y divide-border">
            {data.map((d) => {
              const b = BADGES[d.status];
              return (
                <li key={d.user_id} className="flex flex-col gap-2 px-4 py-3 sm:flex-row sm:items-center">
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="truncate font-medium">{d.email ?? "Deleted user"}</span>
                      {d.name ? <span className="truncate text-sm text-muted">{d.name}</span> : null}
                      <span className={b.cls}>{b.label}</span>
                    </div>
                    <p className="mt-0.5 text-xs text-muted">
                      Requested <span title={formatDateTime(d.requested_at)}>{relativeTime(d.requested_at)}</span>
                      {d.status === "pending" && d.purge_after ? ` · deleted on ${formatDateTime(d.purge_after)}` : ""}
                      {d.status !== "pending" && d.finished_at ? ` · ${d.status === "purged" ? "deleted" : "cancelled"} ${formatDateTime(d.finished_at)}` : ""}
                    </p>
                  </div>
                  {d.status === "pending" && d.email ? (
                    <button type="button" className="btn btn-danger btn-sm shrink-0" onClick={() => setTarget(d)}>
                      <IconTrash size={14} /> Delete now
                    </button>
                  ) : null}
                </li>
              );
            })}
          </ul>
        )}
      </div>
      <PurgeDialog
        target={target}
        onClose={() => setTarget(null)}
        onDone={() => {
          setNotice(`Deleting ${target?.email ?? "the account"}. It disappears from Scheduled when finished.`);
          void reload(true);
        }}
      />
    </div>
  );
}
