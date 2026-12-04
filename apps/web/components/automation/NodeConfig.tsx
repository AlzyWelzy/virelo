// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

// The configuration form of one node, generated from the node type's JSON schema (graph.py on the backend).

import { useEffect, useId, useRef, useState } from "react";
import {
  isTrigger,
  NODE_ID_RE,
  type Catalogue,
  type Graph,
  type GraphNode,
  type JsonSchemaProp,
  type NodeTypeSpec,
  type Problem,
} from "@/lib/automation";
import { IconPlus, IconTrash } from "../icons";
import { Field } from "../ui";

/* ------------------------------------------------------------------ labels */

const LABELS: Record<string, Record<string, string>> = {
  "*": {
    to: "To",
    k: "Results",
    max_results: "Results",
    time_range: "Time range",
    since_hours: "Added in the last (hours)",
    fail_on_status: "Fail when the response is an HTTP error",
    body_type: "Body type",
    timeout_hours: "Timeout (hours)",
    on_timeout: "When nobody decides in time",
    notify: "Email workspace members when approval is requested",
    sample_input: "Sample input (JSON)",
    url: "URL",
    input: "Input (JSON)",
    kind: "Job kind",
  },
  "agent.run": { agent: "Agent" },
};

const HINTS: Record<string, Record<string, string>> = {
  "trigger.schedule": { cron: "Five fields: minute hour day-of-month month day-of-week, e.g. 0 7 * * 1-5 (07:00 on weekdays)." },
  "email.send": { to: "Workspace members only, comma-separated. “me” is the person the run acts for." },
  notify: { to: "Workspace members only, comma-separated. “me” is the person the run acts for." },
  condition: { expression: 'e.g. nodes.search.output.count > 0 and not contains(lower(trigger.body.title), "draft")' },
  "http.request": { url: "Public addresses only; internal and private addresses are refused.", headers: "Use {{ secrets.NAME }} for API keys." },
  "tool.fetch_url": { url: "Public addresses only; internal and private addresses are refused." },
  "knowledge.search": { collection: "Collection name; leave empty to search every collection." },
  "trigger.manual": { sample_input: "Prefilled input for test runs, available as {{ trigger.input }}." },
};

const LONG_TEXT = new Set(["prompt", "body", "template", "message"]);

function labelFor(type: string, field: string, prop: JsonSchemaProp): string {
  return LABELS[type]?.[field] ?? LABELS["*"][field] ?? prop.title ?? field;
}

/** Unwrap `X | None` (anyOf with null). */
function resolve(prop: JsonSchemaProp): { prop: JsonSchemaProp; nullable: boolean } {
  if (prop.anyOf?.length) {
    const nonNull = prop.anyOf.filter((p) => p.type !== "null");
    if (nonNull.length === 1) return { prop: { ...nonNull[0], title: prop.title, description: prop.description, default: prop.default }, nullable: true };
  }
  return { prop, nullable: false };
}

/* ------------------------------------------------------------------ client-side checks */

export type FieldProblem = { node_id: string; field: string | null; message: string };

function isEmpty(v: unknown): boolean {
  return v === undefined || v === null || (typeof v === "string" && !v.trim()) || (Array.isArray(v) && v.length === 0);
}

/** Problems the browser can find without asking the server (required, lengths, ranges, ids). */
export function localProblems(graph: Graph, specs: Map<string, NodeTypeSpec>): FieldProblem[] {
  const out: FieldProblem[] = [];
  const seen = new Set<string>();
  for (const n of graph.nodes) {
    if (!NODE_ID_RE.test(n.id)) out.push({ node_id: n.id, field: "id", message: "Ids start with a lowercase letter and use a–z, 0–9 and _." });
    if (seen.has(n.id)) out.push({ node_id: n.id, field: "id", message: "Duplicate id." });
    seen.add(n.id);
    const spec = specs.get(n.type);
    if (!spec) continue;
    const required = new Set(spec.schema.required ?? []);
    for (const [field, raw] of Object.entries(spec.schema.properties ?? {})) {
      const { prop } = resolve(raw);
      const v = n.config?.[field];
      if (required.has(field) && isEmpty(v)) {
        out.push({ node_id: n.id, field, message: `${labelFor(n.type, field, prop)} is required.` });
        continue;
      }
      if (typeof v === "string" && prop.maxLength && v.length > prop.maxLength)
        out.push({ node_id: n.id, field, message: `At most ${prop.maxLength} characters.` });
      if (typeof v === "number") {
        if (prop.minimum !== undefined && v < prop.minimum) out.push({ node_id: n.id, field, message: `At least ${prop.minimum}.` });
        if (prop.maximum !== undefined && v > prop.maximum) out.push({ node_id: n.id, field, message: `At most ${prop.maximum}.` });
        if (prop.exclusiveMinimum !== undefined && v <= prop.exclusiveMinimum) out.push({ node_id: n.id, field, message: `Must be more than ${prop.exclusiveMinimum}.` });
      }
      if (Array.isArray(v) && prop.maxItems && v.length > prop.maxItems) out.push({ node_id: n.id, field, message: `At most ${prop.maxItems} entries.` });
    }
  }
  return out;
}

/* ------------------------------------------------------------------ inputs */

/** Comma-separated list of strings, edited as text and committed on every change without losing the trailing comma. */
function ListInput({ id, value, onChange, disabled, invalid }: { id: string; value: string[]; onChange: (v: string[]) => void; disabled: boolean; invalid: boolean }) {
  const [text, setText] = useState(value.join(", "));
  useEffect(() => {
    const parsed = text.split(",").map((s) => s.trim()).filter(Boolean);
    if (parsed.join("\u0000") !== value.join("\u0000")) setText(value.join(", "));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value]);
  return (
    <input
      id={id}
      className="input"
      value={text}
      disabled={disabled}
      aria-invalid={invalid}
      onChange={(e) => {
        setText(e.target.value);
        onChange(e.target.value.split(",").map((s) => s.trim()).filter(Boolean));
      }}
    />
  );
}

/** A JSON object edited as text; only valid JSON objects are committed. */
function JsonInput({ id, value, onChange, disabled, rows = 5 }: { id: string; value: unknown; onChange: (v: Record<string, unknown>) => void; disabled: boolean; rows?: number }) {
  const fmt = (v: unknown) => JSON.stringify(v ?? {}, null, 2);
  const [text, setText] = useState(fmt(value));
  const [error, setError] = useState<string | null>(null);
  // The last value this input committed or was given; the text is replaced only when the value changes from outside.
  const seen = useRef(JSON.stringify(value ?? {}));
  const valueJson = JSON.stringify(value ?? {});
  useEffect(() => {
    if (valueJson === seen.current) return;
    seen.current = valueJson;
    setText(fmt(JSON.parse(valueJson)));
    setError(null);
  }, [valueJson]);
  return (
    <>
      <textarea
        id={id}
        className="textarea font-mono text-xs"
        rows={rows}
        value={text}
        disabled={disabled}
        spellCheck={false}
        aria-invalid={!!error}
        onChange={(e) => {
          setText(e.target.value);
          try {
            const v = JSON.parse(e.target.value || "{}");
            if (!v || typeof v !== "object" || Array.isArray(v)) {
              setError("Must be a JSON object, e.g. {\"key\": \"value\"}.");
              return;
            }
            setError(null);
            seen.current = JSON.stringify(v);
            onChange(v as Record<string, unknown>);
          } catch (err) {
            setError(`Not valid JSON: ${err instanceof Error ? err.message : "parse error"}`);
          }
        }}
      />
      {error ? (
        <p className="hint" style={{ color: "var(--danger)" }} role="alert">
          {error}
        </p>
      ) : null}
    </>
  );
}

function KeyValueInput({ id, value, onChange, disabled }: { id: string; value: Record<string, string>; onChange: (v: Record<string, string>) => void; disabled: boolean }) {
  // Rows keep their order and allow a temporarily empty or duplicate key while typing.
  const [rows, setRows] = useState<[string, string][]>(() => Object.entries(value ?? {}));
  useEffect(() => {
    const committed = Object.fromEntries(rows.filter(([k]) => k.trim()));
    if (JSON.stringify(committed) !== JSON.stringify(value ?? {})) setRows(Object.entries(value ?? {}));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value]);
  const commit = (next: [string, string][]) => {
    setRows(next);
    onChange(Object.fromEntries(next.filter(([k]) => k.trim()).map(([k, v]) => [k.trim(), v])));
  };
  return (
    <div className="flex flex-col gap-1.5" id={id}>
      {rows.map(([k, v], i) => (
        <div key={i} className="flex gap-1.5">
          <input
            className="input w-2/5 font-mono text-xs"
            placeholder="Header"
            aria-label={`Header ${i + 1} name`}
            value={k}
            disabled={disabled}
            onChange={(e) => commit(rows.map((r, j) => (j === i ? [e.target.value, r[1]] : r)))}
          />
          <input
            className="input min-w-0 flex-1 font-mono text-xs"
            placeholder="Value"
            aria-label={`Header ${i + 1} value`}
            value={v}
            disabled={disabled}
            onChange={(e) => commit(rows.map((r, j) => (j === i ? [r[0], e.target.value] : r)))}
          />
          {!disabled ? (
            <button type="button" className="icon-btn" aria-label={`Remove header ${k || i + 1}`} onClick={() => commit(rows.filter((_, j) => j !== i))}>
              <IconTrash size={14} />
            </button>
          ) : null}
        </div>
      ))}
      {!disabled && rows.length < 20 ? (
        <button type="button" className="btn btn-ghost btn-sm self-start" onClick={() => setRows([...rows, ["", ""]])}>
          <IconPlus size={14} /> Add header
        </button>
      ) : null}
    </div>
  );
}

/* ------------------------------------------------------------------ the form */

export function NodeConfig({ node, spec, catalogue, graph, problems, readOnly, onChange, onRename, onDelete }: {
  node: GraphNode;
  spec: NodeTypeSpec | undefined;
  catalogue: Catalogue;
  graph: Graph;
  problems: (Problem | FieldProblem)[];
  readOnly: boolean;
  onChange: (fn: (n: GraphNode) => GraphNode) => void;
  onRename: (newId: string) => string | null;
  onDelete: () => void;
}) {
  const base = useId();
  const [idText, setIdText] = useState(node.id);
  const [idError, setIdError] = useState<string | null>(null);
  useEffect(() => {
    setIdText(node.id);
    setIdError(null);
  }, [node.id]);

  if (!spec) {
    return <p className="text-sm text-danger">Unknown step type {node.type}.</p>;
  }

  const fieldError = (field: string) => problems.find((p) => p.field === field || p.field?.startsWith(`${field}.`))?.message ?? null;
  const generalProblems = problems.filter((p) => !p.field || !(p.field in (spec.schema.properties ?? {})) && !["id", "for_each", "retries", "timeout_s"].includes(p.field));
  const setField = (field: string, v: unknown) =>
    onChange((n) => {
      const config = { ...(n.config ?? {}) };
      if (v === undefined) delete config[field];
      else config[field] = v;
      return { ...n, config };
    });
  const required = new Set(spec.schema.required ?? []);
  const trigger = isTrigger(node.type);
  const branching = spec.branches.length > 0;
  const lim = catalogue.limits;

  const applyId = () => {
    const next = idText.trim();
    if (next === node.id) return;
    if (!NODE_ID_RE.test(next)) {
      setIdError("Start with a lowercase letter; use a–z, 0–9 and _ (max 40).");
      return;
    }
    const err = onRename(next);
    setIdError(err);
  };

  const renderField = (field: string, raw: JsonSchemaProp) => {
    const { prop, nullable } = resolve(raw);
    const id = `${base}-${field}`;
    const label = labelFor(node.type, field, prop) + (required.has(field) ? "" : "");
    const hint = HINTS[node.type]?.[field] ?? prop.description;
    const err = fieldError(field);
    const value = node.config?.[field];
    const isTemplate = spec.template_fields.includes(field);
    const isExpr = spec.expression_fields.includes(field);
    const labelNode = (
      <>
        {label}
        {required.has(field) ? <span className="text-danger" aria-hidden="true"> *</span> : null}
        {isTemplate ? <span className="ml-1.5 text-[0.65rem] font-semibold uppercase tracking-wide text-subtle">template</span> : null}
        {isExpr ? <span className="ml-1.5 text-[0.65rem] font-semibold uppercase tracking-wide text-subtle">expression</span> : null}
      </>
    );

    // Special pickers
    if (node.type === "agent.run" && field === "agent") {
      const current = String(value ?? prop.default ?? "assistant");
      const about = catalogue.agents.find((a) => a.name === current)?.about;
      return (
        <Field key={field} label={labelNode} htmlFor={id} error={err} hint={about}>
          <select id={id} className="select" value={current} disabled={readOnly} onChange={(e) => setField(field, e.target.value)}>
            {catalogue.agents.map((a) => (
              <option key={a.name} value={a.name}>
                {a.title}
              </option>
            ))}
            {!catalogue.agents.some((a) => a.name === current) ? <option value={current}>{current} (unknown)</option> : null}
          </select>
        </Field>
      );
    }
    if (node.type === "job.submit" && field === "kind") {
      const current = String(value ?? "");
      const kind = catalogue.job_kinds.find((k) => k.kind === current);
      const props = Object.keys(kind?.input_schema?.properties ?? {});
      return (
        <Field
          key={field}
          label={labelNode}
          htmlFor={id}
          error={err}
          hint={kind ? `${kind.about}${props.length ? ` Input fields: ${props.join(", ")}.` : ""}` : "The job runs in the background; the step waits for it to finish."}
        >
          <select id={id} className="select" value={current} disabled={readOnly} onChange={(e) => setField(field, e.target.value || undefined)} aria-invalid={!!err}>
            <option value="">Choose a job kind…</option>
            {catalogue.job_kinds.map((k) => (
              <option key={k.kind} value={k.kind}>
                {k.kind}
              </option>
            ))}
            {current && !kind ? <option value={current}>{current} (unknown)</option> : null}
          </select>
        </Field>
      );
    }

    // Enum (optionally nullable)
    if (prop.enum) {
      const current = value === undefined ? (prop.default ?? (nullable ? null : prop.enum[0])) : value;
      return (
        <Field key={field} label={labelNode} htmlFor={id} error={err} hint={hint}>
          <select
            id={id}
            className="select"
            value={current === null ? "" : String(current)}
            disabled={readOnly}
            onChange={(e) => setField(field, e.target.value === "" ? null : e.target.value)}
          >
            {nullable ? <option value="">Any</option> : null}
            {prop.enum.map((o) => (
              <option key={o} value={o}>
                {o}
              </option>
            ))}
          </select>
        </Field>
      );
    }

    switch (prop.type) {
      case "boolean": {
        const checked = value === undefined ? Boolean(prop.default) : Boolean(value);
        return (
          <div key={field}>
            <label className="flex cursor-pointer items-start gap-2 text-sm" htmlFor={id}>
              <input id={id} type="checkbox" className="mt-0.5" checked={checked} disabled={readOnly} onChange={(e) => setField(field, e.target.checked)} />
              <span>{label}</span>
            </label>
            {err ? <p className="hint" style={{ color: "var(--danger)" }}>{err}</p> : null}
          </div>
        );
      }
      case "integer":
      case "number": {
        const v = value === undefined || value === null ? "" : String(value);
        return (
          <Field key={field} label={labelNode} htmlFor={id} error={err} hint={hint}>
            <input
              id={id}
              className="input"
              type="number"
              inputMode={prop.type === "integer" ? "numeric" : "decimal"}
              step={prop.type === "integer" ? 1 : "any"}
              min={prop.minimum ?? undefined}
              max={prop.maximum ?? undefined}
              value={v}
              disabled={readOnly}
              aria-invalid={!!err}
              onChange={(e) => {
                const t = e.target.value;
                if (t === "") return setField(field, undefined);
                const num = prop.type === "integer" ? parseInt(t, 10) : parseFloat(t);
                setField(field, Number.isNaN(num) ? undefined : num);
              }}
            />
          </Field>
        );
      }
      case "array":
        return (
          <Field key={field} label={labelNode} htmlFor={id} error={err} hint={hint}>
            <ListInput id={id} value={Array.isArray(value) ? value.map(String) : []} onChange={(v) => setField(field, v)} disabled={readOnly} invalid={!!err} />
          </Field>
        );
      case "object": {
        const stringMap = typeof prop.additionalProperties === "object" && prop.additionalProperties.type === "string";
        return (
          <Field key={field} label={labelNode} htmlFor={id} error={err} hint={hint}>
            {stringMap ? (
              <KeyValueInput id={id} value={(value as Record<string, string>) ?? {}} onChange={(v) => setField(field, v)} disabled={readOnly} />
            ) : (
              <JsonInput id={id} value={value ?? {}} onChange={(v) => setField(field, v)} disabled={readOnly} rows={field === "input" ? 7 : 4} />
            )}
          </Field>
        );
      }
      default: {
        const v = typeof value === "string" ? value : value === undefined || value === null ? "" : String(value);
        const long = LONG_TEXT.has(field);
        return (
          <Field key={field} label={labelNode} htmlFor={id} error={err} hint={hint}>
            {long ? (
              <textarea
                id={id}
                className={`textarea ${field === "template" || (node.type === "http.request" && field === "body") ? "font-mono text-xs" : ""}`}
                rows={field === "prompt" || field === "template" ? 8 : 5}
                maxLength={prop.maxLength}
                value={v}
                disabled={readOnly}
                aria-invalid={!!err}
                spellCheck={field === "prompt" || field === "message"}
                onChange={(e) => setField(field, e.target.value)}
              />
            ) : (
              <input
                id={id}
                className={`input ${isExpr || field === "cron" ? "font-mono text-sm" : ""}`}
                maxLength={prop.maxLength}
                value={v}
                disabled={readOnly}
                aria-invalid={!!err}
                spellCheck={false}
                onChange={(e) => setField(field, e.target.value)}
              />
            )}
          </Field>
        );
      }
    }
  };

  return (
    <div className="flex flex-col gap-4">
      <div>
        <div className="text-[0.7rem] font-semibold uppercase tracking-wider text-subtle">{spec.label}</div>
        <p className="mt-0.5 text-sm text-muted">{spec.about}</p>
      </div>

      {generalProblems.length ? (
        <ul className="flex flex-col gap-1 rounded-lg border border-danger bg-danger-soft/40 p-2.5 text-sm text-danger" role="alert">
          {generalProblems.map((p, i) => (
            <li key={i}>{p.message}</li>
          ))}
        </ul>
      ) : null}

      <div className="grid grid-cols-2 gap-3">
        <Field label="Step id" htmlFor={`${base}-id`} error={idError ?? fieldError("id")} hint="Used in templates: nodes.<id>.output">
          <input
            id={`${base}-id`}
            className="input font-mono text-sm"
            value={idText}
            maxLength={40}
            disabled={readOnly}
            spellCheck={false}
            aria-invalid={!!idError}
            onChange={(e) => setIdText(e.target.value)}
            onBlur={applyId}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                applyId();
              }
            }}
          />
        </Field>
        <Field label="Label" htmlFor={`${base}-label`}>
          <input
            id={`${base}-label`}
            className="input"
            value={node.label ?? ""}
            maxLength={120}
            disabled={readOnly}
            placeholder={spec.label}
            onChange={(e) => onChange((n) => ({ ...n, label: e.target.value }))}
          />
        </Field>
      </div>

      {Object.entries(spec.schema.properties ?? {}).map(([field, prop]) => renderField(field, prop))}
      {node.type === "trigger.webhook" ? (
        <p className="text-sm text-muted">The secret URL is created when you enable the automation (see Triggers). The request body is available as {"{{ trigger.body }}"}.</p>
      ) : null}

      {!trigger ? (
        <details className="rounded-lg border border-border p-3" open={!!(node.for_each || node.retries != null || node.timeout_s != null || node.continue_on_error)}>
          <summary className="cursor-pointer text-sm font-semibold">Retries, timeout and looping</summary>
          <div className="mt-3 flex flex-col gap-3">
            <div className="grid grid-cols-2 gap-3">
              <Field label="Retries" htmlFor={`${base}-retries`} error={fieldError("retries")} hint={`Default ${spec.default_retries}, max ${lim.max_retries ?? 5}`}>
                <input
                  id={`${base}-retries`}
                  className="input"
                  type="number"
                  min={0}
                  max={lim.max_retries ?? 5}
                  value={node.retries ?? ""}
                  placeholder={String(spec.default_retries)}
                  disabled={readOnly}
                  onChange={(e) => onChange((n) => ({ ...n, retries: e.target.value === "" ? null : Math.max(0, parseInt(e.target.value, 10) || 0) }))}
                />
              </Field>
              <Field label="Timeout (s)" htmlFor={`${base}-timeout`} error={fieldError("timeout_s")} hint={`Default ${spec.default_timeout_s}, max ${lim.max_node_timeout_s ?? 3600}`}>
                <input
                  id={`${base}-timeout`}
                  className="input"
                  type="number"
                  min={1}
                  max={lim.max_node_timeout_s ?? 3600}
                  value={node.timeout_s ?? ""}
                  placeholder={String(spec.default_timeout_s)}
                  disabled={readOnly}
                  onChange={(e) => onChange((n) => ({ ...n, timeout_s: e.target.value === "" ? null : Math.max(1, parseInt(e.target.value, 10) || 1) }))}
                />
              </Field>
            </div>
            {!branching ? (
              <label className="flex cursor-pointer items-start gap-2 text-sm">
                <input
                  type="checkbox"
                  className="mt-0.5"
                  checked={!!node.continue_on_error}
                  disabled={readOnly}
                  onChange={(e) => onChange((n) => ({ ...n, continue_on_error: e.target.checked }))}
                />
                <span>
                  Continue if this step fails
                  <span className="block text-xs text-muted">The next steps run anyway and can check nodes.{node.id}.status.</span>
                </span>
              </label>
            ) : null}
            {spec.for_each ? (
              <Field
                label="For each (expression)"
                htmlFor={`${base}-foreach`}
                error={fieldError("for_each")}
                hint={`Repeat this step for every item of a list, e.g. nodes.search.output.results. Use {{ item }} and {{ index }}. At most ${lim.max_loop_items ?? 25} items.`}
              >
                <input
                  id={`${base}-foreach`}
                  className="input font-mono text-sm"
                  value={node.for_each ?? ""}
                  maxLength={2000}
                  disabled={readOnly}
                  spellCheck={false}
                  onChange={(e) => onChange((n) => ({ ...n, for_each: e.target.value }))}
                />
              </Field>
            ) : null}
          </div>
        </details>
      ) : null}

      <DataHint graph={graph} nodeId={node.id} />

      {!readOnly ? (
        <button type="button" className="btn btn-danger-ghost btn-sm self-start" onClick={onDelete}>
          <IconTrash size={14} /> Delete step
        </button>
      ) : null}
    </div>
  );
}

function upstream(graph: Graph, nodeId: string): string[] {
  const seen = new Set<string>();
  const stack = [nodeId];
  while (stack.length) {
    const cur = stack.pop()!;
    for (const e of graph.edges) {
      if (e.target === cur && !seen.has(e.source)) {
        seen.add(e.source);
        stack.push(e.source);
      }
    }
  }
  return graph.nodes.filter((n) => seen.has(n.id)).map((n) => n.id);
}

function DataHint({ graph, nodeId }: { graph: Graph; nodeId: string }) {
  const ups = upstream(graph, nodeId);
  return (
    <details className="rounded-lg border border-border bg-surface-2 p-3 text-sm">
      <summary className="cursor-pointer font-semibold">Data you can use</summary>
      <div className="mt-2 flex flex-col gap-2 text-muted">
        <p>
          Templates use <code>{"{{ … }}"}</code>; conditions and “for each” use the same names without braces.
        </p>
        <ul className="flex flex-col gap-1 font-mono text-xs text-fg">
          {ups.map((id) => (
            <li key={id}>{`{{ nodes.${id}.output }}`}</li>
          ))}
          <li>{"{{ trigger.input }} · {{ trigger.body }}"}</li>
          <li>{"{{ item }} · {{ index }}"}</li>
          <li>{"{{ run.id }} · {{ workspace.name }} · {{ me.email }}"}</li>
          <li>{"{{ now }} · {{ today }}"}</li>
        </ul>
        {ups.length === 0 ? <p className="text-xs">Connect earlier steps to use their output here.</p> : null}
        <p className="text-xs">
          Secrets (<code>{"{{ secrets.NAME }}"}</code>) work only in HTTP request steps, and only towards each secret&apos;s allowed hosts.
        </p>
      </div>
    </details>
  );
}
