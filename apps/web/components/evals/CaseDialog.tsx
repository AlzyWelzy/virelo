// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useEffect, useId, useState, type FormEvent } from "react";
import { api, errorMessage } from "@/lib/api";
import type { EvalCase, EvalCheck, EvalCheckType } from "@/lib/types";
import { IconPlus, IconTrash } from "../icons";
import { Alert, Dialog, Field, SubmitButton } from "../ui";
import { CHECK_LABEL } from "./shared";

/** Editable form of one check: free-text fields are parsed into the API shape on save. */
type Draft = {
  key: number;
  type: EvalCheckType;
  label: string;
  /** exact: the value (blank = expected answer); contains/not_contains: one value per line; regex: the pattern;
   *  json_schema: the schema as JSON. */
  text: string;
  mode: "all" | "any";
  /** case_sensitive for text checks, ignore_case for regex. */
  flag: boolean;
};

let seq = 0;
const blank = (type: EvalCheckType = "contains"): Draft => ({ key: ++seq, type, label: "", text: "", mode: "all", flag: false });

function toDraft(c: EvalCheck): Draft {
  const d = blank(c.type);
  d.label = c.label ?? "";
  switch (c.type) {
    case "exact":
      return { ...d, text: c.value ?? "", flag: !!c.case_sensitive };
    case "contains":
      return { ...d, text: c.values.join("\n"), mode: c.mode ?? "all", flag: !!c.case_sensitive };
    case "not_contains":
      return { ...d, text: c.values.join("\n"), flag: !!c.case_sensitive };
    case "regex":
      return { ...d, text: c.pattern, flag: !!c.ignore_case };
    case "json_schema":
      return { ...d, text: JSON.stringify(c.schema, null, 2) };
  }
}

function fromDraft(d: Draft, n: number): EvalCheck {
  const label = d.label.trim() || undefined;
  const lines = d.text
    .split("\n")
    .map((s) => s.trim())
    .filter(Boolean);
  const where = `Check ${n} (${CHECK_LABEL[d.type]})`;
  switch (d.type) {
    case "exact":
      return { type: "exact", label, value: d.text.trim() ? d.text : null, case_sensitive: d.flag };
    case "contains":
      return { type: "contains", label, values: lines, mode: d.mode, case_sensitive: d.flag };
    case "not_contains":
      if (!lines.length) throw new Error(`${where}: add at least one value.`);
      return { type: "not_contains", label, values: lines, case_sensitive: d.flag };
    case "regex":
      if (!d.text.trim()) throw new Error(`${where}: enter a pattern.`);
      return { type: "regex", label, pattern: d.text.trim(), ignore_case: d.flag };
    case "json_schema": {
      let schema: unknown;
      try {
        schema = JSON.parse(d.text || "{}");
      } catch {
        throw new Error(`${where}: the schema is not valid JSON.`);
      }
      if (!schema || typeof schema !== "object" || Array.isArray(schema)) throw new Error(`${where}: the schema must be a JSON object.`);
      return { type: "json_schema", label, schema: schema as Record<string, unknown> };
    }
  }
}

function CheckEditor({ d, n, onChange, onRemove }: { d: Draft; n: number; onChange: (d: Draft) => void; onRemove: () => void }) {
  const id = useId();
  const set = (patch: Partial<Draft>) => onChange({ ...d, ...patch });
  const textLabel =
    d.type === "exact"
      ? "Expected text (blank = the case's expected answer)"
      : d.type === "regex"
        ? "Pattern"
        : d.type === "json_schema"
          ? "JSON schema"
          : d.type === "contains"
            ? "Values, one per line (blank = the expected answer)"
            : "Values, one per line";
  return (
    <fieldset className="m-0 min-w-0 rounded-lg border border-border p-3">
      <legend className="px-1 text-xs font-semibold text-muted">Check {n}</legend>
      <div className="flex flex-col gap-3">
        <div className="flex flex-wrap items-end gap-2">
          <Field label="Type" htmlFor={`${id}-type`} className="w-48">
            <select id={`${id}-type`} className="select" value={d.type} onChange={(e) => set({ type: e.target.value as EvalCheckType, text: "" })}>
              {(Object.keys(CHECK_LABEL) as EvalCheckType[]).map((t) => (
                <option key={t} value={t}>
                  {CHECK_LABEL[t]}
                </option>
              ))}
            </select>
          </Field>
          <Field label="Label (optional)" htmlFor={`${id}-label`} className="min-w-[10rem] flex-1">
            <input id={`${id}-label`} className="input" value={d.label} maxLength={120} onChange={(e) => set({ label: e.target.value })} />
          </Field>
          <button type="button" className="btn btn-danger-ghost btn-sm mb-0.5" onClick={onRemove} aria-label={`Remove check ${n}`}>
            <IconTrash size={14} />
            Remove
          </button>
        </div>
        <Field label={textLabel} htmlFor={`${id}-text`}>
          <textarea
            id={`${id}-text`}
            className={`textarea font-mono text-xs ${d.type === "json_schema" ? "min-h-32" : "min-h-16"}`}
            value={d.text}
            spellCheck={false}
            onChange={(e) => set({ text: e.target.value })}
            placeholder={d.type === "json_schema" ? '{"type": "object", "required": ["answer"]}' : d.type === "regex" ? "(?i)\\bparis\\b" : ""}
          />
        </Field>
        <div className="flex flex-wrap gap-4 text-sm">
          {d.type !== "json_schema" ? (
            <label className="flex items-center gap-2">
              <input type="checkbox" className="h-4 w-4 accent-[var(--accent)]" checked={d.flag} onChange={(e) => set({ flag: e.target.checked })} />
              {d.type === "regex" ? "Ignore case" : "Case sensitive"}
            </label>
          ) : null}
          {d.type === "contains" ? (
            <label className="flex items-center gap-2">
              <input type="checkbox" className="h-4 w-4 accent-[var(--accent)]" checked={d.mode === "any"} onChange={(e) => set({ mode: e.target.checked ? "any" : "all" })} />
              Pass when any value is present (otherwise all are required)
            </label>
          ) : null}
        </div>
      </div>
    </fieldset>
  );
}

/** Add or edit one evaluation case. */
export function CaseDialog({ open, datasetId, editing, onClose, onSaved }: {
  open: boolean;
  datasetId: string;
  editing: EvalCase | null;
  onClose: () => void;
  onSaved: (c: EvalCase) => void;
}) {
  const [input, setInput] = useState("");
  const [expected, setExpected] = useState("");
  const [rubric, setRubric] = useState("");
  const [tags, setTags] = useState("");
  const [checks, setChecks] = useState<Draft[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setInput(editing?.input ?? "");
    setExpected(editing?.expected ?? "");
    setRubric(editing?.rubric ?? "");
    setTags((editing?.tags ?? []).join(", "));
    setChecks((editing?.checks ?? []).map(toDraft));
    setBusy(false);
    setError(null);
  }, [open, editing]);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!input.trim()) return;
    setError(null);
    let parsed: EvalCheck[];
    try {
      parsed = checks.map((d, i) => fromDraft(d, i + 1));
    } catch (err) {
      setError(errorMessage(err));
      return;
    }
    const body = {
      input,
      expected,
      rubric,
      checks: parsed,
      tags: tags
        .split(",")
        .map((t) => t.trim())
        .filter(Boolean),
    };
    setBusy(true);
    try {
      const c = editing
        ? await api<EvalCase>(`/evals/cases/${editing.id}`, { method: "PATCH", body })
        : await api<EvalCase>(`/evals/datasets/${datasetId}/cases`, { body });
      onSaved(c);
      onClose();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog
      open={open}
      onClose={() => !busy && onClose()}
      wide
      title={editing ? `Edit case ${editing.seq + 1}` : "New case"}
      description="A prompt for the target, and how to judge its answer. Without checks, an expected answer is checked with “contains”."
    >
      <form onSubmit={submit} className="flex flex-col gap-4 pb-1" noValidate>
        <Field label="Input" htmlFor="case-input" hint="Sent to the target as the user's message (or the search query for knowledge search).">
          <textarea id="case-input" className="textarea min-h-24" value={input} maxLength={50_000} onChange={(e) => setInput(e.target.value)} required autoFocus />
        </Field>
        <Field label="Expected answer (optional)" htmlFor="case-expected">
          <textarea id="case-expected" className="textarea min-h-16" value={expected} maxLength={50_000} onChange={(e) => setExpected(e.target.value)} />
        </Field>
        <Field label="Rubric for the judge (optional)" htmlFor="case-rubric" hint="What a good answer must do. Used only when a run enables the LLM judge.">
          <textarea id="case-rubric" className="textarea min-h-16" value={rubric} maxLength={10_000} onChange={(e) => setRubric(e.target.value)} />
        </Field>
        <Field label="Tags (optional)" htmlFor="case-tags" hint="Comma-separated, for example: math, refusal. Results can be filtered by tag.">
          <input id="case-tags" className="input" value={tags} onChange={(e) => setTags(e.target.value)} />
        </Field>
        <div className="flex flex-col gap-3">
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-semibold">Checks</h3>
            <button type="button" className="btn btn-secondary btn-sm" onClick={() => setChecks((cs) => [...cs, blank()])} disabled={checks.length >= 20}>
              <IconPlus size={14} />
              Add check
            </button>
          </div>
          {checks.length === 0 ? <p className="text-sm text-muted">No checks. Add one, give an expected answer, or rely on the judge.</p> : null}
          {checks.map((d, i) => (
            <CheckEditor
              key={d.key}
              d={d}
              n={i + 1}
              onChange={(nd) => setChecks((cs) => cs.map((x) => (x.key === d.key ? nd : x)))}
              onRemove={() => setChecks((cs) => cs.filter((x) => x.key !== d.key))}
            />
          ))}
        </div>
        {error ? <Alert kind="danger">{error}</Alert> : null}
        <div className="flex justify-end gap-2">
          <button type="button" className="btn btn-secondary" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <SubmitButton busy={busy} disabled={!input.trim()}>
            {editing ? "Save case" : "Add case"}
          </SubmitButton>
        </div>
      </form>
    </Dialog>
  );
}
