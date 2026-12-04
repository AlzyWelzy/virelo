// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api, errorMessage } from "@/lib/api";
import { formatNumber } from "@/lib/format";
import type { KnowledgeChunk, KnowledgeDocument } from "@/lib/types";
import { IconDownload, IconExternal } from "../icons";
import { CommentsPanel } from "../collab/Comments";
import { Alert, Dialog, ErrorState, LoadingState, Tabs } from "../ui";
import { DocStatusBadge, isHttpUrl } from "./shared";

const PAGE_SIZE = 50;
const LOCATION_KEYS = ["page", "slide", "sheet", "heading"] as const;

function chunkLocation(meta: KnowledgeChunk["meta"]): string {
  if (!meta) return "";
  return LOCATION_KEYS.filter((k) => meta[k] !== undefined && meta[k] !== null && meta[k] !== "")
    .map((k) => `${k} ${String(meta[k])}`)
    .join(" · ");
}

/** Read-only view of a document's indexed chunks, loaded 50 at a time. */
export function ChunkViewer({ documentId, workspaceId, highlightComment = null, onClose }: {
  documentId: string | null;
  workspaceId: string;
  highlightComment?: string | null;
  onClose: () => void;
}) {
  const [tab, setTab] = useState<"chunks" | "comments">("chunks");
  useEffect(() => setTab(highlightComment ? "comments" : "chunks"), [documentId, highlightComment]);
  const [doc, setDoc] = useState<KnowledgeDocument | null>(null);
  const [chunks, setChunks] = useState<KnowledgeChunk[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [hasMore, setHasMore] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [moreError, setMoreError] = useState<string | null>(null);
  const req = useRef(0);

  const load = useCallback(async () => {
    if (!documentId) return;
    const id = ++req.current;
    setDoc(null);
    setChunks(null);
    setError(null);
    setMoreError(null);
    try {
      const [d, c] = await Promise.all([
        api<KnowledgeDocument>(`/knowledge/documents/${documentId}`),
        api<KnowledgeChunk[]>(`/knowledge/documents/${documentId}/chunks?offset=0&limit=${PAGE_SIZE}`),
      ]);
      if (id !== req.current) return;
      setDoc(d);
      setChunks(c);
      setHasMore(c.length >= PAGE_SIZE);
    } catch (e) {
      if (id === req.current) setError(errorMessage(e));
    }
  }, [documentId]);

  useEffect(() => {
    load();
  }, [load]);

  const loadMore = async () => {
    if (!documentId || !chunks) return;
    const id = req.current;
    setLoadingMore(true);
    setMoreError(null);
    try {
      const c = await api<KnowledgeChunk[]>(`/knowledge/documents/${documentId}/chunks?offset=${chunks.length}&limit=${PAGE_SIZE}`);
      if (id !== req.current) return;
      setChunks((cur) => [...(cur ?? []), ...c]);
      setHasMore(c.length >= PAGE_SIZE);
    } catch (e) {
      if (id === req.current) setMoreError(errorMessage(e));
    } finally {
      setLoadingMore(false);
    }
  };

  return (
    <Dialog
      open={documentId !== null}
      onClose={onClose}
      wide
      title={<span className="break-words">{doc?.title ?? "Document"}</span>}
      description={
        doc ? (
          <span className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <DocStatusBadge status={doc.status} />
            <span>{formatNumber(doc.chunk_count)} chunks</span>
            {doc.version > 1 ? <span>Version {doc.version}</span> : null}
            {isHttpUrl(doc.source_url) ? (
              <a href={doc.source_url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1">
                Source page <IconExternal size={13} />
              </a>
            ) : null}
            {doc.asset_id ? (
              <a href={`/api/assets/${doc.asset_id}/content?download=true`} className="inline-flex items-center gap-1">
                Original file <IconDownload size={13} />
              </a>
            ) : null}
          </span>
        ) : undefined
      }
      footer={
        <button type="button" className="btn btn-secondary" onClick={onClose}>
          Close
        </button>
      }
    >
      {error ? (
        <ErrorState title="Couldn't load this document" message={error} onRetry={load} className="py-6" />
      ) : !doc || !chunks ? (
        <LoadingState label="Loading chunks…" />
      ) : (
        <div className="flex flex-col gap-3">
          <Tabs
            tabs={[
              { value: "chunks", label: "Chunks" },
              { value: "comments", label: "Comments" },
            ]}
            value={tab}
            onChange={setTab}
            label="Document view"
            idBase="doc-view"
          />
          <div id="doc-view-panel" role="tabpanel" aria-labelledby={`doc-view-tab-${tab}`} className="flex flex-col gap-3">
          {tab === "comments" ? (
            <CommentsPanel
              workspaceId={workspaceId}
              targetType="knowledge_document"
              targetId={doc.id}
              highlightId={highlightComment}
              emptyHint="Start a thread about this document. Mention a member with @ to notify them."
            />
          ) : (
          <>
          {doc.status === "failed" && doc.error ? <Alert kind="danger" title="Indexing failed">{doc.error}</Alert> : null}
          {chunks.length === 0 ? (
            <p className="rounded-xl border border-dashed border-border-strong px-4 py-8 text-center text-sm text-muted">
              {doc.status === "ready" ? "This document produced no text to index." : "No chunks yet. They appear once indexing finishes."}
            </p>
          ) : (
            <ol className="flex flex-col gap-2" aria-label="Chunks">
              {chunks.map((c) => {
                const loc = chunkLocation(c.meta);
                return (
                  <li key={String(c.id)} className="rounded-xl border border-border bg-surface-2 p-3">
                    <div className="mb-1.5 flex items-center gap-2 text-xs text-muted">
                      <span className="badge">#{c.seq + 1}</span>
                      {loc ? <span className="truncate">{loc}</span> : null}
                    </div>
                    <p className="whitespace-pre-wrap break-words text-sm">{c.text}</p>
                  </li>
                );
              })}
            </ol>
          )}
          {hasMore || moreError ? (
            <div className="flex flex-col items-center gap-2 pt-1">
              {moreError ? <p className="text-sm text-danger">{moreError}</p> : null}
              <button type="button" className="btn btn-secondary btn-sm" onClick={loadMore} disabled={loadingMore} aria-busy={loadingMore}>
                {loadingMore ? <span className="spinner" aria-hidden="true" /> : null}
                Load more
              </button>
            </div>
          ) : null}
          </>
          )}
          </div>
        </div>
      )}
    </Dialog>
  );
}
