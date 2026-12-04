// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { api, errorMessage } from "@/lib/api";
import { formatBytes } from "@/lib/format";
import type { AttachmentPart } from "@/lib/types";
import { hostOf, type SearchResults, type Source } from "@/lib/workspaceui";
import { IconBook, IconExternal, IconFile, IconGlobe, IconImage, IconMusic, IconVideo } from "../icons";

const chip =
  "inline-flex max-w-full items-center gap-1.5 rounded-full border border-border bg-surface px-2.5 py-1 text-xs text-fg no-underline hover:border-accent hover:bg-surface-2 focus-visible:outline-2";

/** Opens a knowledge document by title: the tool result names documents, not ids, so look it up first. */
function KnowledgeChip({ source, workspaceId }: { source: Extract<Source, { kind: "knowledge" }>; workspaceId: string | null }) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const label = source.location ? `${source.title} · ${source.location}` : source.title;
  const open = async () => {
    if (!workspaceId || busy) return;
    setBusy(true);
    setError(null);
    try {
      const r = await api<SearchResults>(
        `/workspaces/${workspaceId}/search?types=documents&limit=10&q=${encodeURIComponent(source.title.slice(0, 200))}`,
      );
      const docs = r.results.documents ?? [];
      const doc = docs.find((d) => d.title === source.title) ?? docs[0];
      if (doc) router.push(`/w/${workspaceId}/knowledge?c=${encodeURIComponent(doc.collection_id)}&doc=${encodeURIComponent(doc.id)}`);
      else setError("This document is no longer in the knowledge base.");
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <span className="inline-flex max-w-full flex-col">
      <button type="button" className={chip} onClick={open} disabled={!workspaceId} title={`Open ${label} in Knowledge`} aria-busy={busy}>
        {source.n !== null ? <span className="font-mono text-[0.7rem] text-muted">[{source.n}]</span> : null}
        <IconBook size={12} className="shrink-0 text-muted" />
        <span className="truncate">{label}</span>
        {busy ? <span className="spinner" aria-hidden="true" style={{ width: 10, height: 10 }} /> : null}
      </button>
      {error ? (
        <span className="mt-1 text-xs text-danger" role="alert">
          {error}
        </span>
      ) : null}
    </span>
  );
}

export function SourceChip({ source, workspaceId }: { source: Source; workspaceId: string | null }) {
  if (source.kind === "web") {
    return (
      <a href={source.url} target="_blank" rel="noopener noreferrer nofollow" className={chip} title={`${source.title}\n${source.url}`}>
        <IconGlobe size={12} className="shrink-0 text-muted" />
        <span className="truncate">
          <span className="font-medium">{hostOf(source.url)}</span>
          {source.title && source.title !== hostOf(source.url) ? <span className="text-muted"> · {source.title}</span> : null}
        </span>
        <IconExternal size={11} className="shrink-0 text-subtle" />
        <span className="sr-only">(opens in a new tab)</span>
      </a>
    );
  }
  if (source.kind === "knowledge") return <KnowledgeChip source={source} workspaceId={workspaceId} />;
  return (
    <span className={chip}>
      <IconFile size={12} className="shrink-0 text-muted" />
      <span className="truncate">{source.title}</span>
    </span>
  );
}

const SHOW = 6;

/** Citation chips under an answer: pages read, knowledge documents and search results the tools returned. */
export function Sources({ sources, workspaceId }: { sources: Source[]; workspaceId: string | null }) {
  const [all, setAll] = useState(false);
  if (!sources.length) return null;
  const shown = all ? sources : sources.slice(0, SHOW);
  return (
    <div className="mt-3">
      <div className="mb-1.5 text-xs font-semibold text-subtle" aria-hidden="true">
        Sources
      </div>
      <ul className="flex flex-wrap gap-1.5" aria-label="Sources">
        {shown.map((s, i) => (
          <li key={i} className="max-w-full sm:max-w-[20rem]">
            <SourceChip source={s} workspaceId={workspaceId} />
          </li>
        ))}
        {sources.length > SHOW ? (
          <li>
            <button type="button" className="btn btn-ghost btn-sm h-7 rounded-full px-2.5 text-xs" onClick={() => setAll((v) => !v)} aria-expanded={all}>
              {all ? "Show fewer" : `+${sources.length - SHOW} more`}
            </button>
          </li>
        ) : null}
      </ul>
    </div>
  );
}

function AttachmentIcon({ kind }: { kind: string }) {
  if (kind === "image") return <IconImage size={14} />;
  if (kind === "video") return <IconVideo size={14} />;
  if (kind === "audio") return <IconMusic size={14} />;
  return <IconFile size={14} />;
}

/** Files attached to a user message; each opens in Files. */
export function AttachmentChips({ files, workspaceId, align = "end" }: { files: AttachmentPart[]; workspaceId: string | null; align?: "start" | "end" }) {
  if (!files.length) return null;
  return (
    <ul className={`flex flex-wrap gap-1.5 ${align === "end" ? "justify-end" : ""}`} aria-label="Attached files">
      {files.map((f) => (
        <li key={f.id} className="max-w-full sm:max-w-[18rem]">
          <a
            href={workspaceId ? `/w/${workspaceId}/files?asset=${encodeURIComponent(f.id)}` : `/api/assets/${f.id}/content`}
            className="flex items-center gap-2 rounded-xl border border-border bg-surface px-3 py-2 text-sm text-fg no-underline hover:border-accent hover:bg-surface-2"
            title={f.name}
          >
            <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-accent-soft text-accent-soft-fg">
              <AttachmentIcon kind={f.kind} />
            </span>
            <span className="min-w-0">
              <span className="block truncate font-medium">{f.name}</span>
              <span className="block text-xs text-muted">{formatBytes(f.size_bytes)}</span>
            </span>
          </a>
        </li>
      ))}
    </ul>
  );
}
