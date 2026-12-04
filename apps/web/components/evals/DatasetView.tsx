// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useCallback, useEffect, useState } from "react";
import { api, errorMessage } from "@/lib/api";
import { relativeTime } from "@/lib/format";
import type { EvalCase, EvalDataset } from "@/lib/types";
import { IconDownload, IconFlask, IconPencil, IconPlus, IconTrash, IconUpload } from "../icons";
import { Alert, ConfirmDialog, EmptyState, ErrorState } from "../ui";
import { CaseDialog } from "./CaseDialog";
import { ImportDialog } from "./ImportDialog";
import { RegressionBadge, RunStatusBadge, describeCheck, pct } from "./shared";

export function DatasetView({ dataset, writable, onChanged, onEdit, onDelete, onRun, onOpenRun }: {
  dataset: EvalDataset;
  writable: boolean;
  /** Case count changed (added, deleted, imported). */
  onChanged: (count: number) => void;
  onEdit: () => void;
  onDelete: () => void;
  onRun: () => void;
  onOpenRun: (runId: string) => void;
}) {
  const [cases, setCases] = useState<EvalCase[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [dialog, setDialog] = useState<{ editing: EvalCase | null } | null>(null);
  const [importing, setImporting] = useState(false);
  const [deleting, setDeleting] = useState<EvalCase | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      setCases(await api<EvalCase[]>(`/evals/datasets/${dataset.id}/cases?limit=500`));
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [dataset.id]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    if (cases) onChanged(cases.length);
  }, [cases, onChanged]);

  const last = dataset.last_run;

  return (
    <section className="card" aria-labelledby="ds-title">
      <div className="flex flex-col gap-3 border-b border-border px-5 py-4 sm:flex-row sm:items-start sm:justify-between">
        <div className="min-w-0">
          <h2 id="ds-title" className="truncate text-base font-semibold">
            {dataset.name}
          </h2>
          {dataset.description ? <p className="mt-0.5 text-sm text-muted">{dataset.description}</p> : null}
          <p className="mt-1 flex flex-wrap items-center gap-2 text-xs text-muted">
            <span>
              {cases ? cases.length : (dataset.case_count ?? 0)} case{(cases?.length ?? dataset.case_count) === 1 ? "" : "s"}
            </span>
            {last ? (
              <>
                <span aria-hidden="true">·</span>
                <button type="button" className="cursor-pointer rounded text-xs text-accent underline-offset-2 hover:underline" onClick={() => onOpenRun(last.id)}>
                  Last run {relativeTime(last.created_at)}
                </button>
                <RunStatusBadge status={last.status} />
                {last.pass_rate !== null && last.status === "succeeded" ? <span>{pct(last.pass_rate)} passed</span> : null}
                <RegressionBadge regression={last.regression === true ? true : null} />
              </>
            ) : null}
          </p>
        </div>
        <div className="flex shrink-0 flex-wrap gap-1.5">
          {writable ? (
            <button type="button" className="btn btn-primary btn-sm" onClick={onRun} disabled={!cases?.length}>
              <IconFlask size={14} />
              Run
            </button>
          ) : null}
          <a className="btn btn-secondary btn-sm" href={`/api/evals/datasets/${dataset.id}/export`} download>
            <IconDownload size={14} />
            Export
          </a>
          {writable ? (
            <>
              <button type="button" className="btn btn-secondary btn-sm" onClick={() => setImporting(true)}>
                <IconUpload size={14} />
                Import
              </button>
              <button type="button" className="btn btn-ghost btn-sm" onClick={onEdit}>
                <IconPencil size={14} />
                Rename
              </button>
              <button type="button" className="btn btn-danger-ghost btn-sm" onClick={onDelete}>
                <IconTrash size={14} />
                Delete
              </button>
            </>
          ) : null}
        </div>
      </div>

      <div className="flex flex-col gap-3 p-5">
        {notice ? (
          <Alert
            kind="success"
            action={
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => setNotice(null)}>
                Dismiss
              </button>
            }
          >
            {notice}
          </Alert>
        ) : null}
        {writable ? (
          <div className="flex justify-end">
            <button type="button" className="btn btn-secondary btn-sm" onClick={() => setDialog({ editing: null })}>
              <IconPlus size={14} />
              Add case
            </button>
          </div>
        ) : null}
        {error && !cases ? (
          <ErrorState title="Couldn't load the cases" message={error} onRetry={() => void load()} />
        ) : !cases ? (
          <div className="flex flex-col gap-2" aria-hidden="true">
            {Array.from({ length: 4 }, (_, i) => (
              <div key={i} className="skeleton h-10" />
            ))}
          </div>
        ) : cases.length === 0 ? (
          <EmptyState icon={<IconFlask size={22} />} title="No cases yet">
            {writable ? "Add a case, or import a JSONL file with one case per line." : "Nobody has added cases to this dataset yet."}
          </EmptyState>
        ) : (
          <div className="scroll-thin overflow-x-auto">
            <table className="table min-w-[44rem]">
              <thead>
                <tr>
                  <th scope="col" className="w-10">
                    #
                  </th>
                  <th scope="col">Input</th>
                  <th scope="col">Expected</th>
                  <th scope="col">Checks</th>
                  <th scope="col">Tags</th>
                  {writable ? (
                    <th scope="col">
                      <span className="sr-only">Actions</span>
                    </th>
                  ) : null}
                </tr>
              </thead>
              <tbody>
                {cases.map((c, i) => (
                  <tr key={c.id}>
                    <td className="tabular-nums text-muted">{i + 1}</td>
                    <td className="max-w-[20rem]">
                      <div className="line-clamp-2 break-words" title={c.input}>
                        {c.input}
                      </div>
                    </td>
                    <td className="max-w-[12rem]">
                      <div className="truncate" title={c.expected}>
                        {c.expected || <span className="text-subtle">—</span>}
                      </div>
                    </td>
                    <td className="max-w-[16rem] text-xs">
                      {c.checks.length ? (
                        <ul className="m-0 list-none p-0">
                          {c.checks.slice(0, 3).map((k, j) => (
                            <li key={j} className="truncate" title={describeCheck(k)}>
                              {k.label || describeCheck(k)}
                            </li>
                          ))}
                          {c.checks.length > 3 ? <li className="text-muted">+{c.checks.length - 3} more</li> : null}
                        </ul>
                      ) : c.expected ? (
                        <span className="text-muted">contains the expected answer</span>
                      ) : (
                        <span className="text-subtle">{c.rubric ? "judge only" : "none"}</span>
                      )}
                    </td>
                    <td>
                      <span className="flex flex-wrap gap-1">
                        {c.tags.map((t) => (
                          <span key={t} className="badge">
                            {t}
                          </span>
                        ))}
                      </span>
                    </td>
                    {writable ? (
                      <td className="whitespace-nowrap text-right">
                        <button type="button" className="icon-btn" onClick={() => setDialog({ editing: c })} aria-label={`Edit case ${i + 1}`}>
                          <IconPencil size={15} />
                        </button>
                        <button type="button" className="icon-btn" onClick={() => setDeleting(c)} aria-label={`Delete case ${i + 1}`}>
                          <IconTrash size={15} />
                        </button>
                      </td>
                    ) : null}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <CaseDialog
        open={dialog !== null}
        datasetId={dataset.id}
        editing={dialog?.editing ?? null}
        onClose={() => setDialog(null)}
        onSaved={(c) =>
          setCases((cs) => {
            const list = cs ?? [];
            return list.some((x) => x.id === c.id) ? list.map((x) => (x.id === c.id ? c : x)) : [...list, c];
          })
        }
      />
      <ImportDialog
        open={importing}
        datasetId={dataset.id}
        datasetName={dataset.name}
        onClose={() => setImporting(false)}
        onImported={(n, replaced) => {
          setNotice(`Imported ${n} case${n === 1 ? "" : "s"}${replaced ? ", replacing the previous ones" : ""}.`);
          void load();
        }}
      />
      <ConfirmDialog
        open={deleting !== null}
        onClose={() => setDeleting(null)}
        danger
        title="Delete this case?"
        confirmLabel="Delete case"
        onConfirm={async () => {
          if (!deleting) return;
          await api(`/evals/cases/${deleting.id}`, { method: "DELETE" });
          const gone = deleting.id;
          setCases((cs) => (cs ?? []).filter((c) => c.id !== gone));
        }}
      >
        Results of earlier runs keep their copy of this case, but it will not be evaluated again.
      </ConfirmDialog>
    </section>
  );
}
