// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useEffect, useMemo, useState, type FormEvent, type ReactNode } from "react";
import { useMe } from "@/components/AdminShell";
import { UserStatusBadge } from "@/components/badges";
import { IconCheck, IconDots, IconSearch, IconShield, IconUserPlus, IconUsers } from "@/components/icons";
import {
  Alert,
  Avatar,
  ConfirmDialog,
  CopyButton,
  Dialog,
  DropdownMenu,
  EmptyState,
  ErrorState,
  Field,
  PageHeader,
  SubmitButton,
} from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { formatDate, formatNumber, relativeTime } from "@/lib/format";
import { useApi, useDebounced } from "@/lib/hooks";
import type { AdminUser, Quotas, UserAction, UserStatus } from "@/lib/types";

type Tab = "pending_approval" | "active" | "suspended" | "rejected" | "all";

const TABS: { id: Tab; label: string }[] = [
  { id: "pending_approval", label: "Pending approval" },
  { id: "active", label: "Active" },
  { id: "suspended", label: "Suspended" },
  { id: "rejected", label: "Rejected" },
  { id: "all", label: "All" },
];

const ACTION_LABEL: Record<UserAction, string> = {
  approve: "Approve",
  reject: "Reject",
  suspend: "Suspend",
  reactivate: "Reactivate",
  "make-admin": "Make administrator",
  "revoke-admin": "Revoke administrator",
  "reset-mfa": "Reset two-factor authentication",
};

const SELF_FORBIDDEN: UserAction[] = ["suspend", "revoke-admin", "reject", "reset-mfa"];
const DANGEROUS: UserAction[] = ["reject", "suspend", "revoke-admin", "reset-mfa"];
const NEEDS_CONFIRM: UserAction[] = ["reject", "suspend", "make-admin", "revoke-admin", "reset-mfa"];

function actionsFor(u: AdminUser, selfId: string | undefined): UserAction[] {
  let list: UserAction[] = [];
  switch (u.status) {
    case "pending_approval":
    case "pending_verification":
      list = ["approve", "reject"];
      break;
    case "rejected":
      list = ["approve"];
      break;
    case "suspended":
      list = ["reactivate"];
      break;
    case "active":
      list = [u.is_superadmin ? "revoke-admin" : "make-admin"];
      if (u.totp_enabled) list.push("reset-mfa");
      list.push("suspend");
      break;
  }
  if (u.id === selfId) list = list.filter((a) => !SELF_FORBIDDEN.includes(a));
  return list;
}

function confirmText(action: UserAction, u: AdminUser): { title: string; body: ReactNode; label: string } {
  const who = <strong className="text-fg">{u.name ? `${u.name} (${u.email})` : u.email}</strong>;
  switch (action) {
    case "reject":
      return {
        title: "Reject this account request?",
        body: <>{who} will not be able to sign in. You can approve the request later from the Rejected tab.</>,
        label: "Reject",
      };
    case "suspend":
      return {
        title: "Suspend this user?",
        body: (
          <>
            {who} will be signed out of every session immediately and can&apos;t sign in until reactivated. Their workspaces and
            conversations are kept.
          </>
        ),
        label: "Suspend",
      };
    case "make-admin":
      return {
        title: "Make this user an administrator?",
        body: (
          <>
            {who} will get full control of this installation: users, settings, email, the audit log and the operations tools.
            They must enable two-factor authentication before they can open the admin console.
          </>
        ),
        label: "Make administrator",
      };
    case "revoke-admin":
      return {
        title: "Revoke administrator access?",
        body: <>{who} will lose access to the admin console and operations tools. Their regular account stays active.</>,
        label: "Revoke access",
      };
    case "reset-mfa":
      return {
        title: "Reset two-factor authentication?",
        body: (
          <>
            {who}&apos;s authenticator app and passkeys will be removed and they will be signed out everywhere. They can sign in with
            just their password and set up two-factor authentication again. Only do this after verifying their identity.
          </>
        ),
        label: "Reset two-factor",
      };
    default:
      return { title: `${ACTION_LABEL[action]}?`, body: who, label: ACTION_LABEL[action] };
  }
}

function UserBadges({ u }: { u: AdminUser }) {
  return (
    <span className="flex flex-wrap gap-1.5">
      {u.is_superadmin ? (
        <span className="badge badge-accent">
          <IconShield size={11} /> Admin
        </span>
      ) : null}
      {u.totp_enabled ? <span className="badge badge-teal">2FA</span> : null}
      {u.email_verified ? null : <span className="badge">Email not verified</span>}
    </span>
  );
}

function RowActions({ u, selfId, busy, onAction, onQuotas }: {
  u: AdminUser;
  selfId: string | undefined;
  busy: boolean;
  onAction: (u: AdminUser, a: UserAction) => void;
  onQuotas: (u: AdminUser) => void;
}) {
  const actions = actionsFor(u, selfId);
  const primary = actions.find((a) => a === "approve" || a === "reactivate");
  const rest = actions.filter((a) => a !== primary);
  return (
    <div className="flex items-center justify-end gap-1.5">
      {primary ? (
        <button type="button" className="btn btn-primary btn-sm" onClick={() => onAction(u, primary)} disabled={busy}>
          {busy ? <span className="spinner" aria-hidden="true" /> : <IconCheck size={14} />}
          {ACTION_LABEL[primary]}
        </button>
      ) : null}
      <DropdownMenu label={`Actions for ${u.email}`} align="right" trigger={<IconDots size={18} />}>
        {(close) => (
          <>
            {rest.map((a) => (
              <button
                key={a}
                type="button"
                role="menuitem"
                className={`menu-item ${DANGEROUS.includes(a) ? "menu-item-danger" : ""}`}
                onClick={() => {
                  close();
                  onAction(u, a);
                }}
              >
                {ACTION_LABEL[a]}
              </button>
            ))}
            {rest.length ? <div className="menu-sep" role="separator" /> : null}
            <button
              type="button"
              role="menuitem"
              className="menu-item"
              onClick={() => {
                close();
                onQuotas(u);
              }}
            >
              Edit quotas…
            </button>
          </>
        )}
      </DropdownMenu>
    </div>
  );
}

function quotaSummary(q: Quotas | undefined): string | null {
  if (!q) return null;
  const parts: string[] = [];
  if (q.max_concurrent_runs !== undefined) parts.push(`${q.max_concurrent_runs} concurrent`);
  if (q.daily_tokens !== undefined) parts.push(`${formatNumber(q.daily_tokens)} tokens/day`);
  if (q.max_workspaces !== undefined) parts.push(`${q.max_workspaces} workspaces`);
  return parts.length ? parts.join(" · ") : null;
}

/* ------------------------------------------------------------------ quotas dialog */

function QuotasDialog({ user, onClose, onSaved }: { user: AdminUser | null; onClose: () => void; onSaved: () => void }) {
  const [runs, setRuns] = useState("");
  const [tokens, setTokens] = useState("");
  const [ws, setWs] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!user) return;
    const q = user.quotas ?? {};
    setRuns(q.max_concurrent_runs !== undefined ? String(q.max_concurrent_runs) : "");
    setTokens(q.daily_tokens !== undefined ? String(q.daily_tokens) : "");
    setWs(q.max_workspaces !== undefined ? String(q.max_workspaces) : "");
    setError(null);
    setBusy(false);
  }, [user]);

  const parse = (v: string, label: string, max?: number): number | null => {
    const t = v.trim().replace(/[,_\s]/g, "");
    if (!t) return null;
    if (!/^\d+$/.test(t)) throw new Error(`${label} must be a whole number.`);
    const n = Number(t);
    if (max !== undefined && n > max) throw new Error(`${label} can be at most ${max}.`);
    return n;
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!user) return;
    setError(null);
    let body: Record<string, number | null>;
    try {
      body = {
        max_concurrent_runs: parse(runs, "Concurrent answers", 100),
        daily_tokens: parse(tokens, "Daily tokens"),
        max_workspaces: parse(ws, "Owned workspaces", 1000),
      };
    } catch (err) {
      setError(errorMessage(err));
      return;
    }
    setBusy(true);
    try {
      await api(`/api/admin/users/${user.id}/quotas`, { method: "PUT", body });
      onSaved();
      onClose();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog
      open={user !== null}
      onClose={onClose}
      title="Resource quotas"
      description={user ? <>Limits for {user.name ? `${user.name} (${user.email})` : user.email}. Leave a field blank to use the default.</> : null}
    >
      <form onSubmit={submit} className="flex flex-col gap-4 pb-1" noValidate>
        <Field label="Concurrent answers" htmlFor="q-runs" hint="Answers this user can have in progress at once. Default 3; 0 blocks new answers.">
          <input id="q-runs" className="input" inputMode="numeric" placeholder="Default (3)" value={runs} onChange={(e) => setRuns(e.target.value)} />
        </Field>
        <Field label="Daily tokens" htmlFor="q-tokens" hint="Input plus output tokens over a rolling 24 hours. Default unlimited.">
          <input id="q-tokens" className="input" inputMode="numeric" placeholder="Unlimited" value={tokens} onChange={(e) => setTokens(e.target.value)} />
        </Field>
        <Field label="Owned workspaces" htmlFor="q-ws" hint="How many workspaces this user may own. Default 20.">
          <input id="q-ws" className="input" inputMode="numeric" placeholder="Default (20)" value={ws} onChange={(e) => setWs(e.target.value)} />
        </Field>
        {error ? <Alert kind="danger">{error}</Alert> : null}
        <div className="-mx-5 mt-1 flex justify-end gap-2 border-t border-border bg-surface-2 px-5 py-3.5">
          <button type="button" className="btn btn-secondary" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <SubmitButton busy={busy}>Save quotas</SubmitButton>
        </div>
      </form>
    </Dialog>
  );
}

/* ------------------------------------------------------------------ invite dialog */

function InviteDialog({ open, onClose, onInvited }: { open: boolean; onClose: () => void; onInvited: () => void }) {
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [admin, setAdmin] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<{ email: string; setup_link: string } | null>(null);

  useEffect(() => {
    if (open) {
      setEmail("");
      setName("");
      setAdmin(false);
      setError(null);
      setResult(null);
      setBusy(false);
    }
  }, [open]);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    if (!email.trim()) {
      setError("Enter an email address.");
      return;
    }
    setBusy(true);
    try {
      const r = await api<{ email: string; setup_link: string }>("/api/admin/users", {
        body: { email: email.trim(), name: name.trim(), superadmin: admin },
      });
      setResult(r);
      onInvited();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={result ? "Account created" : "Invite a user"}
      description={result ? null : "Creates an active account and a one-time link to choose a password."}
      footer={
        result ? (
          <button type="button" className="btn btn-primary" onClick={onClose}>
            Done
          </button>
        ) : undefined
      }
    >
      {result ? (
        <div className="flex flex-col gap-4">
          <Alert kind="success" title={`${result.email} can now set a password`}>
            The link below was also emailed to them if email delivery is configured. It is valid for 7 days and works once.
          </Alert>
          <div>
            <div className="label">Setup link</div>
            <div className="flex items-stretch gap-2">
              <input className="input font-mono text-xs" readOnly value={result.setup_link} onFocus={(e) => e.currentTarget.select()} aria-label="Setup link" />
              <CopyButton text={result.setup_link} className="btn btn-secondary" />
            </div>
            <p className="hint">Share it over a trusted channel. Anyone with the link can set this account&apos;s password.</p>
          </div>
        </div>
      ) : (
        <form onSubmit={submit} className="flex flex-col gap-4 pb-1" noValidate>
          <Field label="Email address" htmlFor="inv-email">
            <input id="inv-email" type="email" className="input" autoComplete="off" required value={email} onChange={(e) => setEmail(e.target.value)} placeholder="name@example.org" autoFocus />
          </Field>
          <Field label="Name" htmlFor="inv-name" hint="Optional.">
            <input id="inv-name" className="input" autoComplete="off" value={name} onChange={(e) => setName(e.target.value)} />
          </Field>
          <label className="flex cursor-pointer items-start gap-3 rounded-lg border border-border p-3 hover:bg-surface-2">
            <input type="checkbox" className="mt-1 h-4 w-4" style={{ accentColor: "var(--accent)" }} checked={admin} onChange={(e) => setAdmin(e.target.checked)} />
            <span>
              <span className="block text-sm font-semibold">Administrator</span>
              <span className="block text-sm text-muted">Full control of this installation. They must enable two-factor authentication first.</span>
            </span>
          </label>
          {error ? <Alert kind="danger">{error}</Alert> : null}
          <div className="-mx-5 mt-1 flex justify-end gap-2 border-t border-border bg-surface-2 px-5 py-3.5">
            <button type="button" className="btn btn-secondary" onClick={onClose} disabled={busy}>
              Cancel
            </button>
            <SubmitButton busy={busy}>Create account</SubmitButton>
          </div>
        </form>
      )}
    </Dialog>
  );
}

/* ------------------------------------------------------------------ page */

export function UsersPage() {
  const me = useMe();
  const selfId = me?.user.id;
  const [query, setQuery] = useState("");
  const q = useDebounced(query.trim(), 300);
  const { data, error, loading, reload } = useApi<AdminUser[]>(`/api/admin/users?limit=1000&q=${encodeURIComponent(q)}`);
  const [tab, setTab] = useState<Tab | null>(null);
  const [rowBusy, setRowBusy] = useState<string | null>(null);
  const [confirm, setConfirm] = useState<{ user: AdminUser; action: UserAction } | null>(null);
  const [quotasFor, setQuotasFor] = useState<AdminUser | null>(null);
  const [inviteOpen, setInviteOpen] = useState(false);
  const [notice, setNotice] = useState<{ kind: "success" | "danger"; text: string } | null>(null);

  const counts = useMemo(() => {
    const c: Record<Tab, number> = { pending_approval: 0, active: 0, suspended: 0, rejected: 0, all: 0 };
    for (const u of data ?? []) {
      c.all++;
      if (u.status in c) c[u.status as Exclude<Tab, "all">]++;
    }
    return c;
  }, [data]);

  // Default tab: pending approval when anyone is waiting, otherwise active.
  useEffect(() => {
    if (tab === null && data) setTab(counts.pending_approval > 0 ? "pending_approval" : "active");
  }, [data, tab, counts.pending_approval]);

  useEffect(() => {
    if (!notice) return;
    const t = setTimeout(() => setNotice(null), 6000);
    return () => clearTimeout(t);
  }, [notice]);

  const current: Tab = tab ?? "pending_approval";
  const rows = useMemo(() => (data ?? []).filter((u) => current === "all" || u.status === current), [data, current]);

  const perform = async (u: AdminUser, action: UserAction) => {
    await api(`/api/admin/users/${u.id}/${action}`, { method: "POST" });
    setNotice({ kind: "success", text: `${ACTION_LABEL[action]}: ${u.email}` });
    await reload(true);
  };

  const onAction = (u: AdminUser, action: UserAction) => {
    if (NEEDS_CONFIRM.includes(action)) {
      setConfirm({ user: u, action });
      return;
    }
    setRowBusy(u.id);
    perform(u, action)
      .catch((e) => setNotice({ kind: "danger", text: errorMessage(e) }))
      .finally(() => setRowBusy(null));
  };

  const confirmInfo = confirm ? confirmText(confirm.action, confirm.user) : null;

  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        title="Users"
        description="Approve sign-ups, manage access and set per-user resource quotas."
        actions={
          <button type="button" className="btn btn-primary" onClick={() => setInviteOpen(true)}>
            <IconUserPlus size={16} />
            Invite user
          </button>
        }
      />

      {notice ? <Alert kind={notice.kind}>{notice.text}</Alert> : null}

      <div className="card overflow-hidden">
        <div className="flex flex-col gap-3 border-b border-border p-4 sm:flex-row sm:items-center">
          <div className="relative flex-1 sm:max-w-sm">
            <IconSearch size={16} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-subtle" />
            <input
              type="search"
              className="input pl-9"
              placeholder="Search by name or email"
              aria-label="Search users"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
          </div>
          {loading && data ? <span className="spinner text-muted" aria-label="Searching" /> : null}
        </div>
        <div className="tabs px-2" role="tablist" aria-label="Filter users by status">
          {TABS.map((t) => (
            <button
              key={t.id}
              type="button"
              role="tab"
              className="tab"
              aria-selected={current === t.id}
              onClick={() => setTab(t.id)}
            >
              {t.label}
              {data ? (
                <span className={`badge ${t.id === "pending_approval" && counts.pending_approval > 0 ? "badge-warning" : ""}`}>{counts[t.id]}</span>
              ) : null}
            </button>
          ))}
        </div>

        {error && !data ? (
          <ErrorState title="Couldn't load users" message={error} onRetry={() => void reload()} />
        ) : !data ? (
          <ul className="divide-y divide-border" aria-hidden="true">
            {Array.from({ length: 6 }, (_, i) => (
              <li key={i} className="flex items-center gap-3 px-4 py-4">
                <div className="skeleton h-8 w-8 rounded-full" />
                <div className="flex-1">
                  <div className="skeleton h-4 w-40" />
                  <div className="skeleton mt-2 h-3 w-56" />
                </div>
                <div className="skeleton h-6 w-20" />
              </li>
            ))}
          </ul>
        ) : rows.length === 0 ? (
          <EmptyState icon={<IconUsers size={22} />} title={q ? "No users match your search" : current === "pending_approval" ? "Nobody is waiting for approval" : "No users here"}>
            {q
              ? "Try a different name or email address."
              : current === "pending_approval"
                ? "New sign-ups appear here after they confirm their email address."
                : "Users with this status will be listed here."}
          </EmptyState>
        ) : (
          <>
            {/* Desktop table */}
            <div className="scroll-thin hidden overflow-x-auto md:block">
              <table className="table">
                <thead>
                  <tr>
                    <th scope="col">User</th>
                    <th scope="col">Status</th>
                    <th scope="col">Joined</th>
                    <th scope="col">Last sign-in</th>
                    <th scope="col">Note &amp; quotas</th>
                    <th scope="col">
                      <span className="sr-only">Actions</span>
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((u) => (
                    <tr key={u.id}>
                      <td>
                        <div className="flex items-start gap-3">
                          <Avatar name={u.name} email={u.email} />
                          <div className="min-w-0">
                            <div className="font-medium">
                              {u.name || <span className="text-muted">No name</span>}
                              {u.id === selfId ? <span className="ml-1.5 text-xs font-normal text-muted">(you)</span> : null}
                            </div>
                            <div className="truncate text-sm text-muted">{u.email}</div>
                            <div className="mt-1.5">
                              <UserBadges u={u} />
                            </div>
                          </div>
                        </div>
                      </td>
                      <td>
                        <UserStatusBadge status={u.status as UserStatus} />
                      </td>
                      <td className="whitespace-nowrap text-muted" title={u.created_at ?? undefined}>
                        {formatDate(u.created_at)}
                      </td>
                      <td className="whitespace-nowrap text-muted" title={u.last_login_at ?? undefined}>
                        {relativeTime(u.last_login_at)}
                      </td>
                      <td className="max-w-xs">
                        {u.signup_note ? <p className="line-clamp-3 text-sm" title={u.signup_note}>&ldquo;{u.signup_note}&rdquo;</p> : null}
                        {quotaSummary(u.quotas) ? <p className="mt-1 text-xs text-muted">Quotas: {quotaSummary(u.quotas)}</p> : null}
                        {!u.signup_note && !quotaSummary(u.quotas) ? <span className="text-subtle">—</span> : null}
                      </td>
                      <td>
                        <RowActions u={u} selfId={selfId} busy={rowBusy === u.id} onAction={onAction} onQuotas={setQuotasFor} />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {/* Mobile cards */}
            <ul className="divide-y divide-border md:hidden">
              {rows.map((u) => (
                <li key={u.id} className="flex flex-col gap-3 p-4">
                  <div className="flex items-start gap-3">
                    <Avatar name={u.name} email={u.email} />
                    <div className="min-w-0 flex-1">
                      <div className="font-medium">
                        {u.name || <span className="text-muted">No name</span>}
                        {u.id === selfId ? <span className="ml-1.5 text-xs font-normal text-muted">(you)</span> : null}
                      </div>
                      <div className="truncate text-sm text-muted">{u.email}</div>
                    </div>
                    <UserStatusBadge status={u.status as UserStatus} />
                  </div>
                  <UserBadges u={u} />
                  {u.signup_note ? <p className="text-sm">&ldquo;{u.signup_note}&rdquo;</p> : null}
                  <div className="text-xs text-muted">
                    Joined {formatDate(u.created_at)} · Last sign-in {relativeTime(u.last_login_at)}
                    {quotaSummary(u.quotas) ? <> · Quotas: {quotaSummary(u.quotas)}</> : null}
                  </div>
                  <RowActions u={u} selfId={selfId} busy={rowBusy === u.id} onAction={onAction} onQuotas={setQuotasFor} />
                </li>
              ))}
            </ul>
            {data.length >= 1000 ? (
              <p className="border-t border-border px-4 py-3 text-xs text-muted">Showing the 1,000 most recent accounts. Search to narrow the list.</p>
            ) : null}
          </>
        )}
      </div>

      <ConfirmDialog
        open={confirm !== null}
        onClose={() => setConfirm(null)}
        onConfirm={async () => {
          if (confirm) await perform(confirm.user, confirm.action);
        }}
        title={confirmInfo?.title ?? ""}
        confirmLabel={confirmInfo?.label}
        danger={confirm ? DANGEROUS.includes(confirm.action) : false}
      >
        {confirmInfo?.body}
      </ConfirmDialog>

      <QuotasDialog
        user={quotasFor}
        onClose={() => setQuotasFor(null)}
        onSaved={() => {
          setNotice({ kind: "success", text: `Quotas saved for ${quotasFor?.email ?? "user"}` });
          void reload(true);
        }}
      />

      <InviteDialog open={inviteOpen} onClose={() => setInviteOpen(false)} onInvited={() => void reload(true)} />
    </div>
  );
}
