// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import "@xyflow/react/dist/style.css";
import "./flow.css";

import {
  Background,
  Controls,
  Handle,
  MarkerType,
  MiniMap,
  Position,
  ReactFlow,
  useReactFlow,
  type Connection,
  type Edge,
  type Node,
  type NodeProps,
  type OnEdgesChange,
  type OnNodesChange,
} from "@xyflow/react";
import { memo, useCallback, useMemo, type DragEvent } from "react";
import {
  CATEGORY_LABELS,
  isTrigger,
  newNodeId,
  RUN_STATUS_LABEL,
  type Graph,
  type GraphEdge,
  type GraphNode,
  type NodeCategory,
  type NodeTypeSpec,
  type StepStatus,
} from "@/lib/automation";
import { IconAlert } from "../icons";

/* ------------------------------------------------------------------ graph <-> flow */

export type FlowNodeData = {
  node: GraphNode;
  spec?: NodeTypeSpec;
  status?: StepStatus;
  problems?: number;
};
export type FlowNode = Node<FlowNodeData, "auto">;
export type FlowEdgeData = { unlabelled?: boolean };
export type FlowEdge = Edge<FlowEdgeData>;

const DRAG_MIME = "application/x-virelo-node-type";

function edgeLabel(branch: string | null | undefined): string | undefined {
  return branch ? branch : undefined;
}

export function flowEdge(e: GraphEdge, sourceType?: string): FlowEdge {
  // An approval's unlabelled edges mean "approved"; draw them from that handle but remember the original.
  const unlabelled = sourceType === "approval" && !e.branch;
  const handle = unlabelled ? "approved" : e.branch || null;
  return {
    id: e.id,
    source: e.source,
    target: e.target,
    sourceHandle: handle,
    label: edgeLabel(handle),
    data: unlabelled ? { unlabelled: true } : {},
    markerEnd: { type: MarkerType.ArrowClosed, width: 18, height: 18 },
  };
}

export function toFlow(graph: Graph, specs: Map<string, NodeTypeSpec>): { nodes: FlowNode[]; edges: FlowEdge[] } {
  const types = new Map(graph.nodes.map((n) => [n.id, n.type]));
  return {
    nodes: graph.nodes.map((n, i) => ({
      id: n.id,
      type: "auto",
      position: n.position ?? { x: 0, y: i * 130 },
      data: { node: n, spec: specs.get(n.type) },
      deletable: true,
    })),
    edges: graph.edges.map((e) => flowEdge(e, types.get(e.source))),
  };
}

export function toGraph(nodes: FlowNode[], edges: FlowEdge[]): Graph {
  return {
    nodes: nodes.map((n) => {
      const g = n.data.node;
      const out: GraphNode = {
        id: n.id,
        type: g.type,
        label: g.label ?? "",
        config: g.config ?? {},
        position: { x: Math.round(n.position.x), y: Math.round(n.position.y) },
      };
      if (g.retries !== undefined && g.retries !== null) out.retries = g.retries;
      if (g.timeout_s !== undefined && g.timeout_s !== null) out.timeout_s = g.timeout_s;
      if (g.continue_on_error) out.continue_on_error = true;
      if (g.for_each && g.for_each.trim()) out.for_each = g.for_each;
      return out;
    }),
    edges: edges.map((e) => ({
      id: e.id,
      source: e.source,
      target: e.target,
      branch: e.data?.unlabelled && e.sourceHandle === "approved" ? null : (e.sourceHandle ?? null),
    })),
  };
}

/* ------------------------------------------------------------------ node */

const CATEGORY_STYLE: Record<NodeCategory, string> = {
  trigger: "bg-teal-soft text-teal-soft-fg",
  ai: "bg-accent-soft text-accent-soft-fg",
  data: "bg-info-soft text-info",
  logic: "bg-warning-soft text-warning",
  action: "bg-success-soft text-success",
  flow: "bg-surface-3 text-muted",
};

const STATUS_RING: Partial<Record<StepStatus, string>> = {
  running: "border-info",
  waiting: "border-warning",
  succeeded: "border-success",
  failed: "border-danger",
  skipped: "border-dashed opacity-60",
  cancelled: "border-dashed opacity-60",
};

const STATUS_DOT: Partial<Record<StepStatus, string>> = {
  running: "bg-info",
  waiting: "bg-warning",
  succeeded: "bg-success",
  failed: "bg-danger",
  pending: "bg-border-strong",
  skipped: "bg-border-strong",
  cancelled: "bg-border-strong",
};

const AutoNode = memo(function AutoNode({ data, selected }: NodeProps<FlowNode>) {
  const { node, spec, status, problems } = data;
  const branches = spec?.branches ?? [];
  const category = spec?.category ?? "flow";
  const title = node.label?.trim() || spec?.label || node.type;
  const ring = status ? STATUS_RING[status] ?? "border-border" : problems ? "border-danger" : "border-border";
  return (
    <div
      className={`flow-node w-56 rounded-xl border-2 bg-surface px-3 py-2.5 text-left shadow-sm ${ring} ${
        selected ? "outline-2 outline-offset-2 outline-accent" : ""
      }`}
      data-status={status}
    >
      {!isTrigger(node.type) ? <Handle type="target" position={Position.Top} aria-label="Input" /> : null}
      <div className="flex items-center gap-2">
        <span className={`rounded-md px-1.5 py-0.5 text-[0.65rem] font-semibold uppercase tracking-wide ${CATEGORY_STYLE[category]}`}>
          {spec?.label ?? node.type}
        </span>
        {node.for_each?.trim() ? (
          <span className="text-[0.65rem] font-semibold text-muted" title={`For each: ${node.for_each}`}>
            ×each
          </span>
        ) : null}
        <span className="flex-1" />
        {problems ? (
          <span className="inline-flex items-center gap-1 text-[0.7rem] font-semibold text-danger" title={`${problems} problem${problems === 1 ? "" : "s"}`}>
            <IconAlert size={13} />
            {problems}
          </span>
        ) : null}
      </div>
      <div className="mt-1.5 truncate text-sm font-semibold text-fg" title={title}>
        {title}
      </div>
      <div className="flex items-center gap-1.5">
        <span className="min-w-0 flex-1 truncate font-mono text-[0.7rem] text-subtle">{node.id}</span>
        {status ? (
          <span className="inline-flex items-center gap-1 text-[0.7rem] font-medium text-muted">
            <span className={`h-2 w-2 rounded-full ${STATUS_DOT[status] ?? "bg-border-strong"}`} aria-hidden="true" />
            {RUN_STATUS_LABEL[status] ?? status}
          </span>
        ) : null}
      </div>
      {branches.length ? (
        <>
          <div className="mt-1.5 flex justify-around text-[0.65rem] font-semibold uppercase tracking-wide text-subtle">
            {branches.map((b) => (
              <span key={b}>{b}</span>
            ))}
          </div>
          {branches.map((b, i) => (
            <Handle
              key={b}
              id={b}
              type="source"
              position={Position.Bottom}
              style={{ left: `${((i + 1) * 100) / (branches.length + 1)}%` }}
              aria-label={`${b} output`}
            />
          ))}
        </>
      ) : (
        <Handle type="source" position={Position.Bottom} aria-label="Output" />
      )}
    </div>
  );
});

const NODE_TYPES = { auto: AutoNode };

/* ------------------------------------------------------------------ palette */

export function Palette({ specs, onAdd }: { specs: NodeTypeSpec[]; onAdd: (type: string) => void }) {
  const groups = useMemo(() => {
    const order: NodeCategory[] = ["trigger", "ai", "data", "logic", "action", "flow"];
    return order
      .map((c) => ({ category: c, items: specs.filter((s) => s.category === c) }))
      .filter((g) => g.items.length);
  }, [specs]);
  const onDragStart = (e: DragEvent, type: string) => {
    e.dataTransfer.setData(DRAG_MIME, type);
    e.dataTransfer.effectAllowed = "move";
  };
  return (
    <nav aria-label="Node palette" className="flex flex-col gap-3">
      <p className="text-xs text-muted">Drag a step onto the canvas, or select it to add it below the selected step.</p>
      {groups.map((g) => (
        <div key={g.category}>
          <h3 className="mb-1 text-[0.7rem] font-semibold uppercase tracking-wider text-subtle">{CATEGORY_LABELS[g.category]}</h3>
          <ul className="space-y-1">
            {g.items.map((s) => (
              <li key={s.type}>
                <button
                  type="button"
                  draggable
                  onDragStart={(e) => onDragStart(e, s.type)}
                  onClick={() => onAdd(s.type)}
                  title={s.about}
                  className="flex w-full cursor-grab items-center gap-2 rounded-lg border border-border bg-surface px-2.5 py-1.5 text-left text-sm hover:border-accent hover:bg-surface-2 active:cursor-grabbing"
                >
                  <span className={`h-2.5 w-2.5 shrink-0 rounded-sm ${CATEGORY_STYLE[s.category].split(" ")[0]}`} aria-hidden="true" />
                  <span className="min-w-0 flex-1 truncate">{s.label}</span>
                </button>
              </li>
            ))}
          </ul>
        </div>
      ))}
    </nav>
  );
}

/* ------------------------------------------------------------------ canvas */

export function makeNode(spec: NodeTypeSpec, taken: Set<string>, position: { x: number; y: number }): FlowNode {
  const id = newNodeId(spec.type, taken);
  const node: GraphNode = { id, type: spec.type, label: "", config: structuredClone(spec.defaults ?? {}), position };
  return { id, type: "auto", position, data: { node, spec }, selected: true };
}

export function FlowCanvas({
  nodes,
  edges,
  setNodes,
  setEdges,
  onNodesChange,
  onEdgesChange,
  specs,
  readOnly,
  statusById,
  problemsById,
  onSelect,
}: {
  nodes: FlowNode[];
  edges: FlowEdge[];
  setNodes: React.Dispatch<React.SetStateAction<FlowNode[]>>;
  setEdges: React.Dispatch<React.SetStateAction<FlowEdge[]>>;
  onNodesChange: OnNodesChange<FlowNode>;
  onEdgesChange: OnEdgesChange<FlowEdge>;
  specs: Map<string, NodeTypeSpec>;
  readOnly: boolean;
  statusById: Map<string, StepStatus> | null;
  problemsById: Map<string, number>;
  onSelect: (id: string | null) => void;
}) {
  const { screenToFlowPosition } = useReactFlow();

  const shown = useMemo(
    () =>
      nodes.map((n) => {
        const status = statusById?.get(n.id);
        const problems = problemsById.get(n.id) ?? 0;
        if (n.data.status === status && (n.data.problems ?? 0) === problems) return n;
        return { ...n, data: { ...n.data, status, problems } };
      }),
    [nodes, statusById, problemsById],
  );

  const isValidConnection = useCallback(
    (c: Connection | FlowEdge) => {
      if (!c.source || !c.target || c.source === c.target) return false;
      const target = nodes.find((n) => n.id === c.target);
      if (!target || isTrigger(target.data.node.type)) return false;
      return !edges.some((e) => e.source === c.source && e.target === c.target && (e.sourceHandle ?? null) === (c.sourceHandle ?? null));
    },
    [nodes, edges],
  );

  const onConnect = useCallback(
    (c: Connection) => {
      setEdges((es) => {
        const id = `${c.source}-${c.target}${c.sourceHandle ? `-${c.sourceHandle}` : ""}`;
        if (es.some((e) => e.id === id)) return es;
        const sourceType = nodes.find((n) => n.id === c.source)?.data.node.type;
        return [...es, flowEdge({ id, source: c.source, target: c.target, branch: c.sourceHandle ?? null }, sourceType)];
      });
    },
    [setEdges, nodes],
  );

  const onDrop = useCallback(
    (e: DragEvent) => {
      e.preventDefault();
      const type = e.dataTransfer.getData(DRAG_MIME);
      const spec = specs.get(type);
      if (!spec || readOnly) return;
      const pos = screenToFlowPosition({ x: e.clientX, y: e.clientY });
      setNodes((ns) => {
        const n = makeNode(spec, new Set(ns.map((x) => x.id)), { x: Math.round(pos.x - 112), y: Math.round(pos.y - 30) });
        onSelect(n.id);
        return [...ns.map((x) => (x.selected ? { ...x, selected: false } : x)), n];
      });
    },
    [specs, readOnly, screenToFlowPosition, setNodes, onSelect],
  );

  return (
    <div className="automation-canvas h-full w-full" onDragOver={(e) => {
      if (readOnly) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = "move";
    }} onDrop={onDrop}>
      <ReactFlow<FlowNode, FlowEdge>
        nodes={shown}
        edges={edges}
        nodeTypes={NODE_TYPES}
        onNodesChange={onNodesChange}
        onEdgesChange={onEdgesChange}
        onConnect={onConnect}
        isValidConnection={isValidConnection}
        onNodeClick={(_, n) => onSelect(n.id)}
        onPaneClick={() => onSelect(null)}
        nodesDraggable={!readOnly}
        nodesConnectable={!readOnly}
        edgesReconnectable={false}
        deleteKeyCode={readOnly ? null : ["Backspace", "Delete"]}
        fitView
        fitViewOptions={{ padding: 0.25, maxZoom: 1.1 }}
        minZoom={0.2}
        maxZoom={2}
        proOptions={{ hideAttribution: true }}
        defaultEdgeOptions={{ markerEnd: { type: MarkerType.ArrowClosed, width: 18, height: 18 } }}
      >
        <Background gap={20} size={1.2} />
        <Controls showInteractive={false} />
        <MiniMap pannable zoomable className="hidden sm:block" />
      </ReactFlow>
    </div>
  );
}
