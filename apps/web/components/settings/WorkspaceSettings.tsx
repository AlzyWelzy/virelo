// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, ApiError, errorMessage } from "@/lib/api";
import { useApp } from "@/lib/app-context";
import { formatDate } from "@/lib/format";
import { canManage, ROLE_DESCRIPTIONS, ROLE_LABELS, type Member, type Role, type Workspace } from "@/lib/types";
import { TopBar } from "../AppShell";
import { InvitationsSection } from "./InvitationsSection";
import { WebhooksSection } from "./WebhooksSection";
import { WorkspaceData } from "../collab/WorkspaceData";
import { BrandKitsSection } from "../creative/BrandKitsPage";
import { IconArrowLeft, IconTrash, IconUserPlus, IconUsers } from "../icons";
import { Alert, Avatar, ConfirmDialog, Dialog, EmptyState, ErrorState, Field, LoadingState, Section, SubmitButton } from "../ui";

const ROLES: Role[] = ["owner", "admin", "member", "viewer"];

function RoleSelect({ value, onChange, allowOwner, disabled, id, small }: {
  value: Role;
  onChange: (r: Role) => void;
  allowOwner: boolean;
  disabled?: boolean;
  id?: string;
  small?: boolean;
}) {
  return (
    <select
      id={id}
      className={`select ${small ? "select-sm w-32" : ""}`}
      value={value}
      disabled={disabled}
      onChange={(e) => onChange(e.target.value as Role)}
      aria-label="Role"
    >
      {ROLES.filter((r) => allowOwner || r !== "owner" || value === "owner").map((r) => (
        <option key={r} value={r} disabled={r === "owner" && !allowOwner}>
          {ROLE_LABELS[r]}
        </option>
      ))}
    </select>
  );
}

function General({ ws, onRenamed }: { ws: Workspace; onRenamed: (w: Workspace) => void }) {
  const [name, setName] = useState(ws.name);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const manager = canManage(ws.role);
  useEffect(() => setName(ws.name), [ws.name]);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!name.trim() || name.trim() === ws.name) return;
    setBusy(true);
    setError(null);
    setSaved(false);
    try {
      const w = await api<Workspace>(`/workspaces/${ws.id}`, { method: "PATCH", body: { name: name.trim() } });
      onRenamed({ ...ws, name: w.name });
      setSaved(true);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Section title="General">
      <form onSubmit={submit} className="flex flex-col gap-4">
        {error ? <Alert kind="danger">{error}</Alert> : null}
        {saved ? <Alert kind="success">Workspace renamed.</Alert> : null}
        <Field label="Workspace name" htmlFor="ws-name" hint={manager ? undefined : "Only owners and admins can rename this workspace."}>
          <div className="flex flex-col gap-2 sm:flex-row">
            <input id="ws-name" className="input" value={name} maxLength={200} disabled={!manager} onChange={(e) => setName(e.target.value)} required />
            {manager ? (
              <SubmitButton busy={busy} disabled={!name.trim() || name.trim() === ws.name}>
                Save
              </SubmitButton>
            ) : null}
          </div>
        </Field>
        <dl className="grid gap-4 text-sm sm:grid-cols-3">
          <div>
            <dt className="text-xs font-semibold uppercase tracking-wide text-subtle">Your role</dt>
            <dd className="mt-1">
              <span className="badge badge-accent">{ws.role ? ROLE_LABELS[ws.role] : "—"}</span>
            </dd>
          </div>
          <div>
            <dt className="text-xs font-semibold uppercase tracking-wide text-subtle">Created</dt>
            <dd className="mt-1">{formatDate(ws.created_at)}</dd>
          </div>
          <div>
            <dt className="text-xs font-semibold uppercase tracking-wide text-subtle">Members</dt>
            <dd className="mt-1">{ws.member_count ?? "—"}</dd>
          </div>
        </dl>
      </form>
    </Section>
  );
}

function AddMember({ ws, onAdded, onInvite }: { ws: Workspace; onAdded: () => void; onInvite: (email: string) => void }) {
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<Role>("member");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [added, setAdded] = useState<string | null>(null);
  const [noAccount, setNoAccount] = useState<string | null>(null);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    setAdded(null);
    setNoAccount(null);
    try {
      const m = await api<Member>(`/workspaces/${ws.id}/members`, { body: { email: email.trim(), role } });
      setAdded(`${m.name || m.email} was added as ${ROLE_LABELS[m.role].toLowerCase()}.`);
      setEmail("");
      onAdded();
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) setNoAccount(email.trim());
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <form onSubmit={submit} className="flex flex-col gap-3 rounded-xl border border-border bg-surface-2 p-4">
      <div className="flex items-center gap-2 text-sm font-semibold">
        <IconUserPlus size={16} /> Add a member
      </div>
      {error ? (
        <Alert
          kind="danger"
          action={
            noAccount ? (
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={() => {
                  onInvite(noAccount);
                  setError(null);
                  setNoAccount(null);
                }}
              >
                Invite by email instead
              </button>
            ) : undefined
          }
        >
          {error}
        </Alert>
      ) : null}
      {added ? <Alert kind="success">{added}</Alert> : null}
      <div className="flex flex-col gap-2 sm:flex-row">
        <label htmlFor="member-email" className="sr-only">
          Email address
        </label>
        <input
          id="member-email"
          className="input flex-1"
          type="email"
          placeholder="colleague@example.com"
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          required
        />
        <div className="sm:w-40">
          <RoleSelect value={role} onChange={setRole} allowOwner={ws.role === "owner"} />
        </div>
        <SubmitButton busy={busy} disabled={!email.trim()}>
          Add
        </SubmitButton>
      </div>
      <p className="text-xs text-muted">
        They need an active account on this Virelo first. {ROLE_LABELS[role]}: {ROLE_DESCRIPTIONS[role].toLowerCase()}.
      </p>
    </form>
  );
}

function Members({ ws, onChanged, onLeft, onInvite }: { ws: Workspace; onChanged: () => void; onLeft: () => void; onInvite: (email: string) => void }) {
  const { me } = useApp();
  const [members, setMembers] = useState<Member[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [rowError, setRowError] = useState<string | null>(null);
  const [savingId, setSavingId] = useState<string | null>(null);
  const [removing, setRemoving] = useState<Member | null>(null);
  const [filter, setFilter] = useState("");
  const manager = canManage(ws.role);

  const load = useCallback(async () => {
    setError(null);
    try {
      setMembers(await api<Member[]>(`/workspaces/${ws.id}/members`));
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [ws.id]);

  useEffect(() => {
    load();
  }, [load]);

  const changeRole = async (m: Member, role: Role) => {
    if (role === m.role) return;
    setSavingId(m.user_id);
    setRowError(null);
    try {
      await api(`/workspaces/${ws.id}/members/${m.user_id}`, { method: "PATCH", body: { role } });
      setMembers((list) => list?.map((x) => (x.user_id === m.user_id ? { ...x, role } : x)) ?? null);
      if (m.user_id === me.user.id) onChanged();
    } catch (e) {
      setRowError(`${m.name || m.email}: ${errorMessage(e)}`);
    } finally {
      setSavingId(null);
    }
  };

  const isSelf = (m: Member) => m.user_id === me.user.id;

  return (
    <Section id="members" title="Members" description="People who can see this workspace's conversations.">
      <div className="flex flex-col gap-4">
        {manager ? <AddMember ws={ws} onAdded={() => { load(); onChanged(); }} onInvite={onInvite} /> : null}
        {members && members.length > 8 ? (
          <div>
            <label htmlFor="member-filter" className="sr-only">
              Filter members
            </label>
            <input
              id="member-filter"
              type="search"
              className="input"
              placeholder={`Filter ${members.length} members by name, email or role`}
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
            />
          </div>
        ) : null}
        {rowError ? <Alert kind="danger">{rowError}</Alert> : null}
        {error ? (
          <ErrorState title="Couldn't load members" message={error} onRetry={load} className="py-6" />
        ) : !members ? (
          <div className="space-y-2" role="status" aria-label="Loading members">
            {[0, 1, 2].map((i) => (
              <div key={i} className="skeleton h-14" />
            ))}
          </div>
        ) : members.length === 0 ? (
          <EmptyState icon={<IconUsers size={22} />} title="No members" />
        ) : (
          <ul className="divide-y divide-border overflow-hidden rounded-xl border border-border">
            {members
              .filter((m) => {
                const f = filter.trim().toLowerCase();
                return !f || `${m.name} ${m.email} ${ROLE_LABELS[m.role]}`.toLowerCase().includes(f);
              })
              .map((m) => (
              <li key={m.user_id} className="flex flex-col gap-3 px-4 py-3 sm:flex-row sm:items-center">
                <div className="flex min-w-0 flex-1 items-center gap-3">
                  <Avatar name={m.name} email={m.email} size={36} />
                  <div className="min-w-0">
                    <div className="flex items-center gap-2 truncate text-sm font-semibold">
                      {m.name || m.email.split("@")[0]}
                      {isSelf(m) ? <span className="badge badge-teal">You</span> : null}
                    </div>
                    <div className="truncate text-xs text-muted">{m.email}</div>
                  </div>
                </div>
                <div className="flex items-center gap-2 pl-12 sm:pl-0">
                  {manager ? (
                    <RoleSelect
                      small
                      value={m.role}
                      allowOwner={ws.role === "owner"}
                      disabled={savingId === m.user_id || (m.role === "owner" && ws.role !== "owner")}
                      onChange={(r) => changeRole(m, r)}
                    />
                  ) : (
                    <span className="badge">{ROLE_LABELS[m.role]}</span>
                  )}
                  {savingId === m.user_id ? <span className="spinner text-muted" aria-hidden="true" /> : null}
                  {manager || isSelf(m) ? (
                    <button
                      type="button"
                      className="btn btn-danger-ghost btn-sm"
                      onClick={() => setRemoving(m)}
                      disabled={m.role === "owner" && ws.role !== "owner" && !isSelf(m)}
                    >
                      {isSelf(m) ? "Leave" : "Remove"}
                    </button>
                  ) : null}
                </div>
              </li>
            ))}
          </ul>
        )}
      </div>
      <ConfirmDialog
        open={removing !== null}
        onClose={() => setRemoving(null)}
        danger
        title={removing && isSelf(removing) ? "Leave this workspace?" : "Remove member?"}
        confirmLabel={removing && isSelf(removing) ? "Leave workspace" : "Remove"}
        onConfirm={async () => {
          if (!removing) return;
          await api(`/workspaces/${ws.id}/members/${removing.user_id}`, { method: "DELETE" });
          if (isSelf(removing)) onLeft();
          else {
            setMembers((list) => list?.filter((x) => x.user_id !== removing.user_id) ?? null);
            onChanged();
          }
        }}
      >
        {removing && isSelf(removing) ? (
          <>You&apos;ll lose access to <span className="font-semibold text-fg">{ws.name}</span> and its conversations until someone adds you again.</>
        ) : (
          <>
            <span className="font-semibold text-fg">{removing?.name || removing?.email}</span> will lose access to this workspace and
            its conversations.
          </>
        )}
      </ConfirmDialog>
    </Section>
  );
}

function LeaveWorkspace({ ws, onLeft }: { ws: Workspace; onLeft: () => void }) {
  const { me } = useApp();
  const [open, setOpen] = useState(false);
  return (
    <section className="card">
      <div className="flex flex-col gap-4 p-5 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h2 className="text-base font-semibold">Leave workspace</h2>
          <p className="mt-0.5 text-sm text-muted">
            {ws.role === "owner"
              ? "You can leave once another member is an owner; a workspace always keeps at least one."
              : "You lose access to its conversations, files and knowledge until someone adds you again."}
          </p>
        </div>
        <button type="button" className="btn btn-danger-ghost shrink-0" onClick={() => setOpen(true)}>
          Leave workspace
        </button>
      </div>
      <ConfirmDialog
        open={open}
        onClose={() => setOpen(false)}
        danger
        title="Leave this workspace?"
        confirmLabel="Leave workspace"
        onConfirm={async () => {
          await api(`/workspaces/${ws.id}/members/${me.user.id}`, { method: "DELETE" });
          onLeft();
        }}
      >
        You&apos;ll lose access to <span className="font-semibold text-fg">{ws.name}</span> until someone adds you again.
      </ConfirmDialog>
    </section>
  );
}

function DangerZone({ ws, onDeleted }: { ws: Workspace; onDeleted: () => void }) {
  const [open, setOpen] = useState(false);
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const remove = async () => {
    setBusy(true);
    setError(null);
    try {
      await api(`/workspaces/${ws.id}`, { method: "DELETE" });
      setOpen(false);
      onDeleted();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="card" style={{ borderColor: "color-mix(in srgb, var(--danger) 35%, var(--border))" }}>
      <div className="flex flex-col gap-4 p-5 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h2 className="text-base font-semibold text-danger">Delete workspace</h2>
          <p className="mt-0.5 text-sm text-muted">Permanently deletes this workspace, all of its conversations and memberships.</p>
        </div>
        <button
          type="button"
          className="btn btn-danger shrink-0"
          onClick={() => {
            setTyped("");
            setError(null);
            setOpen(true);
          }}
        >
          <IconTrash size={16} /> Delete workspace
        </button>
      </div>
      <Dialog
        open={open}
        onClose={() => !busy && setOpen(false)}
        title="Delete this workspace?"
        description="This can't be undone. Every conversation in it is deleted for all members."
        footer={
          <>
            <button type="button" className="btn btn-secondary" onClick={() => setOpen(false)} disabled={busy}>
              Cancel
            </button>
            <button type="button" className="btn btn-danger" onClick={remove} disabled={busy || typed.trim() !== ws.name.trim()}>
              {busy ? <span className="spinner" aria-hidden="true" /> : null}
              Delete permanently
            </button>
          </>
        }
      >
        {error ? (
          <Alert kind="danger" className="mb-4">
            {error}
          </Alert>
        ) : null}
        <Field label={<>Type <span className="font-mono">{ws.name}</span> to confirm</>} htmlFor="confirm-ws-name">
          <input id="confirm-ws-name" className="input" value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" autoFocus />
        </Field>
      </Dialog>
    </section>
  );
}

export function WorkspaceSettings({ workspaceId }: { workspaceId: string }) {
  const { refreshWorkspaces, setWorkspaceId, workspace: current } = useApp();
  const router = useRouter();
  const [ws, setWs] = useState<Workspace | null>(null);
  const [state, setState] = useState<"loading" | "ready" | "notfound" | "error">("loading");
  const [error, setError] = useState("");
  const [inviteEmail, setInviteEmail] = useState<string | null>(null);

  const load = useCallback(async () => {
    setState((s) => (s === "ready" ? s : "loading"));
    try {
      setWs(await api<Workspace>(`/workspaces/${workspaceId}`));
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
    load();
  }, [load]);

  useEffect(() => {
    if (state === "ready" && current?.id !== workspaceId) setWorkspaceId(workspaceId);
  }, [state, current?.id, workspaceId, setWorkspaceId]);

  const goneFromWorkspace = async () => {
    await refreshWorkspaces();
    router.push("/");
  };

  return (
    <>
      <TopBar title={ws ? `${ws.name} · Settings` : "Workspace settings"}>
        <Link href="/" className="btn btn-ghost btn-sm">
          <IconArrowLeft size={15} /> <span className="hidden sm:inline">Back to chat</span>
        </Link>
      </TopBar>
      <div className="scroll-thin min-h-0 flex-1 overflow-y-auto">
        {state === "loading" ? (
          <LoadingState label="Loading workspace…" className="h-full" />
        ) : state === "notfound" ? (
          <EmptyState
            className="h-full"
            icon={<IconUsers size={22} />}
            title="Workspace not found"
            action={
              <Link href="/" className="btn btn-primary">
                Back to chat
              </Link>
            }
          >
            It may have been deleted, or you&apos;re no longer a member.
          </EmptyState>
        ) : state === "error" || !ws ? (
          <ErrorState className="h-full" title="Couldn't load this workspace" message={error} onRetry={load} />
        ) : (
          <div className="mx-auto flex w-full max-w-3xl flex-col gap-6 px-4 py-6 sm:px-6 sm:py-8">
            <div>
              <h1 className="text-2xl font-bold tracking-tight">{ws.name}</h1>
              <p className="mt-1 text-sm text-muted">Workspace settings, members and data.</p>
            </div>
            <General
              ws={ws}
              onRenamed={(w) => {
                setWs(w);
                refreshWorkspaces();
              }}
            />
            <Members ws={ws} onChanged={() => { load(); refreshWorkspaces(); }} onLeft={goneFromWorkspace} onInvite={(e) => setInviteEmail(e)} />
            {canManage(ws.role) ? <InvitationsSection ws={ws} prefill={inviteEmail} onPrefillUsed={() => setInviteEmail(null)} /> : null}
            {canManage(ws.role) ? <WebhooksSection ws={ws} /> : null}
            <BrandKitsSection workspaceId={ws.id} />
            <WorkspaceData ws={ws} />
            <LeaveWorkspace ws={ws} onLeft={goneFromWorkspace} />
            {ws.role === "owner" ? <DangerZone ws={ws} onDeleted={goneFromWorkspace} /> : null}
          </div>
        )}
      </div>
    </>
  );
}
