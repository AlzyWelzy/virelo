// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { api, ApiError, errorMessage } from "@/lib/api";
import { useWorkspaceModels } from "@/lib/byok";
import { formatDateTime } from "@/lib/format";
import type { EvalDataset, EvalRun, EvalTarget, EvalTargetOption, KnowledgeCollection } from "@/lib/types";
import { useExternalAck, WorkspaceModelSelect } from "../byok/shared";
import { Alert, Dialog, Field, SubmitButton } from "../ui";
import { pct } from "./shared";

const key = (t: Pick<EvalTargetOption, "type" | "specialist" | "agent">) =>
  t.type === "specialist" ? `specialist:${t.specialist}` : t.type === "agent" ? `agent:${t.agent}` : t.type;

const GROUPS: [string, EvalTargetOption["type"][]][] = [
  ["Built-in assistants", ["chat", "specialist"]],
  ["This workspace's agents", ["agent"]],
  ["Search", ["knowledge"]],
];

export function StartRunDialog({ open, workspaceId, dataset, runs, onClose, onStarted }: {
  open: boolean;
  workspaceId: string;
  dataset: EvalDataset | null;
  /** Earlier runs in this workspace; finished runs of the same dataset are offered as the baseline. */
  runs: EvalRun[];
  onClose: () => void;
  onStarted: (r: EvalRun) => void;
}) {
  const [targets, setTargets] = useState<EvalTargetOption[] | null>(null);
  const [collections, setCollections] = useState<KnowledgeCollection[]>([]);
  const [target, setTarget] = useState("chat");
  const [judge, setJudge] = useState(false);
  const [baseline, setBaseline] = useState("");
  const [name, setName] = useState("");
  const [k, setK] = useState("5");
  const [scope, setScope] = useState("all");
  const [model, setModel] = useState("");
  const models = useWorkspaceModels(open ? workspaceId : null);
  const ack = useExternalAck();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const baselines = runs.filter((r) => r.dataset_id === dataset?.id && r.status === "succeeded");
  // The run list refreshes while the dialog is open; read it without resetting the form each time.
  const runsRef = useRef(runs);
  useEffect(() => {
    runsRef.current = runs;
  }, [runs]);

  useEffect(() => {
    if (!open) return;
    setError(null);
    setBusy(false);
    setName("");
    setJudge(false);
    setScope("all");
    setK("5");
    setModel("");
    const latest = runsRef.current.find((r) => r.dataset_id === dataset?.id && r.status === "succeeded");
    setBaseline("");
    if (latest) {
      const t = latest.target;
      setTarget(key({ type: t.type, specialist: t.specialist ?? undefined, agent: t.agent ?? undefined }));
      setJudge(latest.judge);
      setModel(t.model_id ?? "");
    }
    let alive = true;
    api<EvalTargetOption[]>(`/workspaces/${workspaceId}/evals/targets`)
      .then((t) => alive && setTargets(t))
      .catch((e) => alive && setError(errorMessage(e)));
    api<KnowledgeCollection[]>(`/workspaces/${workspaceId}/knowledge`)
      .then((c) => alive && setCollections(c))
      .catch(() => alive && setCollections([]));
    return () => {
      alive = false;
    };
  }, [open, dataset?.id, workspaceId]);

  const chosen = targets?.find((t) => key(t) === target) ?? null;

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!dataset || !chosen) return;
    const body: EvalTarget = { type: chosen.type };
    if (chosen.type === "specialist") body.specialist = chosen.specialist;
    if (chosen.type === "agent") body.agent = chosen.agent;
    if (chosen.type === "knowledge") {
      const n = Number(k);
      if (!Number.isInteger(n) || n < 1 || n > 20) {
        setError("Passages must be a whole number from 1 to 20.");
        return;
      }
      body.k = n;
      if (scope !== "all") body.collection_ids = [scope];
    } else if (model) body.model_id = model;
    setBusy(true);
    setError(null);
    const start = () =>
      api<EvalRun>(`/workspaces/${workspaceId}/evals/runs`, {
        body: { dataset_id: dataset.id, target: body, judge, baseline_run_id: baseline || null, name: name.trim() },
      });
    try {
      let r: EvalRun;
      try {
        r = await start();
      } catch (err) {
        // The first use of an external model waits for the user's one-time acknowledgement.
        if (!(err instanceof ApiError && err.code === "external_ai_ack_required")) throw err;
        if (!(await ack.request())) {
          setError("Not started. Choose the local model, or confirm to use the external model.");
          return;
        }
        r = await start();
      }
      onStarted(r);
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
      title="Run an evaluation"
      description={dataset ? `Runs every case in “${dataset.name}” (${dataset.case_count ?? 0}) as a background job.` : undefined}
    >
      <form onSubmit={submit} className="flex flex-col gap-4 pb-1">
        <Field label="Target" htmlFor="run-target" hint={chosen?.about}>
          <select id="run-target" className="select" value={target} onChange={(e) => setTarget(e.target.value)} disabled={!targets}>
            {!targets ? <option>Loading…</option> : null}
            {GROUPS.map(([label, types]) => {
              const items = (targets ?? []).filter((t) => types.includes(t.type));
              return items.length ? (
                <optgroup key={label} label={label}>
                  {items.map((t) => (
                    <option key={key(t)} value={key(t)}>
                      {t.label}
                    </option>
                  ))}
                </optgroup>
              ) : null;
            })}
          </select>
        </Field>
        {chosen?.type === "knowledge" ? (
          <div className="grid gap-4 sm:grid-cols-[1fr_8rem]">
            <Field label="Collections" htmlFor="run-scope">
              <select id="run-scope" className="select" value={scope} onChange={(e) => setScope(e.target.value)}>
                <option value="all">All collections</option>
                {collections.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.name}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Passages" htmlFor="run-k">
              <input id="run-k" className="input" inputMode="numeric" value={k} onChange={(e) => setK(e.target.value)} />
            </Field>
          </div>
        ) : null}
        {chosen && chosen.type !== "knowledge" && (models.data?.models.length || model) ? (
          <Field
            label="Model"
            htmlFor="run-model"
            hint={chosen.type === "agent" ? "The local model uses the agent's own model setting; an external model replaces it for this run." : "Which model answers the cases."}
          >
            <WorkspaceModelSelect id="run-model" value={model} onChange={setModel} models={models.data} localHint={chosen.type === "agent" ? "The agent's own model" : "Local model"} />
          </Field>
        ) : null}
        <Field
          label="Baseline"
          htmlFor="run-baseline"
          hint="The run is compared with an earlier run of this dataset and flagged as a regression if a passing case now fails or the pass rate or mean score drops by more than 5 points."
        >
          <select id="run-baseline" className="select" value={baseline} onChange={(e) => setBaseline(e.target.value)}>
            <option value="">Automatic: the latest finished run with the same target</option>
            {baselines.map((r) => (
              <option key={r.id} value={r.id}>
                {r.target_label} · {pct(r.metrics.pass_rate)} · {formatDateTime(r.created_at)}
              </option>
            ))}
          </select>
        </Field>
        <label className="flex items-start gap-2 text-sm">
          <input type="checkbox" className="mt-0.5 h-4 w-4 accent-[var(--accent)]" checked={judge} onChange={(e) => setJudge(e.target.checked)} />
          <span>
            Use the LLM judge
            <span className="block text-xs text-muted">
              The local model scores each answer from 1 to 5 against the expected answer and rubric. Slower, and it uses tokens from your daily
              allowance.
            </span>
          </span>
        </label>
        <Field label="Name (optional)" htmlFor="run-name">
          <input id="run-name" className="input" value={name} maxLength={200} onChange={(e) => setName(e.target.value)} placeholder={chosen ? `${dataset?.name ?? ""} · ${chosen.label}` : ""} />
        </Field>
        {error ? <Alert kind="danger">{error}</Alert> : null}
        <div className="flex justify-end gap-2">
          <button type="button" className="btn btn-secondary" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <SubmitButton busy={busy} disabled={!chosen || !dataset}>
            Start run
          </SubmitButton>
        </div>
      </form>
      {ack.dialog}
    </Dialog>
  );
}
