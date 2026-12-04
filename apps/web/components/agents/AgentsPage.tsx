// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, errorMessage } from "@/lib/api";
import { useApp } from "@/lib/app-context";
import { formatDateTime, formatNumber, relativeTime } from "@/lib/format";
import { canWrite, type Agent, type AgentInvocation, type AgentTool, type AgentVersion, type Conversation, type KnowledgeCollection, type Workspace } from "@/lib/types";
import { IconChat, IconCopy, IconPlus, IconRefresh, IconSparkle, IconTrash } from "../icons";
import { Alert, ConfirmDialog, EmptyState, ErrorState, LoadingState, PageHeader, Tabs } from "../ui";
import { AgentBuilder } from "./AgentBuilder";
import { AgentAvatar, ms, RiskBadge, useAgents, useAgentTools, WorkspacePage } from "./shared";

type Tab = "configure" | "versions" | "activity";

/* ------------------------------------------------------------------ versions */

function Versions({ agent, tools, writable, onRestored }: { agent: Agent; tools: AgentTool[]; writable: boolean; onRestored: (a: Agent) => void }) {
  const [versions, setVersions] = useState<AgentVersion[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<number | null>(null);
  const [restoring, setRestoring] = useState<AgentVersion | null>(null);
  const risk = new Map(tools.map((t) => [t.name, t.risk]));

  const load = useCallback(async () => {
    setError(null);
    try {
      setVersions(await api<AgentVersion[]>(`/agents/${agent.id}/versions`));
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [agent.id]);
  useEffect(() => {
    load();
  }, [load, agent.current_version]);

  if (error) return <ErrorState title="Couldn't load the version history" message={error} onRetry={load} />;
  if (!versions) return <LoadingState label="Loading versions…" />;
  return (
    <>
      <ol className="divide-y divide-border rounded-xl border border-border">
        {versions.map((v) => {
          const current = v.version === agent.current_version;
          const expanded = open === v.version;
          const c = v.config;
          return (
            <li key={v.id} className="px-4 py-3">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-semibold">v{v.version}</span>
                {current ? <span className="badge badge-accent">Current</span> : null}
                <span className="text-xs text-muted" title={formatDateTime(v.created_at)}>
                  {relativeTime(v.created_at)}
                </span>
                <span className="min-w-0 flex-1 truncate text-sm text-muted">{v.note}</span>
                <button type="button" className="btn btn-ghost btn-sm" aria-expanded={expanded} onClick={() => setOpen(expanded ? null : v.version)}>
                  {expanded ? "Hide" : "View"}
                </button>
                {writable && !current ? (
                  <button type="button" className="btn btn-secondary btn-sm" onClick={() => setRestoring(v)}>
                    <IconRefresh size={14} /> Restore
                  </button>
                ) : null}
              </div>
              {expanded ? (
                <dl className="mt-3 grid gap-x-4 gap-y-2 text-sm sm:grid-cols-[9rem_minmax(0,1fr)]">
                  <dt className="text-muted">Description</dt>
                  <dd>{c.description || "—"}</dd>
                  <dt className="text-muted">Instructions</dt>
                  <dd>
                    <pre className="scroll-thin max-h-48 overflow-auto whitespace-pre-wrap rounded-lg bg-surface-2 p-2 font-mono text-xs">{c.instructions || "—"}</pre>
                  </dd>
                  <dt className="text-muted">Tools</dt>
                  <dd className="flex flex-wrap gap-1.5">
                    {c.tools?.length
                      ? c.tools.map((t) => (
                          <span key={t} className="inline-flex items-center gap-1">
                            <code className="font-mono text-xs">{t}</code>
                            <RiskBadge risk={risk.get(t)} />
                            {c.approval_tools?.includes(t) ? <span className="badge">asks first</span> : null}
                          </span>
                        ))
                      : "None"}
                  </dd>
                  <dt className="text-muted">Knowledge</dt>
                  <dd>{c.knowledge_collection_ids == null ? "All collections" : c.knowledge_collection_ids.length ? `${c.knowledge_collection_ids.length} selected` : "None"}</dd>
                  <dt className="text-muted">Model</dt>
                  <dd>
                    temperature {c.temperature}, up to {formatNumber(c.max_tokens)} tokens
                  </dd>
                </dl>
              ) : null}
            </li>
          );
        })}
      </ol>
      <ConfirmDialog
        open={restoring !== null}
        onClose={() => setRestoring(null)}
        title={`Restore version ${restoring?.version}?`}
        confirmLabel="Restore"
        onConfirm={async () => {
          if (!restoring) return;
          const a = await api<Agent>(`/agents/${agent.id}/rollback`, { body: { version: restoring.version } });
          onRestored(a);
        }}
      >
        Its configuration is saved as a new version (v{agent.current_version + 1}). The history is kept, so you can switch back later. Name, colour and the
        enabled switches are not part of a version and stay as they are.
      </ConfirmDialog>
    </>
  );
}

/* ------------------------------------------------------------------ activity */

function Activity({ agent }: { agent: Agent }) {
  const [rows, setRows] = useState<AgentInvocation[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(async () => {
    setError(null);
    try {
      setRows(await api<AgentInvocation[]>(`/agents/${agent.id}/invocations?limit=50`));
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [agent.id]);
  useEffect(() => {
    load();
  }, [load]);
  if (error) return <ErrorState title="Couldn't load the activity" message={error} onRetry={load} />;
  if (!rows) return <LoadingState label="Loading activity…" />;
  if (!rows.length)
    return (
      <EmptyState icon={<IconSparkle size={22} />} title="No activity yet">
        Runs appear here when someone chats with this agent or the supervisor delegates to it.
      </EmptyState>
    );
  return (
    <div className="scroll-thin overflow-x-auto rounded-xl border border-border">
      <table className="w-full min-w-[40rem] text-sm">
        <caption className="sr-only">Recent runs of {agent.name}</caption>
        <thead className="bg-surface-2 text-left text-xs text-muted">
          <tr>
            <th className="px-3 py-2 font-medium">When</th>
            <th className="px-3 py-2 font-medium">How</th>
            <th className="px-3 py-2 font-medium">Result</th>
            <th className="px-3 py-2 text-right font-medium">Latency</th>
            <th className="px-3 py-2 text-right font-medium">Tokens</th>
            <th className="px-3 py-2 font-medium">Version</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border">
          {rows.map((r) => (
            <tr key={r.id}>
              <td className="px-3 py-2 whitespace-nowrap" title={formatDateTime(r.created_at)}>
                {r.conversation_id ? <Link href={`/c/${r.conversation_id}`}>{relativeTime(r.created_at)}</Link> : relativeTime(r.created_at)}
              </td>
              <td className="px-3 py-2 capitalize">{r.mode}</td>
              <td className="px-3 py-2">
                <span className={`badge ${r.status === "succeeded" ? "badge-success" : r.status === "failed" ? "badge-danger" : ""}`}>{r.status}</span>
                {r.error ? <span className="ml-2 text-xs text-muted" title={r.error}>{r.error.slice(0, 80)}</span> : null}
              </td>
              <td className="px-3 py-2 text-right tabular-nums">{ms(r.latency_ms)}</td>
              <td className="px-3 py-2 text-right tabular-nums">{formatNumber(r.input_tokens + r.output_tokens)}</td>
              <td className="px-3 py-2">{r.agent_version ? `v${r.agent_version}` : "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/* ------------------------------------------------------------------ page */

function AgentsView({ ws }: { ws: Workspace }) {
  const writable = canWrite(ws.role);
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const selectedId = params.get("a");
  const creating = selectedId === "new";
  const app = useApp();
  const { agents, setAgents, error, reload } = useAgents(ws.id);
  const { tools, error: toolsError, reload: reloadTools } = useAgentTools();
  const [collections, setCollections] = useState<KnowledgeCollection[] | null>(null);
  const [tab, setTab] = useState<Tab>("configure");
  const [deleting, setDeleting] = useState<Agent | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [busy, setBusy] = useState<"clone" | "test" | null>(null);
  const detailRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    api<KnowledgeCollection[]>(`/workspaces/${ws.id}/knowledge`)
      .then(setCollections)
      .catch(() => setCollections([]));
  }, [ws.id]);

  const select = useCallback(
    (id: string | null, scroll = false) => {
      router.replace(id ? `${pathname}?a=${encodeURIComponent(id)}` : pathname, { scroll: false });
      setTab("configure");
      setActionError(null);
      if (scroll) requestAnimationFrame(() => detailRef.current?.scrollIntoView({ block: "start", behavior: "smooth" }));
    },
    [router, pathname],
  );

  const selected = agents?.find((a) => a.id === selectedId) ?? null;
  useEffect(() => {
    if (!agents || creating) return;
    if (agents.length && !selected) select(agents[0].id);
  }, [agents, selected, creating, select]);

  const upsert = (a: Agent) =>
    setAgents((list) => {
      const l = list ?? [];
      return l.some((x) => x.id === a.id) ? l.map((x) => (x.id === a.id ? { ...a, departments: a.departments.length ? a.departments : x.departments } : x)) : [...l, a].sort((x, y) => x.name.localeCompare(y.name));
    });

  const clone = async (a: Agent) => {
    setBusy("clone");
    setActionError(null);
    try {
      const c = await api<Agent>(`/agents/${a.id}/clone`, { body: {} });
      upsert(c);
      select(c.id, true);
    } catch (e) {
      setActionError(errorMessage(e));
    } finally {
      setBusy(null);
    }
  };

  const testChat = async (a: Agent) => {
    setBusy("test");
    setActionError(null);
    let conv: Conversation | null = null;
    try {
      conv = await api<Conversation>(`/workspaces/${ws.id}/conversations`, { body: { title: `Test: ${a.name}` } });
      await api(`/conversations/${conv.id}/agent`, { method: "PUT", body: { agent_id: a.id } });
      app.upsertConversation(conv);
      router.push(`/c/${conv.id}`);
    } catch (e) {
      if (conv) api(`/conversations/${conv.id}`, { method: "DELETE" }).catch(() => {});
      setActionError(errorMessage(e));
      setBusy(null);
    }
  };

  const newButton = writable ? (
    <button type="button" className="btn btn-primary" onClick={() => select("new", true)}>
      <IconPlus size={16} /> New agent
    </button>
  ) : null;

  return (
    <>
      <PageHeader
        title="Agents"
        description={
          writable
            ? "Custom agents with their own instructions, tools and knowledge. Chat with one directly, or let the supervisor delegate to it."
            : "Custom agents in this workspace. You have read-only access."
        }
        actions={newButton}
      />

      {error || toolsError ? (
        <ErrorState
          title="Couldn't load agents"
          message={error || toolsError || ""}
          onRetry={() => {
            reload();
            reloadTools();
          }}
          className="card"
        />
      ) : agents === null || tools === null ? (
        <div className="grid gap-5 lg:grid-cols-[17rem_minmax(0,1fr)]" role="status" aria-label="Loading agents">
          <div className="skeleton h-48" />
          <div className="skeleton h-96" />
        </div>
      ) : agents.length === 0 && !creating ? (
        <EmptyState className="card" icon={<IconSparkle size={22} />} title="No agents yet" action={newButton ?? undefined}>
          {writable
            ? "Create an agent for a recurring job: give it instructions, pick its tools and knowledge, and decide which tools need your approval."
            : "Nobody has created an agent in this workspace yet."}
        </EmptyState>
      ) : (
        <div className="grid items-start gap-5 lg:grid-cols-[17rem_minmax(0,1fr)]">
          <nav className="card p-2" aria-label="Agents">
            <ul className="space-y-0.5">
              {agents.map((a) => {
                const active = a.id === selectedId;
                return (
                  <li key={a.id}>
                    <button
                      type="button"
                      onClick={() => select(a.id, true)}
                      aria-current={active ? "true" : undefined}
                      className={`flex w-full cursor-pointer items-center gap-2.5 rounded-lg border-0 px-2.5 py-2 text-left text-sm ${
                        active ? "bg-accent-soft font-semibold text-accent-soft-fg" : "bg-transparent text-fg hover:bg-surface-2"
                      }`}
                    >
                      <AgentAvatar agent={a} size={28} />
                      <span className="min-w-0 flex-1">
                        <span className="block truncate">{a.name}</span>
                        <span className="block truncate text-xs font-normal text-muted">
                          {a.enabled ? (a.departments.find((d) => d.role === "lead") ? `Leads ${a.departments.find((d) => d.role === "lead")?.name}` : a.slug) : "Disabled"}
                        </span>
                      </span>
                    </button>
                  </li>
                );
              })}
              {creating ? (
                <li>
                  <span className="flex items-center gap-2.5 rounded-lg bg-accent-soft px-2.5 py-2 text-sm font-semibold text-accent-soft-fg">
                    <IconPlus size={16} /> New agent
                  </span>
                </li>
              ) : null}
            </ul>
          </nav>

          <div ref={detailRef} className="card min-w-0 scroll-mt-4 p-5">
            {creating ? (
              <>
                <h2 className="mb-4 text-lg font-semibold">New agent</h2>
                <AgentBuilder
                  workspaceId={ws.id}
                  agent={null}
                  tools={tools}
                  collections={collections}
                  writable={writable}
                  onSaved={(a) => {
                    upsert(a);
                    select(a.id);
                  }}
                  onCancel={() => select(agents[0]?.id ?? null)}
                />
              </>
            ) : selected ? (
              <>
                <div className="mb-4 flex flex-wrap items-start gap-3">
                  <AgentAvatar agent={selected} size={44} />
                  <div className="min-w-0 flex-1">
                    <h2 className="flex flex-wrap items-center gap-2 text-lg font-semibold">
                      {selected.name}
                      {selected.enabled ? null : <span className="badge">Disabled</span>}
                      {selected.delegable ? null : <span className="badge">Not delegable</span>}
                    </h2>
                    <p className="text-sm text-muted">{selected.config.description || "No description."}</p>
                    {selected.departments.length ? (
                      <p className="mt-1 text-xs text-muted">
                        {selected.departments.map((d) => `${d.role === "lead" ? "Leads" : "Member of"} ${d.name}`).join(" · ")}
                      </p>
                    ) : null}
                  </div>
                  <div className="flex flex-wrap gap-2">
                    {writable ? (
                      <>
                        <button type="button" className="btn btn-primary btn-sm" onClick={() => testChat(selected)} disabled={busy !== null || !selected.enabled} title={selected.enabled ? undefined : "Enable the agent to chat with it"}>
                          {busy === "test" ? <span className="spinner" aria-hidden="true" /> : <IconChat size={14} />} Test in chat
                        </button>
                        <button type="button" className="btn btn-secondary btn-sm" onClick={() => clone(selected)} disabled={busy !== null}>
                          {busy === "clone" ? <span className="spinner" aria-hidden="true" /> : <IconCopy size={14} />} Clone
                        </button>
                        <button type="button" className="btn btn-ghost btn-sm" onClick={() => setDeleting(selected)} disabled={busy !== null} aria-label={`Delete ${selected.name}`}>
                          <IconTrash size={14} /> Delete
                        </button>
                      </>
                    ) : null}
                  </div>
                </div>
                {actionError ? (
                  <Alert kind="danger" className="mb-4">
                    {actionError}
                  </Alert>
                ) : null}
                <Tabs
                  idBase="agent"
                  label="Agent sections"
                  value={tab}
                  onChange={setTab}
                  tabs={[
                    { value: "configure", label: "Configure" },
                    { value: "versions", label: `Versions (${selected.current_version})` },
                    { value: "activity", label: "Activity" },
                  ]}
                />
                <div role="tabpanel" id="agent-panel" aria-labelledby={`agent-tab-${tab}`} className="pt-5">
                  {tab === "configure" ? (
                    <AgentBuilder workspaceId={ws.id} agent={selected} tools={tools} collections={collections} writable={writable} onSaved={upsert} />
                  ) : tab === "versions" ? (
                    <Versions agent={selected} tools={tools} writable={writable} onRestored={upsert} />
                  ) : (
                    <Activity agent={selected} />
                  )}
                </div>
              </>
            ) : (
              <div className="skeleton h-96" />
            )}
          </div>
        </div>
      )}

      <ConfirmDialog
        open={deleting !== null}
        onClose={() => setDeleting(null)}
        danger
        title="Delete agent?"
        confirmLabel="Delete agent"
        onConfirm={async () => {
          if (!deleting) return;
          await api(`/agents/${deleting.id}`, { method: "DELETE" });
          const gone = deleting.id;
          setAgents((l) => l?.filter((a) => a.id !== gone) ?? null);
          if (gone === selectedId) select(null);
        }}
      >
        <span className="font-semibold text-fg">{deleting?.name}</span> its version history and its activity records will be deleted. Conversations that use it go back to the
        default assistant; past messages stay. An agent that leads a department must be replaced as lead first.
      </ConfirmDialog>
    </>
  );
}

export function AgentsPage({ workspaceId }: { workspaceId: string }) {
  return (
    <WorkspacePage workspaceId={workspaceId} title="Agents" icon={<IconSparkle size={22} />}>
      {(ws) => <AgentsView key={ws.id} ws={ws} />}
    </WorkspacePage>
  );
}
