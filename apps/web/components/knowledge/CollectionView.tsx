// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, errorMessage } from "@/lib/api";
import { formatDateTime, formatNumber, relativeTime } from "@/lib/format";
import { useJobStream } from "@/lib/jobs";
import { isIndexing, type Job, type KnowledgeCollection, type KnowledgeDocument } from "@/lib/types";
import type { UploadItem } from "../files/Uploads";
import { UploadList } from "../files/Uploads";
import { IconBook, IconDots, IconExternal, IconFile, IconList, IconPencil, IconPlus, IconRefresh, IconTrash } from "../icons";
import { Alert, ConfirmDialog, DropdownMenu, EmptyState, ErrorState, ProgressBar } from "../ui";
import { AddDocumentDialog, type AddedDocument } from "./AddDocumentDialog";
import { DocStatusBadge, isHttpUrl } from "./shared";

export type UploadTarget = { collectionId: string; collectionName: string };

const POLL_MS = 4000;

/** Finished ingest jobs by id: the final job, or null if it no longer exists. */
type Finished = Map<string, Job | null>;

/* ------------------------------------------------------------------ status cell */

function StatusCell({ doc, finished, onJobFinished }: {
  doc: KnowledgeDocument;
  finished: Finished;
  onJobFinished: (docId: string, jobId: string, job: Job | null) => void;
}) {
  const jobId = doc.meta?.job_id ?? null;
  const live = isIndexing(doc.status) && jobId && !finished.has(jobId) ? jobId : null;
  const job = useJobStream(live, (j) => {
    if (live) onJobFinished(doc.id, live, j);
  });

  if (live) {
    const running = job?.status === "running";
    const pct = job && running ? Math.round(job.progress * 100) : null;
    const note = typeof job?.output?.note === "string" ? job.output.note : "";
    return (
      <div className="flex min-w-[9rem] flex-col gap-1.5">
        <span>{running ? <span className="badge badge-info">Processing</span> : <span className="badge">Queued</span>}</span>
        <ProgressBar value={running ? (job?.progress ?? 0) : null} label={`Indexing ${doc.title}`} />
        <span className="text-xs text-muted">
          {pct !== null ? `${pct}%` : "Waiting for a worker…"}
          {note ? ` · ${note}` : ""}
        </span>
      </div>
    );
  }

  // The job ended but the document never left "processing" (e.g. the worker crashed): show the job's outcome.
  const ended = jobId ? finished.get(jobId) : undefined;
  if (isIndexing(doc.status) && ended && ended.status !== "succeeded") {
    return (
      <div className="flex min-w-[9rem] flex-col gap-1">
        <span>
          <span className="badge badge-danger">Failed</span>
        </span>
        <span className="line-clamp-3 text-xs text-danger" title={ended.error ?? undefined}>
          {ended.error || `The indexing job was ${ended.status}.`}
        </span>
      </div>
    );
  }

  return (
    <div className="flex min-w-[9rem] flex-col gap-1">
      <span>
        <DocStatusBadge status={doc.status} />
      </span>
      {doc.status === "failed" && doc.error ? (
        <span className="line-clamp-3 text-xs text-danger" title={doc.error}>
          {doc.error}
        </span>
      ) : null}
    </div>
  );
}

/* ------------------------------------------------------------------ view */

export function CollectionView({ workspaceId, collection, writable, lastAdded, uploads, onUpload, onDocCount, onEdit, onDelete, onView }: {
  workspaceId: string;
  collection: KnowledgeCollection;
  writable: boolean;
  /** A document added from outside this view (an upload finishing); merged when it belongs here. */
  lastAdded: { doc: KnowledgeDocument; n: number } | null;
  uploads: {
    items: UploadItem<UploadTarget>[];
    cancel: (key: string) => void;
    retry: (key: string) => void;
    dismiss: (key: string) => void;
    clearFinished: () => void;
  };
  onUpload: (files: File[]) => void;
  onDocCount: (collectionId: string, count: number) => void;
  onEdit: () => void;
  onDelete: () => void;
  onView: (documentId: string) => void;
}) {
  const [docs, setDocs] = useState<KnowledgeDocument[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [deleting, setDeleting] = useState<KnowledgeDocument | null>(null);
  const [reindexing, setReindexing] = useState<string | null>(null);
  const [finished, setFinished] = useState<Finished>(() => new Map());
  const req = useRef(0);
  const colId = collection.id;

  const fetchDocs = useCallback(() => api<KnowledgeDocument[]>(`/knowledge/${colId}/documents`), [colId]);

  const load = useCallback(async () => {
    const id = ++req.current;
    setError(null);
    setDocs(null);
    try {
      const list = await fetchDocs();
      if (id === req.current) setDocs(list);
    } catch (e) {
      if (id === req.current) setError(errorMessage(e));
    }
  }, [fetchDocs]);

  useEffect(() => {
    load();
  }, [load]);

  const upsert = useCallback((d: KnowledgeDocument) => {
    setDocs((list) => (list ? [d, ...list.filter((x) => x.id !== d.id)].sort((a, b) => (b.created_at ?? "").localeCompare(a.created_at ?? "")) : list));
  }, []);

  useEffect(() => {
    if (lastAdded && lastAdded.doc.collection_id === colId) upsert(lastAdded.doc);
  }, [lastAdded, colId, upsert]);

  const count = docs?.length;
  useEffect(() => {
    if (count !== undefined) onDocCount(colId, count);
  }, [count, colId, onDocCount]);

  // Documents still indexing without a job to follow (or whose job already ended) are refreshed by polling.
  const needsPoll = useMemo(
    () =>
      (docs ?? []).some((d) => {
        if (!isIndexing(d.status)) return false;
        const jid = d.meta?.job_id;
        if (!jid) return true;
        if (!finished.has(jid)) return false;
        return finished.get(jid)?.status === "succeeded";
      }),
    [docs, finished],
  );
  useEffect(() => {
    if (!needsPoll) return;
    const t = setInterval(async () => {
      const id = req.current;
      try {
        const list = await fetchDocs();
        if (id === req.current) setDocs(list);
      } catch {
        /* transient: try again next tick */
      }
    }, POLL_MS);
    return () => clearInterval(t);
  }, [needsPoll, fetchDocs]);

  const onJobFinished = useCallback(
    async (docId: string, jobId: string, job: Job | null) => {
      setFinished((m) => new Map(m).set(jobId, job));
      try {
        upsert(await api<KnowledgeDocument>(`/knowledge/documents/${docId}`));
      } catch {
        /* deleted meanwhile, or transient; the poll or a reload settles it */
      }
    },
    [upsert],
  );

  const reindex = async (d: KnowledgeDocument) => {
    setReindexing(d.id);
    setActionError(null);
    try {
      const r = await api<{ ok: boolean; job_id: string }>(`/knowledge/documents/${d.id}/reindex`, { method: "POST" });
      upsert({ ...d, status: "pending", error: "", version: d.version + 1, meta: { ...(d.meta ?? {}), job_id: r.job_id } });
    } catch (e) {
      setActionError(`${d.title}: ${errorMessage(e)}`);
    } finally {
      setReindexing(null);
    }
  };

  const onAdded = (d: AddedDocument) => {
    const { job_id, ...doc } = d;
    upsert(job_id && !doc.meta?.job_id ? { ...doc, meta: { ...(doc.meta ?? {}), job_id } } : doc);
  };

  const existingAssetIds = useMemo(() => new Set((docs ?? []).map((d) => d.asset_id).filter((x): x is string => !!x)), [docs]);
  const indexingCount = (docs ?? []).filter((d) => isIndexing(d.status)).length;

  return (
    <section className="card min-w-0" aria-labelledby="kb-col-title">
      <div className="flex flex-col gap-3 border-b border-border px-5 py-4 sm:flex-row sm:items-start sm:justify-between">
        <div className="min-w-0">
          <h2 id="kb-col-title" className="break-words text-lg font-semibold">
            {collection.name}
          </h2>
          {collection.description ? <p className="mt-0.5 whitespace-pre-line break-words text-sm text-muted">{collection.description}</p> : null}
          <p className="mt-1 text-xs text-subtle">
            {docs ? `${formatNumber(docs.length)} document${docs.length === 1 ? "" : "s"}` : "…"}
            {indexingCount ? ` · ${indexingCount} indexing` : ""}
          </p>
        </div>
        {writable ? (
          <div className="flex shrink-0 items-center gap-1.5">
            <button type="button" className="btn btn-primary" onClick={() => setAdding(true)}>
              <IconPlus size={16} /> Add documents
            </button>
            <DropdownMenu label={`Actions for ${collection.name}`} align="right" triggerClassName="icon-btn h-9 w-9" trigger={<IconDots size={18} />}>
              {(close) => (
                <>
                  <button
                    type="button"
                    role="menuitem"
                    className="menu-item"
                    onClick={() => {
                      close();
                      onEdit();
                    }}
                  >
                    <IconPencil size={15} /> Edit collection
                  </button>
                  <button
                    type="button"
                    role="menuitem"
                    className="menu-item menu-item-danger"
                    onClick={() => {
                      close();
                      onDelete();
                    }}
                  >
                    <IconTrash size={15} /> Delete collection
                  </button>
                </>
              )}
            </DropdownMenu>
          </div>
        ) : null}
      </div>

      <div className="flex flex-col gap-4 p-4 sm:p-5">
        <UploadList
          title="Uploading to this collection"
          items={uploads.items}
          onCancel={uploads.cancel}
          onRetry={uploads.retry}
          onDismiss={uploads.dismiss}
          onClearFinished={uploads.clearFinished}
          describe={(i) => (i.status === "finishing" ? "Adding to the collection…" : null)}
        />
        {actionError ? (
          <Alert
            kind="danger"
            action={
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => setActionError(null)}>
                Dismiss
              </button>
            }
          >
            {actionError}
          </Alert>
        ) : null}

        {error ? (
          <ErrorState title="Couldn't load documents" message={error} onRetry={load} className="py-6" />
        ) : docs === null ? (
          <div className="space-y-2" role="status" aria-label="Loading documents">
            {[0, 1, 2].map((i) => (
              <div key={i} className="skeleton h-12" />
            ))}
          </div>
        ) : docs.length === 0 ? (
          <EmptyState
            icon={<IconBook size={22} />}
            title="No documents yet"
            className="rounded-xl border border-dashed border-border-strong"
            action={
              writable ? (
                <button type="button" className="btn btn-primary" onClick={() => setAdding(true)}>
                  <IconPlus size={16} /> Add documents
                </button>
              ) : undefined
            }
          >
            {writable
              ? "Add files from this workspace, upload new ones, or index a web page. They become searchable once indexed."
              : "Nobody has added documents to this collection yet."}
          </EmptyState>
        ) : (
          <div className="overflow-hidden rounded-xl border border-border">
            <div className="overflow-x-auto">
              <table className="table">
                <thead>
                  <tr>
                    <th scope="col">Document</th>
                    <th scope="col">Status</th>
                    <th scope="col" className="text-right">
                      Chunks
                    </th>
                    <th scope="col" className="hidden lg:table-cell">
                      Added
                    </th>
                    <th scope="col" className="w-12">
                      <span className="sr-only">Actions</span>
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {docs.map((d) => (
                    <tr key={d.id}>
                      <td className="max-w-0 min-w-[12rem] w-full">
                        <button
                          type="button"
                          className="block w-full cursor-pointer truncate border-0 bg-transparent p-0 text-left font-medium text-fg hover:underline"
                          title={d.title}
                          onClick={() => onView(d.id)}
                        >
                          {d.title || "Untitled"}
                        </button>
                        <div className="mt-0.5 flex min-w-0 items-center gap-1 text-xs text-muted">
                          {isHttpUrl(d.source_url) ? (
                            <a href={d.source_url} target="_blank" rel="noopener noreferrer" className="inline-flex min-w-0 items-center gap-1">
                              <span className="truncate">{d.source_url.replace(/^https?:\/\//i, "")}</span>
                              <IconExternal size={12} className="shrink-0" />
                              <span className="sr-only">(opens in a new tab)</span>
                            </a>
                          ) : d.asset_id ? (
                            <span className="inline-flex items-center gap-1">
                              <IconFile size={12} /> Workspace file
                            </span>
                          ) : null}
                          <span className="lg:hidden" title={formatDateTime(d.created_at)}>
                            · {relativeTime(d.created_at)}
                          </span>
                        </div>
                      </td>
                      <td>
                        <StatusCell doc={d} finished={finished} onJobFinished={onJobFinished} />
                      </td>
                      <td className="text-right tabular-nums text-muted">{isIndexing(d.status) && !d.chunk_count ? "—" : formatNumber(d.chunk_count)}</td>
                      <td className="hidden whitespace-nowrap text-muted lg:table-cell" title={formatDateTime(d.created_at)}>
                        {relativeTime(d.created_at)}
                      </td>
                      <td>
                        <DropdownMenu label={`Actions for ${d.title}`} align="right" triggerClassName="icon-btn" trigger={reindexing === d.id ? <span className="spinner" aria-hidden="true" /> : <IconDots size={16} />}>
                          {(close) => (
                            <>
                              <button
                                type="button"
                                role="menuitem"
                                className="menu-item"
                                onClick={() => {
                                  close();
                                  onView(d.id);
                                }}
                              >
                                <IconList size={15} /> View chunks
                              </button>
                              {d.asset_id ? (
                                <a role="menuitem" className="menu-item" href={`/api/assets/${d.asset_id}/content?download=true`} onClick={close}>
                                  <IconFile size={15} /> Download original
                                </a>
                              ) : null}
                              {writable ? (
                                <>
                                  <button
                                    type="button"
                                    role="menuitem"
                                    className="menu-item"
                                    disabled={isIndexing(d.status) || reindexing === d.id}
                                    title={isIndexing(d.status) ? "Already being indexed" : undefined}
                                    onClick={() => {
                                      close();
                                      reindex(d);
                                    }}
                                  >
                                    <IconRefresh size={15} /> Reindex
                                  </button>
                                  <div className="menu-sep" />
                                  <button
                                    type="button"
                                    role="menuitem"
                                    className="menu-item menu-item-danger"
                                    onClick={() => {
                                      close();
                                      setDeleting(d);
                                    }}
                                  >
                                    <IconTrash size={15} /> Delete
                                  </button>
                                </>
                              ) : null}
                            </>
                          )}
                        </DropdownMenu>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </div>

      {writable ? (
        <AddDocumentDialog
          open={adding}
          onClose={() => setAdding(false)}
          workspaceId={workspaceId}
          collection={collection}
          existingAssetIds={existingAssetIds}
          onAdded={onAdded}
          onUpload={onUpload}
        />
      ) : null}
      <ConfirmDialog
        open={deleting !== null}
        onClose={() => setDeleting(null)}
        danger
        title="Remove document?"
        confirmLabel="Remove"
        onConfirm={async () => {
          if (!deleting) return;
          await api(`/knowledge/documents/${deleting.id}`, { method: "DELETE" });
          const gone = deleting.id;
          setDocs((list) => list?.filter((x) => x.id !== gone) ?? null);
        }}
      >
        <span className="font-semibold text-fg">{deleting?.title}</span> and its search index are removed from this collection.
        {deleting?.asset_id ? " The original file stays in Files." : ""}
      </ConfirmDialog>
    </section>
  );
}
