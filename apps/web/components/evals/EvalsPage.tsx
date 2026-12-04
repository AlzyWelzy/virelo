// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, errorMessage } from "@/lib/api";
import { useRouteWorkspace } from "@/lib/app-context";
import { canWrite, isActiveJob, type EvalDataset, type EvalRun, type Workspace } from "@/lib/types";
import { TopBar } from "../AppShell";
import { IconFlask, IconPlus } from "../icons";
import { Alert, ConfirmDialog, Dialog, EmptyState, ErrorState, Field, PageHeader, SubmitButton, Tabs } from "../ui";
import { DatasetView } from "./DatasetView";
import { CompareView, RunDetail, RunsList } from "./RunViews";
import { StartRunDialog } from "./StartRunDialog";
import { pct } from "./shared";

/* ------------------------------------------------------------------ create / rename a dataset */

function DatasetDialog({ open, workspaceId, editing, onClose, onSaved }: {
  open: boolean;
  workspaceId: string;
  editing: EvalDataset | null;
  onClose: () => void;
  onSaved: (d: EvalDataset) => void;
}) {
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!open) return;
    setName(editing?.name ?? "");
    setDescription(editing?.description ?? "");
    setBusy(false);
    setError(null);
  }, [open, editing]);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const n = name.trim();
    if (!n) return;
    setBusy(true);
    setError(null);
    try {
      const body = { name: n, description: description.trim() };
      const d = editing
        ? await api<EvalDataset>(`/evals/datasets/${editing.id}`, { method: "PATCH", body })
        : await api<EvalDataset>(`/workspaces/${workspaceId}/evals/datasets`, { body });
      onSaved(d);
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
      title={editing ? "Rename dataset" : "New dataset"}
      description={editing ? undefined : "A set of test cases: prompts, expected answers and checks."}
    >
      <form onSubmit={submit} className="flex flex-col gap-4 pb-1">
        {error ? <Alert kind="danger">{error}</Alert> : null}
        <Field label="Name" htmlFor="ds-name">
          <input id="ds-name" className="input" value={name} maxLength={200} onChange={(e) => setName(e.target.value)} required autoFocus placeholder="e.g. Support answers" />
        </Field>
        <Field label="Description (optional)" htmlFor="ds-desc">
          <textarea id="ds-desc" className="textarea min-h-20" value={description} maxLength={4000} onChange={(e) => setDescription(e.target.value)} />
        </Field>
        <div className="flex justify-end gap-2">
          <button type="button" className="btn btn-secondary" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <SubmitButton busy={busy} disabled={!name.trim()}>
            {editing ? "Save" : "Create dataset"}
          </SubmitButton>
        </div>
      </form>
    </Dialog>
  );
}

/* ------------------------------------------------------------------ page */

type Tab = "datasets" | "runs";

function EvalsView({ ws }: { ws: Workspace }) {
  const writable = canWrite(ws.role);
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const runId = params.get("run");
  const cmpA = params.get("a");
  const cmpB = params.get("b");
  const tab: Tab = runId || (cmpA && cmpB) || params.get("tab") === "runs" ? "runs" : "datasets";
  const selectedId = params.get("d");

  const go = useCallback(
    (q: Record<string, string>) => {
      const s = new URLSearchParams(q).toString();
      router.push(s ? `${pathname}?${s}` : pathname, { scroll: false });
    },
    [router, pathname],
  );

  const [datasets, setDatasets] = useState<EvalDataset[] | null>(null);
  const [dsError, setDsError] = useState<string | null>(null);
  const [runs, setRuns] = useState<EvalRun[] | null>(null);
  const [runsError, setRunsError] = useState<string | null>(null);
  const [dialog, setDialog] = useState<{ editing: EvalDataset | null } | null>(null);
  const [deleting, setDeleting] = useState<EvalDataset | null>(null);
  const [starting, setStarting] = useState<EvalDataset | null>(null);

  const loadDatasets = useCallback(async () => {
    try {
      setDatasets(await api<EvalDataset[]>(`/workspaces/${ws.id}/evals/datasets`));
      setDsError(null);
    } catch (e) {
      setDsError(errorMessage(e));
    }
  }, [ws.id]);
  const loadRuns = useCallback(async () => {
    try {
      setRuns(await api<EvalRun[]>(`/workspaces/${ws.id}/evals/runs`));
      setRunsError(null);
    } catch (e) {
      setRunsError(errorMessage(e));
    }
  }, [ws.id]);
  useEffect(() => {
    void loadDatasets();
    void loadRuns();
  }, [loadDatasets, loadRuns]);

  const refreshAll = useCallback(() => {
    void loadRuns();
    void loadDatasets();
  }, [loadRuns, loadDatasets]);

  const selected = datasets?.find((d) => d.id === selectedId) ?? datasets?.[0] ?? null;
  const onCount = useCallback(
    (n: number) => setDatasets((ds) => ds?.map((d) => (d.id === selected?.id && d.case_count !== n ? { ...d, case_count: n } : d)) ?? null),
    [selected?.id],
  );
  const activeRuns = runs?.filter((r) => isActiveJob(r.status)).length ?? 0;

  return (
    <div className="mx-auto flex w-full max-w-6xl flex-col gap-5 px-4 py-6 sm:px-6 sm:py-8">
      <PageHeader
        title="Evaluations"
        description="Test the chat agent, a specialist, your custom agents or knowledge search against your own cases, score the answers, and catch regressions when models or prompts change."
        actions={
          writable ? (
            <button type="button" className="btn btn-primary" onClick={() => setDialog({ editing: null })}>
              <IconPlus size={16} />
              New dataset
            </button>
          ) : null
        }
      />

      <Tabs<Tab>
        idBase="evals-tab"
        label="Evaluation views"
        value={tab}
        onChange={(t) => go(t === "runs" ? { tab: "runs" } : selected ? { d: selected.id } : {})}
        tabs={[
          { value: "datasets", label: `Datasets${datasets ? ` (${datasets.length})` : ""}` },
          { value: "runs", label: `Runs${activeRuns ? ` · ${activeRuns} active` : ""}` },
        ]}
      />

      {tab === "datasets" ? (
        dsError && !datasets ? (
          <div className="card">
            <ErrorState title="Couldn't load datasets" message={dsError} onRetry={() => void loadDatasets()} />
          </div>
        ) : !datasets ? (
          <div className="grid gap-4 md:grid-cols-[16rem_minmax(0,1fr)]" aria-hidden="true">
            <div className="skeleton h-48" />
            <div className="skeleton h-72" />
          </div>
        ) : datasets.length === 0 ? (
          <div className="card">
            <EmptyState
              icon={<IconFlask size={22} />}
              title="No datasets yet"
              action={
                writable ? (
                  <button type="button" className="btn btn-primary" onClick={() => setDialog({ editing: null })}>
                    <IconPlus size={16} />
                    New dataset
                  </button>
                ) : null
              }
            >
              {writable ? "Create a dataset, add cases or import JSONL, then run it against an assistant." : "Members of this workspace can create datasets."}
            </EmptyState>
          </div>
        ) : (
          <div className="grid gap-4 md:grid-cols-[16rem_minmax(0,1fr)]">
            <nav aria-label="Datasets">
              <ul className="m-0 flex list-none flex-col gap-1 p-0">
                {datasets.map((d) => {
                  const active = d.id === selected?.id;
                  return (
                    <li key={d.id}>
                      <button
                        type="button"
                        aria-current={active ? "true" : undefined}
                        onClick={() => go({ d: d.id })}
                        className={`w-full cursor-pointer rounded-lg px-3 py-2 text-left text-sm ${active ? "bg-accent-soft text-accent-soft-fg" : "hover:bg-surface-3"}`}
                      >
                        <span className="block truncate font-medium">{d.name}</span>
                        <span className="block text-xs text-muted">
                          {d.case_count ?? 0} case{d.case_count === 1 ? "" : "s"}
                          {d.last_run?.status === "succeeded" ? ` · last ${pct(d.last_run.pass_rate)}` : ""}
                          {d.last_run?.regression ? " · regression" : ""}
                        </span>
                      </button>
                    </li>
                  );
                })}
              </ul>
            </nav>
            {selected ? (
              <DatasetView
                key={selected.id}
                dataset={selected}
                writable={writable}
                onChanged={onCount}
                onEdit={() => setDialog({ editing: selected })}
                onDelete={() => setDeleting(selected)}
                onRun={() => setStarting(selected)}
                onOpenRun={(id) => go({ run: id })}
              />
            ) : null}
          </div>
        )
      ) : cmpA && cmpB ? (
        <CompareView key={`${cmpA}-${cmpB}`} aId={cmpA} bId={cmpB} onBack={() => go({ run: cmpB })} onOpenRun={(id) => go({ run: id })} />
      ) : runId ? (
        <RunDetail
          key={runId}
          runId={runId}
          writable={writable}
          otherRuns={runs ?? []}
          onBack={() => go({ tab: "runs" })}
          onCompare={(other) => go({ a: other, b: runId })}
          onDeleted={() => {
            refreshAll();
            go({ tab: "runs" });
          }}
          onChanged={refreshAll}
        />
      ) : (
        <div className="card overflow-hidden">
          <RunsList runs={runs} error={runsError} onRetry={() => void loadRuns()} onOpen={(id) => go({ run: id })} onFinished={refreshAll} />
        </div>
      )}

      <DatasetDialog
        open={dialog !== null}
        workspaceId={ws.id}
        editing={dialog?.editing ?? null}
        onClose={() => setDialog(null)}
        onSaved={(d) => {
          setDatasets((ds) => {
            const list = ds ?? [];
            const prev = list.find((x) => x.id === d.id);
            if (prev) return list.map((x) => (x.id === d.id ? { ...prev, name: d.name, description: d.description } : x));
            return [{ ...d, case_count: 0, last_run: null }, ...list];
          });
          if (!dialog?.editing) go({ d: d.id });
        }}
      />
      <StartRunDialog
        open={starting !== null}
        workspaceId={ws.id}
        dataset={starting}
        runs={runs ?? []}
        onClose={() => setStarting(null)}
        onStarted={(r) => {
          setRuns((rs) => [r, ...(rs ?? [])]);
          void loadDatasets();
          go({ run: r.id });
        }}
      />
      <ConfirmDialog
        open={deleting !== null}
        onClose={() => setDeleting(null)}
        danger
        title="Delete dataset?"
        confirmLabel="Delete dataset"
        onConfirm={async () => {
          if (!deleting) return;
          await api(`/evals/datasets/${deleting.id}`, { method: "DELETE" });
          const gone = deleting.id;
          setDatasets((ds) => ds?.filter((d) => d.id !== gone) ?? null);
          setRuns((rs) => rs?.filter((r) => r.dataset_id !== gone) ?? null);
          go({});
        }}
      >
        <span className="font-semibold text-fg">{deleting?.name}</span>, its cases and every run of it will be deleted. This is written to the audit log.
      </ConfirmDialog>
    </div>
  );
}

export function EvalsPage({ workspaceId }: { workspaceId: string }) {
  const ws = useRouteWorkspace(workspaceId);
  return (
    <>
      <TopBar title={ws ? `${ws.name} · Evaluations` : "Evaluations"} />
      {ws ? (
        <div className="scroll-thin min-h-0 flex-1 overflow-y-auto">
          <EvalsView key={ws.id} ws={ws} />
        </div>
      ) : (
        <EmptyState
          className="flex-1"
          icon={<IconFlask size={22} />}
          title="Workspace not found"
          action={
            <Link href="/" className="btn btn-primary">
              Back to chat
            </Link>
          }
        >
          It may have been deleted, or you&apos;re no longer a member.
        </EmptyState>
      )}
    </>
  );
}
