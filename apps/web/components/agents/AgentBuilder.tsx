// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useEffect, useId, useMemo, useRef, useState, type FormEvent } from "react";
import { api, errorMessage } from "@/lib/api";
import { useWorkspaceModels } from "@/lib/byok";
import { useJobStream } from "@/lib/jobs";
import type { Agent, AgentConfig, AgentDraft, AgentTool, Job, KnowledgeCollection } from "@/lib/types";
import { IconSparkle } from "../icons";
import { WorkspaceModelSelect } from "../byok/shared";
import { Alert, Field, ProgressBar, SubmitButton } from "../ui";
import { AGENT_COLORS, AgentAvatar, RISK, RiskBadge, Toggle } from "./shared";

type KnowledgeMode = "all" | "selected" | "none";

type FormState = {
  name: string;
  slug: string;
  avatar: string;
  color: string;
  enabled: boolean;
  delegable: boolean;
  description: string;
  instructions: string;
  tools: string[];
  approval: string[];
  knowledgeMode: KnowledgeMode;
  collections: string[];
  temperature: number;
  maxTokens: number;
  /** An external model id, or "" for the local model. */
  modelId: string;
  note: string;
};

function fromAgent(a: Agent | null): FormState {
  const c: Partial<AgentConfig> = a?.config ?? {};
  const ids = c.knowledge_collection_ids;
  return {
    name: a?.name ?? "",
    slug: a?.slug ?? "",
    avatar: a?.avatar ?? "",
    color: a?.color ?? AGENT_COLORS[0],
    enabled: a?.enabled ?? true,
    delegable: a?.delegable ?? true,
    description: c.description ?? "",
    instructions: c.instructions ?? "",
    tools: c.tools ?? [],
    approval: c.approval_tools ?? [],
    knowledgeMode: ids === null || ids === undefined ? "all" : ids.length ? "selected" : "none",
    collections: ids ?? [],
    temperature: c.temperature ?? 0.4,
    maxTokens: c.max_tokens ?? 2048,
    modelId: c.model_id ?? "",
    note: "",
  };
}

function configOf(f: FormState): AgentConfig {
  return {
    description: f.description.trim(),
    instructions: f.instructions.trim(),
    tools: f.tools,
    approval_tools: f.approval.filter((t) => f.tools.includes(t)),
    knowledge_collection_ids: f.knowledgeMode === "all" ? null : f.knowledgeMode === "none" ? [] : f.collections,
    temperature: f.temperature,
    max_tokens: f.maxTokens,
    model_id: f.modelId || null,
  };
}

/* ------------------------------------------------------------------ draft from a description */

function DraftHelper({ workspaceId, onDraft }: { workspaceId: string; onDraft: (d: AgentDraft) => void }) {
  const [text, setText] = useState("");
  const [jobId, setJobId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const job = useJobStream(jobId, (j: Job | null) => {
    setJobId(null);
    setBusy(false);
    if (!j) setError("The drafting job disappeared. Try again.");
    else if (j.status !== "succeeded") setError(j.error || "The model could not draft an agent. Try rephrasing the description.");
    else {
      const d = (j.output as { draft?: AgentDraft } | null)?.draft;
      if (d) onDraft(d);
      else setError("The draft came back empty. Try again.");
    }
  });
  const start = async () => {
    setError(null);
    setBusy(true);
    try {
      const j = await api<Job>(`/workspaces/${workspaceId}/agents/draft`, { body: { description: text.trim() } });
      setJobId(j.id);
    } catch (e) {
      setBusy(false);
      setError(errorMessage(e));
    }
  };
  return (
    <div className="rounded-xl border border-dashed border-border-strong p-4">
      <label htmlFor="agent-draft" className="flex items-center gap-2 text-sm font-semibold">
        <IconSparkle size={16} className="text-accent" /> Draft from a description
      </label>
      <p className="mt-1 text-xs text-muted">Describe the job in plain words. The local model fills in the form below; nothing is saved until you do.</p>
      <textarea
        id="agent-draft"
        className="textarea mt-2 min-h-20"
        value={text}
        maxLength={4000}
        disabled={busy}
        onChange={(e) => setText(e.target.value)}
        placeholder="e.g. Watches the web for news about solar energy and writes a short weekly summary with sources."
      />
      {busy ? (
        <div className="mt-2">
          <ProgressBar value={job ? job.progress : null} label="Drafting the agent" />
          <p className="mt-1 text-xs text-muted" role="status">
            {job?.output?.note || (job?.status === "queued" ? "Waiting for a free worker…" : "Drafting…")}
          </p>
        </div>
      ) : null}
      {error ? (
        <Alert kind="danger" className="mt-2">
          {error}
        </Alert>
      ) : null}
      <div className="mt-2 flex justify-end">
        <button type="button" className="btn btn-secondary btn-sm" onClick={start} disabled={busy || text.trim().length < 10}>
          {busy ? <span className="spinner" aria-hidden="true" /> : <IconSparkle size={14} />} Draft it
        </button>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ builder */

export function AgentBuilder({ workspaceId, agent, tools, collections, writable, onSaved, onCancel }: {
  workspaceId: string;
  /** null: create a new agent. */
  agent: Agent | null;
  tools: AgentTool[];
  collections: KnowledgeCollection[] | null;
  writable: boolean;
  onSaved: (a: Agent) => void;
  onCancel?: () => void;
}) {
  const uid = useId().replace(/[^a-zA-Z0-9_-]/g, "");
  const [f, setF] = useState<FormState>(() => fromAgent(agent));
  const models = useWorkspaceModels(workspaceId);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const savedKey = useRef<string | null>(null);
  const stamp = (a: Agent | null) => (a ? `${a.id}:${a.current_version}:${a.updated_at}` : null);

  // Follow the agent when it changes (another tab, a rollback); keep "Saved." when the change is our own save.
  useEffect(() => {
    setF(fromAgent(agent));
    setError(null);
    if (stamp(agent) !== savedKey.current) setSaved(false);
  }, [agent]);

  const set = <K extends keyof FormState>(k: K, v: FormState[K]) => {
    setSaved(false);
    setF((s) => ({ ...s, [k]: v }));
  };
  const byName = useMemo(() => new Map(tools.map((t) => [t.name, t])), [tools]);

  const toggleTool = (t: AgentTool, on: boolean) => {
    setSaved(false);
    setF((s) => ({
      ...s,
      tools: on ? tools.filter((x) => x.name === t.name || s.tools.includes(x.name)).map((x) => x.name) : s.tools.filter((n) => n !== t.name),
      approval: on ? (t.default_requires_approval && !s.approval.includes(t.name) ? [...s.approval, t.name] : s.approval) : s.approval.filter((n) => n !== t.name),
    }));
  };
  const toggleApproval = (name: string, on: boolean) =>
    set("approval", on ? [...f.approval.filter((n) => n !== name), name] : f.approval.filter((n) => n !== name));
  const toggleCollection = (id: string, on: boolean) =>
    set("collections", on ? [...f.collections.filter((x) => x !== id), id] : f.collections.filter((x) => x !== id));

  const applyDraft = (d: AgentDraft) => {
    setSaved(false);
    setF((s) => ({
      ...s,
      name: s.name.trim() ? s.name : d.name,
      description: d.description,
      instructions: d.instructions,
      tools: d.tools.filter((n) => byName.has(n)),
      approval: d.approval_tools.filter((n) => byName.has(n)),
      temperature: d.temperature,
    }));
  };

  const unapprovedHigh = f.tools.filter((n) => byName.get(n)?.risk === "high" && !f.approval.includes(n));
  const knowledgeOn = f.tools.includes("search_knowledge");

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!writable || !f.name.trim()) return;
    if (f.knowledgeMode === "selected" && f.collections.length === 0) {
      setError("Pick at least one knowledge collection, or choose “None”.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const common = { name: f.name.trim(), avatar: f.avatar.trim(), color: f.color, enabled: f.enabled, delegable: f.delegable, config: configOf(f), note: f.note.trim() };
      const a = agent
        ? await api<Agent>(`/agents/${agent.id}`, { method: "PATCH", body: common })
        : await api<Agent>(`/workspaces/${workspaceId}/agents`, { body: { ...common, slug: f.slug.trim() || undefined } });
      savedKey.current = stamp(a);
      setSaved(true);
      onSaved(a);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const id = (s: string) => `${uid}-${s}`;
  const ro = !writable || busy;

  return (
    <form onSubmit={submit} className="flex flex-col gap-5" aria-label={agent ? `Configure ${agent.name}` : "New agent"}>
      {!agent && writable ? <DraftHelper workspaceId={workspaceId} onDraft={applyDraft} /> : null}

      <fieldset className="grid gap-4 sm:grid-cols-[minmax(0,1fr)_auto]" disabled={ro}>
        <legend className="sr-only">Identity</legend>
        <Field label="Name" htmlFor={id("name")}>
          <input id={id("name")} className="input" value={f.name} maxLength={120} required onChange={(e) => set("name", e.target.value)} placeholder="e.g. Release notes writer" />
        </Field>
        <div className="flex items-end gap-3">
          <AgentAvatar agent={{ name: f.name || "?", avatar: f.avatar, color: f.color }} size={40} />
          <Field label="Emoji" htmlFor={id("avatar")} className="w-20">
            <input id={id("avatar")} className="input" value={f.avatar} maxLength={4} onChange={(e) => set("avatar", e.target.value)} placeholder="🤖" />
          </Field>
        </div>
        {!agent ? (
          <Field label="Handle (optional)" htmlFor={id("slug")} hint="What the supervisor calls it. Lowercase letters, digits and dashes; made from the name if empty." className="sm:col-span-2">
            <input id={id("slug")} className="input font-mono" value={f.slug} maxLength={60} onChange={(e) => set("slug", e.target.value.toLowerCase())} placeholder="release-notes" pattern="[a-z0-9][a-z0-9_-]{0,59}" />
          </Field>
        ) : (
          <p className="text-xs text-muted sm:col-span-2">
            Handle: <code className="font-mono">{agent.slug}</code> · version {agent.current_version}
          </p>
        )}
        <div className="sm:col-span-2">
          <span className="label" id={id("color-label")}>
            Colour
          </span>
          <div className="flex flex-wrap gap-2" role="radiogroup" aria-labelledby={id("color-label")}>
            {AGENT_COLORS.map((c) => (
              <button
                key={c}
                type="button"
                role="radio"
                aria-checked={f.color === c}
                aria-label={c}
                onClick={() => set("color", c)}
                className={`h-7 w-7 rounded-full border-2 ${f.color === c ? "border-fg" : "border-transparent"}`}
                style={{ background: c }}
              />
            ))}
          </div>
        </div>
        <Field label="Description" htmlFor={id("desc")} hint="One or two sentences. The supervisor reads this to decide when to delegate." className="sm:col-span-2">
          <textarea id={id("desc")} className="textarea min-h-16" value={f.description} maxLength={2000} onChange={(e) => set("description", e.target.value)} />
        </Field>
        <Field label="Instructions" htmlFor={id("instr")} hint="How the agent should work: tone, steps, what to check, what to avoid." className="sm:col-span-2">
          <textarea id={id("instr")} className="textarea min-h-40 font-mono text-[0.8125rem]" value={f.instructions} maxLength={20000} onChange={(e) => set("instructions", e.target.value)} />
        </Field>
      </fieldset>

      <fieldset disabled={ro}>
        <legend className="text-sm font-semibold">Tools</legend>
        <p className="mt-0.5 text-xs text-muted">Only the tools you tick are visible to the agent. Calls to tools marked “Ask first” pause the answer until someone in the chat approves them.</p>
        <ul className="mt-2 divide-y divide-border rounded-xl border border-border">
          {tools.map((t) => {
            const on = f.tools.includes(t.name);
            return (
              <li key={t.name} className="flex flex-col gap-2 px-3 py-2.5 sm:flex-row sm:items-center">
                <label htmlFor={id(`tool-${t.name}`)} className="flex min-w-0 flex-1 cursor-pointer items-start gap-3">
                  <input id={id(`tool-${t.name}`)} type="checkbox" className="mt-0.5 h-4 w-4 shrink-0 accent-[var(--accent)]" checked={on} onChange={(e) => toggleTool(t, e.target.checked)} />
                  <span className="min-w-0">
                    <span className="flex flex-wrap items-center gap-2 text-sm font-medium">
                      {t.title} <code className="font-mono text-xs text-subtle">{t.name}</code> <RiskBadge risk={t.risk} />
                    </span>
                    <span className="block text-xs text-muted">{t.description}</span>
                  </span>
                </label>
                <label htmlFor={id(`appr-${t.name}`)} className={`flex shrink-0 items-center gap-2 pl-7 text-xs sm:pl-0 ${on ? "cursor-pointer" : "opacity-50"}`}>
                  <input id={id(`appr-${t.name}`)} type="checkbox" className="h-4 w-4 accent-[var(--accent)]" checked={on && f.approval.includes(t.name)} disabled={!on} onChange={(e) => toggleApproval(t.name, e.target.checked)} />
                  Ask first
                </label>
              </li>
            );
          })}
        </ul>
        {unapprovedHigh.length ? (
          <Alert kind="warning" className="mt-2">
            {unapprovedHigh.join(", ")} {unapprovedHigh.length === 1 ? "is" : "are"} high risk and will run without asking. {RISK.high.hint}
          </Alert>
        ) : null}
      </fieldset>

      <fieldset disabled={ro}>
        <legend className="text-sm font-semibold">Knowledge</legend>
        <p className="mt-0.5 text-xs text-muted">
          Which collections the agent may search{knowledgeOn ? "" : " (give it the Knowledge search tool to use them)"}.
        </p>
        <div className="mt-2 flex flex-wrap gap-4" role="radiogroup" aria-label="Knowledge access">
          {(["all", "selected", "none"] as const).map((m) => (
            <label key={m} className="flex cursor-pointer items-center gap-2 text-sm">
              <input type="radio" name={id("kmode")} className="h-4 w-4 accent-[var(--accent)]" checked={f.knowledgeMode === m} onChange={() => set("knowledgeMode", m)} />
              {m === "all" ? "All collections" : m === "selected" ? "Only selected" : "None"}
            </label>
          ))}
        </div>
        {f.knowledgeMode === "selected" ? (
          collections === null ? (
            <div className="skeleton mt-2 h-16" />
          ) : collections.length === 0 ? (
            <p className="mt-2 text-sm text-muted">This workspace has no knowledge collections yet.</p>
          ) : (
            <ul className="mt-2 grid gap-1.5 sm:grid-cols-2">
              {collections.map((c) => (
                <li key={c.id}>
                  <label className="flex cursor-pointer items-center gap-2 rounded-lg border border-border px-3 py-2 text-sm hover:bg-surface-2">
                    <input type="checkbox" className="h-4 w-4 accent-[var(--accent)]" checked={f.collections.includes(c.id)} onChange={(e) => toggleCollection(c.id, e.target.checked)} />
                    <span className="truncate">{c.name}</span>
                  </label>
                </li>
              ))}
            </ul>
          )
        ) : null}
      </fieldset>

      <fieldset className="grid gap-4 sm:grid-cols-2" disabled={ro}>
        <legend className="mb-2 text-sm font-semibold">Model settings</legend>
        {models.data?.models.length || f.modelId ? (
          <Field label="Model" htmlFor={id("model")} hint="The local model keeps everything on this server. External models are configured under AI providers." className="sm:col-span-2">
            <WorkspaceModelSelect id={id("model")} value={f.modelId} onChange={(v) => set("modelId", v)} models={models.data} />
          </Field>
        ) : null}
        <Field label={`Temperature: ${f.temperature.toFixed(2)}`} htmlFor={id("temp")} hint="Lower is more focused and repeatable; higher is more varied.">
          <input id={id("temp")} type="range" min={0} max={1.5} step={0.05} className="w-full accent-[var(--accent)]" value={f.temperature} onChange={(e) => set("temperature", Number(e.target.value))} />
        </Field>
        <Field label="Max answer length (tokens)" htmlFor={id("maxtok")} hint="The server may cap this lower.">
          <input id={id("maxtok")} type="number" min={64} max={16384} step={64} className="input" value={f.maxTokens} onChange={(e) => set("maxTokens", Math.max(64, Math.min(16384, Number(e.target.value) || 64)))} />
        </Field>
        <Toggle id={id("enabled")} checked={f.enabled} onChange={(v) => set("enabled", v)} label="Enabled" hint="Disabled agents can't be chatted with or delegated to." />
        <Toggle id={id("delegable")} checked={f.delegable} onChange={(v) => set("delegable", v)} label="Supervisor may delegate to it" hint="Lists it in the supervisor's delegate tool." />
      </fieldset>

      {writable ? (
        <div className="flex flex-col gap-3 border-t border-border pt-4">
          {agent ? (
            <Field label="Version note (optional)" htmlFor={id("note")} hint="Changes to the configuration are saved as a new version.">
              <input id={id("note")} className="input" value={f.note} maxLength={300} disabled={busy} onChange={(e) => set("note", e.target.value)} placeholder="e.g. Ask before HTTP calls" />
            </Field>
          ) : null}
          {error ? <Alert kind="danger">{error}</Alert> : null}
          {saved ? <Alert kind="success">Saved.</Alert> : null}
          <div className="flex flex-wrap justify-end gap-2">
            {onCancel ? (
              <button type="button" className="btn btn-secondary" onClick={onCancel} disabled={busy}>
                Cancel
              </button>
            ) : null}
            <SubmitButton busy={busy} disabled={!f.name.trim()}>
              {agent ? "Save changes" : "Create agent"}
            </SubmitButton>
          </div>
        </div>
      ) : (
        <Alert kind="info">You have read-only access to this workspace.</Alert>
      )}
    </form>
  );
}
