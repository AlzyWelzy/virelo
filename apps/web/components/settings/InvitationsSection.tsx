// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, errorMessage } from "@/lib/api";
import { formatDate, relativeTime } from "@/lib/format";
import { ROLE_DESCRIPTIONS, ROLE_LABELS, type Role, type Workspace } from "@/lib/types";
import type { Invitation } from "@/lib/workspaceui";
import { IconMail } from "../icons";
import { Alert, ConfirmDialog, ErrorState, Section, SubmitButton } from "../ui";

const STATUS_BADGE: Record<string, string> = {
  pending: "badge-info",
  accepted: "badge-success",
  declined: "",
  revoked: "",
  expired: "badge-warning",
};

/** Owners and admins invite people by email; the invitee accepts on their home page once they have an account. */
export function InvitationsSection({ ws, prefill, onPrefillUsed }: { ws: Workspace; prefill?: string | null; onPrefillUsed?: () => void }) {
  const [list, setList] = useState<Invitation[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<Role>("member");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [revoking, setRevoking] = useState<Invitation | null>(null);

  const load = useCallback(async () => {
    setLoadError(null);
    try {
      setList(await api<Invitation[]>(`/workspaces/${ws.id}/invitations`));
    } catch (e) {
      setLoadError(errorMessage(e));
    }
  }, [ws.id]);

  useEffect(() => {
    load();
  }, [load]);

  useEffect(() => {
    if (prefill) {
      setEmail(prefill);
      onPrefillUsed?.();
      document.getElementById("invite-email")?.focus();
    }
  }, [prefill, onPrefillUsed]);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    setDone(null);
    try {
      const inv = await api<Invitation>(`/workspaces/${ws.id}/invitations`, { body: { email: email.trim(), role } });
      setDone(`Invitation sent to ${inv.email}. It stays open for 14 days.`);
      setEmail("");
      setList((l) => [inv, ...(l ?? [])]);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const open = (list ?? []).filter((i) => i.status === "pending");
  const past = (list ?? []).filter((i) => i.status !== "pending").slice(0, 10);

  return (
    <Section
      id="invitations"
      title="Invitations"
      description="Invite someone by email, even before they have an account. They accept the invitation from their home page."
    >
      <form onSubmit={submit} className="flex flex-col gap-3">
        {error ? <Alert kind="danger">{error}</Alert> : null}
        {done ? <Alert kind="success">{done}</Alert> : null}
        <div className="flex flex-col gap-2 sm:flex-row">
          <label htmlFor="invite-email" className="sr-only">
            Email address to invite
          </label>
          <input
            id="invite-email"
            className="input flex-1"
            type="email"
            placeholder="name@example.com"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            required
            autoComplete="off"
          />
          <label htmlFor="invite-role" className="sr-only">
            Role
          </label>
          <select id="invite-role" className="select sm:w-40" value={role} onChange={(e) => setRole(e.target.value as Role)}>
            {(["owner", "admin", "member", "viewer"] as Role[])
              .filter((r) => r !== "owner" || ws.role === "owner")
              .map((r) => (
                <option key={r} value={r}>
                  {ROLE_LABELS[r]}
                </option>
              ))}
          </select>
          <SubmitButton busy={busy} disabled={!email.trim()}>
            <IconMail size={16} /> Invite
          </SubmitButton>
        </div>
        <p className="text-xs text-muted">
          {ROLE_LABELS[role]}: {ROLE_DESCRIPTIONS[role].toLowerCase()}. New accounts still need an administrator&apos;s approval. An email is sent
          only if this server has email configured.
        </p>
      </form>

      <div className="mt-5">
        {loadError ? (
          <ErrorState className="py-6" title="Couldn't load invitations" message={loadError} onRetry={load} />
        ) : !list ? (
          <div className="skeleton h-12" role="status" aria-label="Loading invitations" />
        ) : open.length === 0 && past.length === 0 ? (
          <p className="text-sm text-muted">No invitations yet.</p>
        ) : (
          <ul className="divide-y divide-border overflow-hidden rounded-xl border border-border" aria-label="Invitations">
            {[...open, ...past].map((i) => (
              <li key={i.id} className="flex flex-col gap-2 px-4 py-3 sm:flex-row sm:items-center">
                <div className="min-w-0 flex-1">
                  <div className="truncate text-sm font-semibold">{i.email}</div>
                  <div className="text-xs text-muted">
                    {ROLE_LABELS[i.role]} · invited {relativeTime(i.created_at)}
                    {i.invited_by ? ` by ${i.invited_by.name || i.invited_by.email}` : ""}
                    {i.status === "pending" ? ` · expires ${formatDate(i.expires_at)}` : ""}
                  </div>
                </div>
                <div className="flex items-center gap-2">
                  <span className={`badge ${STATUS_BADGE[i.status] ?? ""}`}>{i.status.charAt(0).toUpperCase() + i.status.slice(1)}</span>
                  {i.status === "pending" ? (
                    <button type="button" className="btn btn-danger-ghost btn-sm" onClick={() => setRevoking(i)}>
                      Revoke
                    </button>
                  ) : null}
                </div>
              </li>
            ))}
          </ul>
        )}
      </div>

      <ConfirmDialog
        open={revoking !== null}
        onClose={() => setRevoking(null)}
        danger
        title="Revoke this invitation?"
        confirmLabel="Revoke"
        onConfirm={async () => {
          if (!revoking) return;
          await api(`/invitations/${revoking.id}`, { method: "DELETE" });
          setList((l) => l?.map((x) => (x.id === revoking.id ? { ...x, status: "revoked" } : x)) ?? null);
        }}
      >
        <span className="font-semibold text-fg">{revoking?.email}</span> will no longer be able to join with this invitation.
      </ConfirmDialog>
    </Section>
  );
}
