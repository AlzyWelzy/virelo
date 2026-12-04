// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { api, errorMessage } from "@/lib/api";
import { personLabel, type Lineage, type LineageNode } from "@/lib/collab";
import { formatDateTime } from "@/lib/format";
import { ASSET_KIND_LABELS, type Asset } from "@/lib/types";
import { IconBook } from "../icons";
import { ErrorState } from "../ui";
import { IconBranch } from "./icons";

const JOB_LABELS: Record<string, string> = {
  "workspace.export": "Workspace export",
  "workspace.import": "Workspace import",
};

function jobLabel(kind: string): string {
  return JOB_LABELS[kind] ?? kind.replace(/[._-]+/g, " ").replace(/^\w/, (c) => c.toUpperCase());
}

function AssetChip({ a, onOpen, current = false }: { a: Asset; onOpen: (a: Asset) => void; current?: boolean }) {
  if (current) {
    return (
      <span className="inline-flex max-w-full items-center gap-1.5 rounded-md bg-accent-soft px-2 py-1 text-sm font-semibold text-accent-soft-fg" aria-current="true">
        <span className="truncate">{a.name}</span>
        <span className="shrink-0 text-xs font-normal">(this file)</span>
      </span>
    );
  }
  return (
    <button
      type="button"
      className="inline-flex max-w-full items-center gap-1.5 rounded-md border border-border px-2 py-1 text-left text-sm hover:bg-surface-2"
      onClick={() => onOpen(a)}
      title={`Open ${a.name}`}
    >
      <span className="truncate">{a.name}</span>
      <span className="shrink-0 text-xs text-muted">{ASSET_KIND_LABELS[a.kind]}</span>
    </button>
  );
}

function Tree({ nodes, onOpen }: { nodes: LineageNode[]; onOpen: (a: Asset) => void }) {
  return (
    <ul className="flex flex-col gap-1.5 border-l border-border pl-3">
      {nodes.map((n) => (
        <li key={n.id}>
          <AssetChip a={n} onOpen={onOpen} />
          {n.source ? <span className="ml-2 text-xs text-muted">{n.source}</span> : null}
          {n.children.length ? (
            <div className="mt-1.5">
              <Tree nodes={n.children} onOpen={onOpen} />
            </div>
          ) : null}
        </li>
      ))}
    </ul>
  );
}

function provenanceEntries(p: Record<string, unknown> | null): [string, string][] {
  if (!p) return [];
  return Object.entries(p)
    .filter(([, v]) => v !== null && v !== undefined && v !== "")
    .slice(0, 12)
    .map(([k, v]) => [k.replace(/_/g, " "), typeof v === "string" ? v : JSON.stringify(v)]);
}

/** Where a file came from and what was made from it. Lineage never leaves the workspace. */
export function ProvenancePanel({ asset, onOpen }: { asset: Asset; onOpen: (a: Asset) => void }) {
  const [data, setData] = useState<Lineage | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    setData(null);
    try {
      setData(await api<Lineage>(`/assets/${asset.id}/lineage`));
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [asset.id]);

  useEffect(() => {
    load();
  }, [load]);

  if (error) return <ErrorState title="Couldn't load provenance" message={error} onRetry={load} />;
  if (!data)
    return (
      <div className="space-y-2" role="status" aria-label="Loading provenance">
        <div className="skeleton h-10" />
        <div className="skeleton h-16" />
      </div>
    );

  const chain = [...data.ancestors].reverse();
  const extra = provenanceEntries(data.asset.provenance);
  return (
    <div className="flex flex-col gap-5 text-sm">
      <dl className="grid gap-x-6 gap-y-3 sm:grid-cols-2">
        <div>
          <dt className="text-xs font-semibold uppercase tracking-wide text-subtle">Added by</dt>
          <dd className="mt-0.5">{data.asset.created_by ? personLabel(data.asset.created_by_user) : "Virelo"}</dd>
        </div>
        <div>
          <dt className="text-xs font-semibold uppercase tracking-wide text-subtle">How</dt>
          <dd className="mt-0.5 capitalize">{data.asset.source || "—"}</dd>
        </div>
        {data.job ? (
          <div className="sm:col-span-2">
            <dt className="text-xs font-semibold uppercase tracking-wide text-subtle">Made by job</dt>
            <dd className="mt-0.5">
              {jobLabel(data.job.kind)} <span className="badge ml-1">{data.job.status}</span>
              {data.job.finished_at ? <span className="ml-2 text-xs text-muted">finished {formatDateTime(data.job.finished_at)}</span> : null}
            </dd>
          </div>
        ) : null}
        {extra.map(([k, v]) => (
          <div key={k} className="min-w-0">
            <dt className="text-xs font-semibold uppercase tracking-wide text-subtle">{k}</dt>
            <dd className="mt-0.5 truncate" title={v}>
              {v}
            </dd>
          </div>
        ))}
      </dl>

      <section aria-labelledby="lineage-origin">
        <h3 id="lineage-origin" className="mb-2 text-xs font-semibold uppercase tracking-wide text-subtle">
          Derived from
        </h3>
        {chain.length ? (
          <ol className="flex flex-col gap-1.5">
            {chain.map((a) => (
              <li key={a.id}>
                <AssetChip a={a} onOpen={onOpen} />
              </li>
            ))}
            <li>
              <AssetChip a={data.asset} onOpen={onOpen} current />
            </li>
          </ol>
        ) : (
          <p className="text-muted">This is an original file, not made from another one.</p>
        )}
      </section>

      <section aria-labelledby="lineage-made">
        <h3 id="lineage-made" className="mb-2 flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-subtle">
          <IconBranch size={13} /> Made from this file
        </h3>
        {data.descendants.length ? (
          <>
            <Tree nodes={data.descendants} onOpen={onOpen} />
            {data.truncated ? <p className="mt-2 text-xs text-muted">Only the first files are shown.</p> : null}
          </>
        ) : (
          <p className="text-muted">Nothing has been made from this file yet.</p>
        )}
      </section>

      {data.knowledge_documents.length ? (
        <section aria-labelledby="lineage-knowledge">
          <h3 id="lineage-knowledge" className="mb-2 flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-subtle">
            <IconBook size={13} /> Used in knowledge
          </h3>
          <ul className="flex flex-col gap-1">
            {data.knowledge_documents.map((d) => (
              <li key={d.id}>
                <Link href={`/w/${asset.workspace_id}/knowledge?c=${d.collection_id}&doc=${d.id}`}>{d.title}</Link>
                <span className="ml-2 text-xs text-muted">{d.status}</span>
              </li>
            ))}
          </ul>
        </section>
      ) : null}
    </div>
  );
}
