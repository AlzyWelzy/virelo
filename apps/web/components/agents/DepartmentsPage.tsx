// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { useCallback, useEffect, useId, useState, type FormEvent } from "react";
import { api, errorMessage } from "@/lib/api";
import { canWrite, type Agent, type Department, type Workspace } from "@/lib/types";
import { IconPencil, IconPlus, IconTrash, IconUsers } from "../icons";
import { Alert, ConfirmDialog, Dialog, EmptyState, ErrorState, Field, PageHeader, SubmitButton } from "../ui";
import { AgentAvatar, Toggle, useAgents, WorkspacePage } from "./shared";

function DepartmentDialog({ open, workspaceId, editing, agents, onClose, onSaved }: {
  open: boolean;
  workspaceId: string;
  editing: Department | null;
  agents: Agent[];
  onClose: () => void;
  onSaved: (d: Department) => void;
}) {
  const uid = useId().replace(/[^a-zA-Z0-9_-]/g, "");
  const [name, setName] = useState("");
  const [slug, setSlug] = useState("");
  const [description, setDescription] = useState("");
  const [lead, setLead] = useState("");
  const [members, setMembers] = useState<string[]>([]);
  const [enabled, setEnabled] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setName(editing?.name ?? "");
    setSlug(editing?.slug ?? "");
    setDescription(editing?.description ?? "");
    setLead(editing?.lead_agent_id ?? "");
    setMembers(editing?.member_ids ?? []);
    setEnabled(editing?.enabled ?? true);
    setError(null);
    setBusy(false);
  }, [open, editing]);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!name.trim() || !lead) return;
    setBusy(true);
    setError(null);
    try {
      const body = { name: name.trim(), description: description.trim(), lead_agent_id: lead, member_ids: members.filter((m) => m !== lead), enabled };
      const d = editing
        ? await api<Department>(`/departments/${editing.id}`, { method: "PATCH", body })
        : await api<Department>(`/workspaces/${workspaceId}/departments`, { body: { ...body, slug: slug.trim() || undefined } });
      onSaved(d);
      onClose();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const id = (s: string) => `${uid}-${s}`;
  return (
    <Dialog
      open={open}
      wide
      onClose={() => !busy && onClose()}
      title={editing ? `Edit ${editing.name}` : "New department"}
      description="A team of agents under a lead. The supervisor hands a task to the department; the lead decides which member does the work."
    >
      <form onSubmit={submit} className="flex flex-col gap-4 pb-1">
        {error ? <Alert kind="danger">{error}</Alert> : null}
        <Field label="Name" htmlFor={id("name")}>
          <input id={id("name")} className="input" value={name} maxLength={120} required autoFocus onChange={(e) => setName(e.target.value)} placeholder="e.g. Marketing" />
        </Field>
        {editing ? (
          <p className="-mt-2 text-xs text-muted">
            The supervisor calls it <code className="font-mono">{editing.key}</code>.
          </p>
        ) : (
          <Field label="Handle (optional)" htmlFor={id("slug")} hint="The supervisor calls it dept:<handle>. Made from the name if empty.">
            <input id={id("slug")} className="input font-mono" value={slug} maxLength={60} onChange={(e) => setSlug(e.target.value.toLowerCase())} pattern="[a-z0-9][a-z0-9_-]{0,59}" placeholder="marketing" />
          </Field>
        )}
        <Field label="Description" htmlFor={id("desc")} hint="What the department handles. The supervisor reads this.">
          <textarea id={id("desc")} className="textarea min-h-16" value={description} maxLength={2000} onChange={(e) => setDescription(e.target.value)} />
        </Field>
        <Field label="Lead agent" htmlFor={id("lead")} hint="Receives the department's tasks and assigns them with its assign tool.">
          <select id={id("lead")} className="select" value={lead} required onChange={(e) => setLead(e.target.value)}>
            <option value="" disabled>
              Choose an agent…
            </option>
            {agents.map((a) => (
              <option key={a.id} value={a.id}>
                {a.name}
                {a.enabled ? "" : " (disabled)"}
              </option>
            ))}
          </select>
        </Field>
        <fieldset>
          <legend className="label">Members</legend>
          {agents.length <= 1 ? (
            <p className="text-sm text-muted">Create more agents to add members.</p>
          ) : (
            <ul className="scroll-thin grid max-h-64 gap-1.5 overflow-y-auto sm:grid-cols-2">
              {agents
                .filter((a) => a.id !== lead)
                .map((a) => (
                  <li key={a.id}>
                    <label className="flex cursor-pointer items-center gap-2 rounded-lg border border-border px-3 py-2 text-sm hover:bg-surface-2">
                      <input
                        type="checkbox"
                        className="h-4 w-4 accent-[var(--accent)]"
                        checked={members.includes(a.id)}
                        onChange={(e) => setMembers((m) => (e.target.checked ? [...m, a.id] : m.filter((x) => x !== a.id)))}
                      />
                      <AgentAvatar agent={a} size={22} />
                      <span className="truncate">{a.name}</span>
                      {a.enabled ? null : <span className="badge">disabled</span>}
                    </label>
                  </li>
                ))}
            </ul>
          )}
          <p className="hint">Disabled members are skipped. Members don&apos;t need to be delegable themselves.</p>
        </fieldset>
        <Toggle id={id("enabled")} checked={enabled} onChange={setEnabled} label="Enabled" hint="A disabled department is hidden from the supervisor." />
        <div className="flex justify-end gap-2">
          <button type="button" className="btn btn-secondary" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <SubmitButton busy={busy} disabled={!name.trim() || !lead}>
            {editing ? "Save" : "Create department"}
          </SubmitButton>
        </div>
      </form>
    </Dialog>
  );
}

function DepartmentsView({ ws }: { ws: Workspace }) {
  const writable = canWrite(ws.role);
  const { agents, error: agentsError, reload: reloadAgents } = useAgents(ws.id);
  const [depts, setDepts] = useState<Department[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [dialog, setDialog] = useState<{ editing: Department | null } | null>(null);
  const [deleting, setDeleting] = useState<Department | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      setDepts(await api<Department[]>(`/workspaces/${ws.id}/departments`));
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [ws.id]);
  useEffect(() => {
    load();
  }, [load]);

  const byId = new Map((agents ?? []).map((a) => [a.id, a]));
  const canCreate = writable && (agents?.length ?? 0) > 0;
  const newButton = writable ? (
    <button type="button" className="btn btn-primary" onClick={() => setDialog({ editing: null })} disabled={!canCreate} title={canCreate ? undefined : "Create an agent first"}>
      <IconPlus size={16} /> New department
    </button>
  ) : null;

  return (
    <>
      <PageHeader
        title="Departments"
        description="Group agents under a lead. Ask the supervisor for something a department handles and it delegates to the lead, which assigns the work to its members."
        actions={newButton}
      />
      {error || agentsError ? (
        <ErrorState
          title="Couldn't load departments"
          message={error || agentsError || ""}
          onRetry={() => {
            load();
            reloadAgents();
          }}
          className="card"
        />
      ) : depts === null || agents === null ? (
        <div className="grid gap-4 md:grid-cols-2" role="status" aria-label="Loading departments">
          <div className="skeleton h-40" />
          <div className="skeleton h-40" />
        </div>
      ) : depts.length === 0 ? (
        <EmptyState
          className="card"
          icon={<IconUsers size={22} />}
          title="No departments yet"
          action={
            agents.length === 0 ? (
              <Link href={`/w/${ws.id}/agents`} className="btn btn-primary">
                Create an agent first
              </Link>
            ) : (
              newButton ?? undefined
            )
          }
        >
          {writable ? "A department is a lead agent plus members, for example a research lead with a web researcher and a fact checker." : "Nobody has set up a department yet."}
        </EmptyState>
      ) : (
        <ul className="grid gap-4 md:grid-cols-2">
          {depts.map((d) => {
            const lead = byId.get(d.lead_agent_id);
            const members = d.member_ids.map((m) => byId.get(m)).filter((a): a is Agent => !!a);
            return (
              <li key={d.id} className="card flex flex-col p-5">
                <div className="flex items-start gap-3">
                  <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-accent-soft text-accent-soft-fg">
                    <IconUsers size={20} />
                  </span>
                  <div className="min-w-0 flex-1">
                    <h2 className="flex flex-wrap items-center gap-2 text-base font-semibold">
                      {d.name} {d.enabled ? null : <span className="badge">Disabled</span>}
                    </h2>
                    <p className="text-xs text-muted">
                      <code className="font-mono">{d.key}</code>
                    </p>
                  </div>
                  {writable ? (
                    <div className="flex gap-1">
                      <button type="button" className="icon-btn" onClick={() => setDialog({ editing: d })} aria-label={`Edit ${d.name}`}>
                        <IconPencil size={16} />
                      </button>
                      <button type="button" className="icon-btn" onClick={() => setDeleting(d)} aria-label={`Delete ${d.name}`}>
                        <IconTrash size={16} />
                      </button>
                    </div>
                  ) : null}
                </div>
                {d.description ? <p className="mt-3 text-sm text-muted">{d.description}</p> : null}
                <dl className="mt-4 space-y-3 text-sm">
                  <div>
                    <dt className="text-xs font-semibold uppercase tracking-wider text-subtle">Lead</dt>
                    <dd className="mt-1">
                      {lead ? (
                        <Link href={`/w/${ws.id}/agents?a=${lead.id}`} className="inline-flex items-center gap-2 no-underline">
                          <AgentAvatar agent={lead} size={24} /> {lead.name}
                          {lead.enabled ? null : <span className="badge badge-warning">disabled: department unavailable</span>}
                        </Link>
                      ) : (
                        "—"
                      )}
                    </dd>
                  </div>
                  <div>
                    <dt className="text-xs font-semibold uppercase tracking-wider text-subtle">Members ({members.length})</dt>
                    <dd className="mt-1 flex flex-wrap gap-2">
                      {members.length
                        ? members.map((a) => (
                            <Link key={a.id} href={`/w/${ws.id}/agents?a=${a.id}`} className={`inline-flex items-center gap-1.5 rounded-full border border-border py-0.5 pl-0.5 pr-2.5 no-underline ${a.enabled ? "" : "opacity-60"}`}>
                              <AgentAvatar agent={a} size={20} /> <span className="text-xs">{a.name}</span>
                            </Link>
                          ))
                        : <span className="text-muted">No members: the lead does the work itself.</span>}
                    </dd>
                  </div>
                </dl>
              </li>
            );
          })}
        </ul>
      )}

      <DepartmentDialog
        open={dialog !== null}
        workspaceId={ws.id}
        editing={dialog?.editing ?? null}
        agents={agents ?? []}
        onClose={() => setDialog(null)}
        onSaved={(d) => setDepts((l) => (l?.some((x) => x.id === d.id) ? l.map((x) => (x.id === d.id ? d : x)) : [...(l ?? []), d]))}
      />
      <ConfirmDialog
        open={deleting !== null}
        onClose={() => setDeleting(null)}
        danger
        title="Delete department?"
        confirmLabel="Delete department"
        onConfirm={async () => {
          if (!deleting) return;
          await api(`/departments/${deleting.id}`, { method: "DELETE" });
          const gone = deleting.id;
          setDepts((l) => l?.filter((d) => d.id !== gone) ?? null);
        }}
      >
        <span className="font-semibold text-fg">{deleting?.name}</span> will be removed. Its agents are kept.
      </ConfirmDialog>
    </>
  );
}

export function DepartmentsPage({ workspaceId }: { workspaceId: string }) {
  return (
    <WorkspacePage workspaceId={workspaceId} title="Departments" icon={<IconUsers size={22} />}>
      {(ws) => <DepartmentsView key={ws.id} ws={ws} />}
    </WorkspacePage>
  );
}
