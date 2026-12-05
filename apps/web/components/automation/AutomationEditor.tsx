// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { ReactFlowProvider, useEdgesState, useNodesState, useReactFlow } from "@xyflow/react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { api, ApiError, errorMessage } from "@/lib/api";
import { useApp, useRouteWorkspace } from "@/lib/app-context";
import {
  isActiveRun,
  isTrigger,
  loadCatalogue,
  useRunStream,
  type Automation,
  type AutomationRun,
  type Catalogue,
  type Graph,
  type NodeTypeSpec,
  type Problem,
  type StepStatus,
} from "@/lib/automation";
import { canManage, canWrite, type Workspace } from "@/lib/types";
import { TopBar } from "../AppShell";
import { IconArrowLeft, IconPlus } from "../icons";
import { Alert, ConfirmDialog, Dialog, ErrorState, Field, LoadingState, SubmitButton, Tabs } from "../ui";
import { WorkspaceMissing } from "./AutomationsPage";
import { ProblemsList, TriggersPanel, VersionsPanel } from "./EditorPanels";
import { FlowCanvas, flowEdge, makeNode, Palette, toFlow, toGraph, type FlowEdge, type FlowNode } from "./FlowCanvas";
import { IconBolt, IconPlay, IconSave } from "./icons";
import { localProblems, NodeConfig, type FieldProblem } from "./NodeConfig";
import { RunCanvas, RunDetailView, RunHistory } from "./RunPanel";
import { Switch, WebhookDialog } from "./shared";

type PanelTab = "config" | "triggers" | "runs" | "versions";

function snapshot(name: string, description: string, graph: Graph): string {
  return JSON.stringify({ name, description, graph });
}

/* ------------------------------------------------------------------ run dialog */

function RunDialog({ mode, graph, dirty, onClose, onRun }: {
  mode: "test" | "run" | null;
  graph: Graph;
  dirty: boolean;
  onClose: () => void;
  onRun: (test: boolean, input: Record<string, unknown>) => Promise<void>;
}) {
  const [text, setText] = useState("{}");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!mode) return;
    const manual = graph.nodes.find((n) => n.type === "trigger.manual");
    const sample = manual?.config?.sample_input;
    setText(JSON.stringify(sample && typeof sample === "object" ? sample : {}, null, 2));
    setError(null);
    setBusy(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mode]);

  let parseError: string | null = null;
  let parsed: Record<string, unknown> = {};
  try {
    const v = JSON.parse(text || "{}");
    if (!v || typeof v !== "object" || Array.isArray(v)) parseError = "The input must be a JSON object.";
    else parsed = v as Record<string, unknown>;
  } catch (e) {
    parseError = `Not valid JSON: ${e instanceof Error ? e.message : "parse error"}`;
  }

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (parseError || !mode) return;
    setBusy(true);
    setError(null);
    try {
      await onRun(mode === "test", parsed);
      onClose();
    } catch (err) {
      setError(errorMessage(err));
      setBusy(false);
    }
  };

  return (
    <Dialog
      open={mode !== null}
      onClose={() => !busy && onClose()}
      title={mode === "test" ? "Test run" : "Run now"}
      description={
        mode === "test"
          ? "Runs the saved workflow once and shows each step live. Test runs do real work: emails are sent and requests are made."
          : "Starts the saved workflow now, as you."
      }
    >
      <form onSubmit={submit} className="flex flex-col gap-4 pb-1">
        {error ? <Alert kind="danger">{error}</Alert> : null}
        {dirty ? <Alert kind="info">Your unsaved changes will be saved first.</Alert> : null}
        <Field label="Input (JSON)" htmlFor="run-input" error={parseError} hint="Available to the steps as {{ trigger.input }} (and {{ trigger.body }}, to try webhook workflows).">
          <textarea
            id="run-input"
            className="textarea font-mono text-xs"
            rows={8}
            value={text}
            spellCheck={false}
            onChange={(e) => setText(e.target.value)}
            aria-invalid={!!parseError}
          />
        </Field>
        <div className="flex justify-end gap-2">
          <button type="button" className="btn btn-secondary" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <SubmitButton busy={busy} disabled={!!parseError}>
            {mode === "test" ? "Start test run" : "Run now"}
          </SubmitButton>
        </div>
      </form>
    </Dialog>
  );
}

/* ------------------------------------------------------------------ editor */

function Editor({ ws, automationId }: { ws: Workspace; automationId: string }) {
  const writable = canWrite(ws.role);
  const isAdmin = useApp().me.user.is_superadmin;
  const manage = canManage(ws.role) || isAdmin;
  const readOnly = !writable;
  const router = useRouter();
  const params = useSearchParams();
  const { fitView } = useReactFlow();

  const [automation, setAutomation] = useState<Automation | null>(null);
  const [catalogue, setCatalogue] = useState<Catalogue | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [nodes, setNodes, onNodesChange] = useNodesState<FlowNode>([]);
  const [edges, setEdges, onEdgesChange] = useEdgesState<FlowEdge>([]);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [baseline, setBaseline] = useState("");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [panel, setPanel] = useState<PanelTab>("config");
  const [serverProblems, setServerProblems] = useState<Problem[]>([]);
  const [validating, setValidating] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [pendingNote, setPendingNote] = useState("");
  const [runId, setRunId] = useState<string | null>(params.get("run"));
  const [focusStep, setFocusStep] = useState<string | null>(null);
  const [historyKey, setHistoryKey] = useState(0);
  const [versionsKey, setVersionsKey] = useState(0);
  const [runDialog, setRunDialog] = useState<"test" | "run" | null>(null);
  const [webhookUrl, setWebhookUrl] = useState<string | null>(null);
  const [enabling, setEnabling] = useState(false);
  const [leaving, setLeaving] = useState(false);
  const [restoring, setRestoring] = useState<{ version: number; graph: Graph } | null>(null);
  const [addOpen, setAddOpen] = useState(false);
  const validateSeq = useRef(0);

  const specs = useMemo(() => new Map((catalogue?.node_types ?? []).map((s) => [s.type, s] as [string, NodeTypeSpec])), [catalogue]);
  const loaded = automation !== null && catalogue !== null;

  /* -------------------------------------------------------------- load */

  const load = useCallback(async () => {
    setLoadError(null);
    try {
      const [a, cat] = await Promise.all([api<Automation>(`/automations/${automationId}`), loadCatalogue()]);
      const sp = new Map(cat.node_types.map((s) => [s.type, s] as [string, NodeTypeSpec]));
      const flow = toFlow(a.graph ?? { nodes: [], edges: [] }, sp);
      setNodes(flow.nodes);
      setEdges(flow.edges);
      setName(a.name);
      setDescription(a.description ?? "");
      setBaseline(snapshot(a.name, a.description ?? "", toGraph(flow.nodes, flow.edges)));
      setServerProblems(a.problems ?? []);
      setCatalogue(cat);
      setAutomation(a);
    } catch (e) {
      setLoadError(e instanceof ApiError && e.status === 404 ? "This automation doesn't exist, or you don't have access to it." : errorMessage(e));
    }
  }, [automationId, setNodes, setEdges]);

  useEffect(() => {
    load();
  }, [load]);

  const refreshMeta = useCallback(async () => {
    try {
      const a = await api<Automation>(`/automations/${automationId}`);
      setAutomation(a);
    } catch {
      /* keep what we have */
    }
  }, [automationId]);

  /* -------------------------------------------------------------- derived */

  const graph = useMemo(() => toGraph(nodes, edges), [nodes, edges]);
  const graphJson = useMemo(() => JSON.stringify(graph), [graph]);
  const current = useMemo(() => snapshot(name, description, graph), [name, description, graph]);
  const dirty = loaded && !readOnly && current !== baseline;
  const localProbs = useMemo(() => (catalogue ? localProblems(graph, specs) : []), [graph, specs, catalogue]);
  const labels = useMemo(() => new Map(graph.nodes.map((n) => [n.id, n.label?.trim() || specs.get(n.type)?.label || n.type])), [graph, specs]);

  const problemsById = useMemo(() => {
    const keys = new Map<string, Set<string>>();
    for (const p of [...localProbs, ...serverProblems]) {
      if (!p.node_id) continue;
      const s = keys.get(p.node_id) ?? new Set<string>();
      s.add(p.field ?? p.message);
      keys.set(p.node_id, s);
    }
    return new Map([...keys].map(([k, s]) => [k, s.size]));
  }, [localProbs, serverProblems]);
  const problemCount = serverProblems.length + localProbs.filter((p) => !serverProblems.some((s) => s.node_id === p.node_id && s.field === p.field)).length;

  // Server validation, debounced, whenever the graph changes.
  const validateNow = useCallback(async (g: Graph) => {
    const seq = ++validateSeq.current;
    setValidating(true);
    try {
      const res = await api<{ ok: boolean; problems: Problem[] }>("/automation/validate", { body: { graph: g } });
      if (seq === validateSeq.current) setServerProblems(res.problems);
    } catch {
      /* validation is advisory; saving reports real errors */
    } finally {
      if (seq === validateSeq.current) setValidating(false);
    }
  }, []);
  useEffect(() => {
    if (!loaded) return;
    const t = setTimeout(() => validateNow(JSON.parse(graphJson) as Graph), 700);
    return () => clearTimeout(t);
  }, [graphJson, loaded, validateNow]);

  // Warn before closing the tab with unsaved changes.
  useEffect(() => {
    if (!dirty) return;
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      e.preventDefault();
    };
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => window.removeEventListener("beforeunload", onBeforeUnload);
  }, [dirty]);

  /* -------------------------------------------------------------- runs */

  const { detail, error: runError } = useRunStream(runId);
  const statusById = useMemo(
    () => (detail ? new Map(detail.steps.map((s) => [s.node_id, s.status] as [string, StepStatus])) : new Map<string, StepStatus>()),
    [detail],
  );
  const runActive = detail ? isActiveRun(detail.run.status) : false;
  const runStatus = detail?.run.status;
  useEffect(() => {
    if (runStatus && !isActiveRun(runStatus)) setHistoryKey((k) => k + 1);
  }, [runStatus]);
  const runLabels = useMemo(
    () => new Map((detail?.graph?.nodes ?? graph.nodes).map((n) => [n.id, n.label?.trim() || specs.get(n.type)?.label || n.type])),
    [detail?.graph, graph.nodes, specs],
  );

  const openRun = (id: string | null) => {
    setRunId(id);
    setFocusStep(null);
    if (id) setPanel("runs");
  };

  /* -------------------------------------------------------------- actions */

  const save = useCallback(async (): Promise<boolean> => {
    if (readOnly || !automation) return false;
    setSaving(true);
    setSaveError(null);
    const g = graph;
    const n = name.trim() || automation.name;
    try {
      const a = await api<Automation>(`/automations/${automation.id}`, {
        method: "PUT",
        body: { name: n, description: description.trim(), graph: g, note: pendingNote },
      });
      setAutomation((prev) => ({ ...(prev ?? a), ...a }));
      setName(n);
      setDescription(description.trim());
      setBaseline(snapshot(n, description.trim(), g));
      setPendingNote("");
      if (a.problems) setServerProblems(a.problems);
      setVersionsKey((k) => k + 1);
      refreshMeta();
      return true;
    } catch (e) {
      setSaveError(errorMessage(e));
      if (e instanceof ApiError && e.code === "invalid_graph") validateNow(g);
      return false;
    } finally {
      setSaving(false);
    }
  }, [readOnly, automation, graph, name, description, pendingNote, refreshMeta, validateNow]);

  // Ctrl/Cmd+S saves.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
        e.preventDefault();
        if (dirty && !saving) save();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [dirty, saving, save]);

  const startRun = async (test: boolean, input: Record<string, unknown>) => {
    if (!automation) return;
    if (dirty && !(await save())) throw new Error("Your changes couldn't be saved, so the run was not started. See the message above the canvas.");
    const run = await api<AutomationRun>(`/automations/${automation.id}/runs`, { body: { input, test } });
    openRun(run.id);
    setHistoryKey((k) => k + 1);
  };

  const toggleEnabled = async (enabled: boolean) => {
    if (!automation) return;
    if (enabled && dirty && !(await save())) return;
    setEnabling(true);
    setSaveError(null);
    try {
      const a = await api<Automation>(`/automations/${automation.id}/enabled`, { body: { enabled } });
      const { webhook_url, webhook_token: _token, ...rest } = a;
      void _token;
      setAutomation((prev) => ({ ...(prev ?? rest), ...rest }));
      if (webhook_url) setWebhookUrl(webhook_url);
      refreshMeta();
    } catch (e) {
      setSaveError(errorMessage(e));
      if (e instanceof ApiError && e.code === "invalid_graph") setPanel("config");
    } finally {
      setEnabling(false);
    }
  };

  /* -------------------------------------------------------------- graph editing */

  const selectNode = useCallback(
    (id: string | null, focus = false) => {
      setSelectedId(id);
      setNodes((ns) => ns.map((n) => (n.selected === (n.id === id) ? n : { ...n, selected: n.id === id })));
      if (id) {
        setPanel("config");
        if (focus) requestAnimationFrame(() => fitView({ nodes: [{ id }], maxZoom: 1.2, duration: 300 }));
      }
    },
    [setNodes, fitView],
  );

  const addNode = (type: string) => {
    const spec = specs.get(type);
    if (!spec || readOnly) return;
    const sel = nodes.find((n) => n.id === selectedId);
    const lowest = nodes.reduce((m, n) => Math.max(m, n.position.y), -140);
    const pos = sel ? { x: sel.position.x, y: sel.position.y + 140 } : { x: nodes[0]?.position.x ?? 0, y: lowest + 140 };
    const node = makeNode(spec, new Set(nodes.map((n) => n.id)), pos);
    setNodes((ns) => [...ns.map((n) => (n.selected ? { ...n, selected: false } : n)), node]);
    if (sel && !isTrigger(type)) {
      const selSpec = specs.get(sel.data.node.type);
      const branch = selSpec?.branches[0] ?? null;
      setEdges((es) => [
        ...es,
        flowEdge({ id: `${sel.id}-${node.id}${branch ? `-${branch}` : ""}`, source: sel.id, target: node.id, branch }, sel.data.node.type),
      ]);
    }
    setSelectedId(node.id);
    setPanel("config");
    setAddOpen(false);
  };

  const updateNode = (id: string, fn: (n: FlowNode["data"]["node"]) => FlowNode["data"]["node"]) =>
    setNodes((ns) => ns.map((n) => (n.id === id ? { ...n, data: { ...n.data, node: fn(n.data.node) } } : n)));

  const renameNode = (oldId: string, newId: string): string | null => {
    if (nodes.some((n) => n.id === newId)) return "Another step already uses this id.";
    setNodes((ns) => ns.map((n) => (n.id === oldId ? { ...n, id: newId, data: { ...n.data, node: { ...n.data.node, id: newId } } } : n)));
    setEdges((es) =>
      es.map((e) => (e.source === oldId || e.target === oldId ? { ...e, source: e.source === oldId ? newId : e.source, target: e.target === oldId ? newId : e.target } : e)),
    );
    setSelectedId(newId);
    return null;
  };

  const deleteNode = (id: string) => {
    setNodes((ns) => ns.filter((n) => n.id !== id));
    setEdges((es) => es.filter((e) => e.source !== id && e.target !== id));
    setSelectedId(null);
  };

  const applyRestore = (version: number, g: Graph) => {
    const flow = toFlow(g, specs);
    setNodes(flow.nodes);
    setEdges(flow.edges);
    setPendingNote(`Restored version ${version}`);
    setSelectedId(null);
    setRunId(null);
    setPanel("config");
    requestAnimationFrame(() => fitView({ padding: 0.25, maxZoom: 1.1, duration: 300 }));
  };

  /* -------------------------------------------------------------- render */

  if (loadError) {
    return <ErrorState title="Couldn't open the automation" message={loadError} onRetry={load} className="flex-1" />;
  }
  if (!loaded || !automation || !catalogue) return <LoadingState label="Loading the workflow…" className="flex-1" />;

  const selected = nodes.find((n) => n.id === selectedId) ?? null;
  const selectedProblems: (Problem | FieldProblem)[] = selected
    ? [...localProbs.filter((p) => p.node_id === selected.id), ...serverProblems.filter((p) => p.node_id === selected.id)]
    : [];
  const listHref = `/w/${ws.id}/automations`;
  const blocked = problemCount > 0;

  const tabs: { value: PanelTab; label: string }[] = [
    { value: "config", label: selected ? "Step" : "Workflow" },
    { value: "triggers", label: "Triggers" },
    { value: "runs", label: "Runs" },
    { value: "versions", label: "Versions" },
  ];

  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-y-auto lg:overflow-hidden">
      {/* toolbar */}
      <div className="flex flex-wrap items-center gap-2 border-b border-border px-3 py-2 sm:px-4">
        <Link
          href={listHref}
          className="icon-btn"
          aria-label="Back to automations"
          onClick={(e) => {
            if (dirty) {
              e.preventDefault();
              setLeaving(true);
            }
          }}
        >
          <IconArrowLeft size={18} />
        </Link>
        {readOnly ? (
          <h1 className="min-w-0 truncate text-base font-semibold">{automation.name}</h1>
        ) : (
          <input
            className="input h-9 w-auto min-w-0 max-w-xs flex-1 font-semibold"
            aria-label="Automation name"
            value={name}
            maxLength={200}
            onChange={(e) => setName(e.target.value)}
          />
        )}
        <span className="badge" title="Saved version">
          v{automation.version}
        </span>
        {dirty ? <span className="badge badge-warning">Unsaved</span> : null}
        {readOnly ? <span className="badge">Read-only</span> : null}
        <span className="flex-1" />
        {writable ? (
          <>
            {!readOnly ? (
              <button type="button" className="btn btn-secondary btn-sm lg:hidden" onClick={() => setAddOpen(true)}>
                <IconPlus size={14} /> Add step
              </button>
            ) : null}
            <button type="button" className="btn btn-ghost btn-sm" onClick={() => validateNow(graph)} disabled={validating}>
              {validating ? <span className="spinner" aria-hidden="true" /> : null}
              Validate
            </button>
            <button type="button" className={`btn btn-sm ${dirty ? "btn-primary" : "btn-secondary"}`} onClick={save} disabled={!dirty || saving} title="Save (Ctrl+S)">
              {saving ? <span className="spinner" aria-hidden="true" /> : <IconSave size={14} />} Save
            </button>
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={() => setRunDialog("test")}
              disabled={blocked}
              title={blocked ? "Fix the problems first" : "Run once and watch each step"}
            >
              <IconPlay size={14} /> Test run
            </button>
            <button type="button" className="btn btn-secondary btn-sm" onClick={() => setRunDialog("run")} disabled={blocked} title={blocked ? "Fix the problems first" : "Run now"}>
              <IconBolt size={14} /> Run
            </button>
            <span className="ml-1 flex items-center gap-1.5 text-xs text-muted">
              <Switch
                checked={automation.enabled}
                onChange={toggleEnabled}
                busy={enabling}
                disabled={!automation.enabled && blocked}
                label={automation.enabled ? "Disable triggers" : "Enable triggers"}
              />
              {automation.enabled ? "Enabled" : "Disabled"}
            </span>
          </>
        ) : null}
      </div>

      {saveError ? (
        <Alert kind="danger" className="m-3 mb-0" action={<button type="button" className="btn btn-ghost btn-sm" onClick={() => setSaveError(null)}>Dismiss</button>}>
          {saveError}
        </Alert>
      ) : null}

      <div className="flex min-h-0 flex-1 flex-col lg:flex-row">
        {!readOnly && !runId ? (
          <aside className="scroll-thin hidden w-52 shrink-0 overflow-y-auto border-r border-border bg-surface-2 p-3 lg:block" aria-label="Steps you can add">
            <Palette specs={catalogue.node_types} onAdd={addNode} />
          </aside>
        ) : null}

        {/* canvas */}
        <div className="relative h-[60vh] min-w-0 shrink-0 lg:h-auto lg:flex-1 lg:shrink">
          {runId ? (
            <>
              <div className="absolute inset-x-0 top-0 z-10 flex flex-wrap items-center gap-2 border-b border-border bg-surface/95 px-3 py-1.5 text-sm">
                <span className="font-semibold">{detail ? (runActive ? "Run in progress" : "Run result") : "Loading run…"}</span>
                {detail ? <span className="text-xs text-muted">version {detail.run.version} · read-only</span> : null}
                <span className="flex-1" />
                <button type="button" className="btn btn-secondary btn-sm" onClick={() => openRun(null)}>
                  Back to editor
                </button>
              </div>
              <div className="absolute inset-0 pt-10">
                {detail?.graph ? (
                  <RunCanvas
                    graph={detail.graph}
                    specs={specs}
                    statusById={statusById}
                    onSelect={(id) => {
                      setFocusStep(id);
                      if (id) setPanel("runs");
                    }}
                  />
                ) : runError ? (
                  <ErrorState title="Couldn't load the run" message={runError} onRetry={() => openRun(null)} />
                ) : (
                  <LoadingState label="Loading run…" />
                )}
              </div>
            </>
          ) : (
            <div className="absolute inset-0">
              {nodes.length === 0 && !readOnly ? (
                <div className="pointer-events-none absolute inset-x-0 top-6 z-10 text-center text-sm text-muted">Drag a trigger from the palette to start.</div>
              ) : null}
              <FlowCanvas
                nodes={nodes}
                edges={edges}
                setNodes={setNodes}
                setEdges={setEdges}
                onNodesChange={onNodesChange}
                onEdgesChange={onEdgesChange}
                specs={specs}
                readOnly={readOnly}
                statusById={null}
                problemsById={problemsById}
                onSelect={(id) => {
                  setSelectedId(id);
                  if (id) setPanel("config");
                }}
              />
            </div>
          )}
        </div>

        {/* side panel */}
        <aside className="flex w-full shrink-0 flex-col border-t border-border lg:min-h-0 lg:w-[23rem] lg:border-l lg:border-t-0" aria-label="Details">
          <Tabs tabs={tabs} value={panel} onChange={setPanel} label="Editor panels" idBase="auto-panel" className="px-3 pt-2" />
          <div
            role="tabpanel"
            id="auto-panel-panel"
            aria-labelledby={`auto-panel-tab-${panel}`}
            className="scroll-thin min-h-0 flex-1 overflow-y-auto p-4"
          >
            {panel === "config" ? (
              selected ? (
                <div className="flex flex-col gap-3">
                  <button type="button" className="btn btn-ghost btn-sm self-start" onClick={() => selectNode(null)}>
                    <IconArrowLeft size={14} /> Workflow
                    {problemCount - selectedProblems.length > 0 ? ` (${problemCount - selectedProblems.length} other problems)` : ""}
                  </button>
                  <NodeConfig
                    key={selected.id}
                    node={selected.data.node}
                    spec={specs.get(selected.data.node.type)}
                    catalogue={catalogue}
                    graph={graph}
                    problems={selectedProblems}
                    readOnly={readOnly || !!runId}
                    onChange={(fn) => updateNode(selected.id, fn)}
                    onRename={(id) => renameNode(selected.id, id)}
                    onDelete={() => deleteNode(selected.id)}
                  />
                </div>
              ) : (
                <div className="flex flex-col gap-4">
                  <ProblemsList problems={serverProblems} labels={labels} onSelect={(id) => selectNode(id, true)} />
                  {!serverProblems.length && !localProbs.length ? (
                    <Alert kind="success">The workflow is valid.</Alert>
                  ) : null}
                  {!serverProblems.length && localProbs.length ? (
                    <ProblemsList problems={localProbs.map((p) => ({ ...p, edge_id: null }))} labels={labels} onSelect={(id) => selectNode(id, true)} />
                  ) : null}
                  <Field label="Description" htmlFor="auto-description">
                    <textarea
                      id="auto-description"
                      className="textarea min-h-20"
                      value={description}
                      maxLength={4000}
                      disabled={readOnly}
                      onChange={(e) => setDescription(e.target.value)}
                      placeholder="What this automation does"
                    />
                  </Field>
                  <div className="text-sm text-muted">
                    <p>
                      Select a step on the canvas to configure it.{" "}
                      {readOnly ? null : "Drag from a step's bottom handle to another step to connect them; select a connection and press Delete to remove it."}
                    </p>
                    <p className="mt-2">
                      Limits: {catalogue.limits.max_nodes ?? 60} steps, {catalogue.limits.max_parallel ?? 8} at a time, {catalogue.limits.max_loop_items ?? 25}{" "}
                      items per loop.
                    </p>
                  </div>
                </div>
              )
            ) : panel === "triggers" ? (
              <TriggersPanel
                automation={automation}
                graph={graph}
                writable={writable}
                dirty={dirty}
                enabling={enabling}
                onToggle={toggleEnabled}
                onWebhookUrl={setWebhookUrl}
                onChanged={refreshMeta}
              />
            ) : panel === "runs" ? (
              runId ? (
                <RunDetailView
                  detail={detail}
                  error={runError}
                  writable={writable}
                  manage={manage}
                  focusNode={focusStep}
                  labels={runLabels}
                  onBack={() => openRun(null)}
                  onRerun={(r) => {
                    openRun(r.id);
                    setHistoryKey((k) => k + 1);
                  }}
                />
              ) : (
                <RunHistory automationId={automation.id} refreshKey={historyKey} currentRunId={runId} onOpen={openRun} />
              )
            ) : (
              <VersionsPanel
                automation={automation}
                writable={writable}
                refreshKey={versionsKey}
                onRestore={(version, g) => (dirty ? setRestoring({ version, graph: g }) : applyRestore(version, g))}
              />
            )}
          </div>
        </aside>
      </div>

      <RunDialog mode={runDialog} graph={graph} dirty={dirty} onClose={() => setRunDialog(null)} onRun={startRun} />
      <WebhookDialog url={webhookUrl} onClose={() => setWebhookUrl(null)} />
      <Dialog open={addOpen} onClose={() => setAddOpen(false)} title="Add a step" description="It is added below the selected step and connected to it.">
        <div className="pb-1">
          <Palette specs={catalogue.node_types} onAdd={addNode} />
        </div>
      </Dialog>
      <ConfirmDialog
        open={leaving}
        onClose={() => setLeaving(false)}
        danger
        title="Discard unsaved changes?"
        confirmLabel="Discard and leave"
        onConfirm={() => {
          setBaseline(current);
          router.push(listHref);
        }}
      >
        Your changes to this workflow have not been saved.
      </ConfirmDialog>
      <ConfirmDialog
        open={restoring !== null}
        onClose={() => setRestoring(null)}
        title={`Restore version ${restoring?.version ?? ""}?`}
        confirmLabel="Replace my changes"
        onConfirm={() => {
          if (restoring) applyRestore(restoring.version, restoring.graph);
        }}
      >
        Your unsaved changes will be replaced by version {restoring?.version}. Nothing is saved until you press Save.
      </ConfirmDialog>
    </div>
  );
}

export function AutomationEditorPage({ workspaceId, automationId }: { workspaceId: string; automationId: string }) {
  const ws = useRouteWorkspace(workspaceId);
  return (
    <>
      <TopBar title={ws ? `${ws.name} · Automations` : "Automations"} />
      {ws ? (
        <ReactFlowProvider>
          <Editor key={`${ws.id}:${automationId}`} ws={ws} automationId={automationId} />
        </ReactFlowProvider>
      ) : (
        <WorkspaceMissing />
      )}
    </>
  );
}
