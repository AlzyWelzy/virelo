// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useState, type FormEvent } from "react";
import { api, errorMessage } from "@/lib/api";
import type { KnowledgeCollection, SearchResponse } from "@/lib/types";
import { IconBook, IconExternal, IconSearch, IconX } from "../icons";
import { Alert, SubmitButton } from "../ui";
import { isHttpUrl } from "./shared";

/** Hybrid search across the workspace's collections, with citations and links back to the source. */
export function KnowledgeSearch({ workspaceId, collections, onOpenDocument }: {
  workspaceId: string;
  collections: KnowledgeCollection[];
  onOpenDocument: (documentId: string, collectionId: string) => void;
}) {
  const [query, setQuery] = useState("");
  const [scope, setScope] = useState("all");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [res, setRes] = useState<SearchResponse | null>(null);
  const names = new Map(collections.map((c) => [c.id, c.name]));

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const q = query.trim();
    if (!q) return;
    setBusy(true);
    setError(null);
    try {
      const scoped = scope !== "all" && collections.some((c) => c.id === scope);
      setRes(
        await api<SearchResponse>(`/workspaces/${workspaceId}/knowledge/search`, {
          body: { query: q, k: 10, ...(scoped ? { collection_ids: [scope] } : {}) },
        }),
      );
    } catch (err) {
      setError(errorMessage(err));
      setRes(null);
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="card" aria-labelledby="kb-search-title">
      <div className="border-b border-border px-5 py-4">
        <h2 id="kb-search-title" className="text-base font-semibold">
          Search
        </h2>
        <p className="mt-0.5 text-sm text-muted">Find passages across your indexed documents. Results cite where each passage came from.</p>
      </div>
      <div className="flex flex-col gap-4 p-5">
        <form onSubmit={submit} className="flex flex-col gap-2 sm:flex-row" role="search">
          <div className="relative flex-1">
            <label htmlFor="kb-query" className="sr-only">
              Search query
            </label>
            <IconSearch size={15} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-subtle" />
            <input
              id="kb-query"
              type="search"
              className="input pl-9"
              placeholder="Ask or search, e.g. “refund policy for annual plans”"
              value={query}
              maxLength={2000}
              onChange={(e) => setQuery(e.target.value)}
            />
          </div>
          <label htmlFor="kb-scope" className="sr-only">
            Collection to search
          </label>
          <select id="kb-scope" className="select sm:w-48" value={scope} onChange={(e) => setScope(e.target.value)}>
            <option value="all">All collections</option>
            {collections.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name}
              </option>
            ))}
          </select>
          <SubmitButton busy={busy} disabled={!query.trim()}>
            Search
          </SubmitButton>
        </form>

        {error ? <Alert kind="danger">{error}</Alert> : null}

        {res ? (
          <div aria-live="polite">
            <div className="mb-2 flex items-center justify-between gap-3">
              <p className="text-sm text-muted">
                {res.results.length === 0 ? (
                  <>No passages match “{res.query}”.</>
                ) : (
                  <>
                    {res.results.length} result{res.results.length === 1 ? "" : "s"} for “{res.query}”
                  </>
                )}
              </p>
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => setRes(null)}>
                <IconX size={14} /> Clear
              </button>
            </div>
            {res.results.length > 0 ? (
              <ol className="flex flex-col gap-2">
                {res.results.map((h, i) => (
                  <li key={`${h.chunk_id}-${i}`} className="rounded-xl border border-border bg-surface-2 p-3.5">
                    <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                      <span className="text-xs font-semibold text-subtle">[{i + 1}]</span>
                      <span className="min-w-0 flex-1 text-sm font-semibold">{h.citation || h.document_title}</span>
                      <span className="badge badge-accent" title="Relevance score">
                        <span className="sr-only">Score</span>
                        {Number.isFinite(h.score) ? h.score.toFixed(3) : "—"}
                      </span>
                    </div>
                    <p className="mt-1.5 line-clamp-5 whitespace-pre-wrap break-words text-sm text-muted">{h.text}</p>
                    <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-sm">
                      <button
                        type="button"
                        className="inline-flex cursor-pointer items-center gap-1 border-0 bg-transparent p-0 font-medium text-accent hover:text-accent-hover hover:underline"
                        onClick={() => onOpenDocument(h.document_id, h.collection_id)}
                      >
                        <IconBook size={14} /> Open document
                      </button>
                      {isHttpUrl(h.source_url) ? (
                        <a href={h.source_url} target="_blank" rel="noopener noreferrer" className="inline-flex min-w-0 items-center gap-1">
                          <span className="max-w-[18rem] truncate">{h.source_url.replace(/^https?:\/\//i, "")}</span>
                          <IconExternal size={13} className="shrink-0" />
                        </a>
                      ) : null}
                      {names.get(h.collection_id) ? <span className="text-xs text-muted">in {names.get(h.collection_id)}</span> : null}
                    </div>
                  </li>
                ))}
              </ol>
            ) : null}
          </div>
        ) : null}
      </div>
    </section>
  );
}
