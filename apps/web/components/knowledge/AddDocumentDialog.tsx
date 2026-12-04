// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { api, errorMessage } from "@/lib/api";
import { formatBytes, relativeTime } from "@/lib/format";
import type { Asset, KnowledgeCollection, KnowledgeDocument } from "@/lib/types";
import { DropZone, FilePickerButton } from "../files/Uploads";
import { IconFile, IconGlobe, IconSearch, IconUpload } from "../icons";
import { Alert, Dialog, Field, SubmitButton, Tabs } from "../ui";

type Mode = "file" | "upload" | "url";
const MODES: { value: Mode; label: React.ReactNode }[] = [
  { value: "file", label: <><IconFile size={15} /> Workspace file</> },
  { value: "upload", label: <><IconUpload size={15} /> Upload</> },
  { value: "url", label: <><IconGlobe size={15} /> Web page</> },
];

export type AddedDocument = KnowledgeDocument & { job_id?: string };

/* ------------------------------------------------------------------ pick existing files */

function PickFiles({ workspaceId, collection, existingAssetIds, onAdded, onDone }: {
  workspaceId: string;
  collection: KnowledgeCollection;
  existingAssetIds: Set<string>;
  onAdded: (d: AddedDocument) => void;
  onDone: () => void;
}) {
  const [query, setQuery] = useState("");
  const [q, setQ] = useState("");
  const [assets, setAssets] = useState<Asset[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const [errors, setErrors] = useState<string[]>([]);
  const req = useRef(0);

  useEffect(() => {
    const t = setTimeout(() => setQ(query.trim()), 300);
    return () => clearTimeout(t);
  }, [query]);

  const load = useCallback(async () => {
    const id = ++req.current;
    setLoadError(null);
    setAssets(null);
    try {
      const params = new URLSearchParams({ kind: "document", limit: "200" });
      if (q) params.set("q", q);
      const list = await api<Asset[]>(`/workspaces/${workspaceId}/assets?${params}`);
      if (id === req.current) setAssets(list);
    } catch (e) {
      if (id === req.current) setLoadError(errorMessage(e));
    }
  }, [workspaceId, q]);

  useEffect(() => {
    load();
  }, [load]);

  const toggle = (id: string) =>
    setSelected((s) => {
      const n = new Set(s);
      if (n.has(id)) n.delete(id);
      else n.add(id);
      return n;
    });

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (selected.size === 0) return;
    setBusy(true);
    setErrors([]);
    const failed: string[] = [];
    const left = new Set(selected);
    for (const id of selected) {
      const name = assets?.find((a) => a.id === id)?.name ?? "File";
      try {
        onAdded(await api<AddedDocument>(`/knowledge/${collection.id}/documents`, { body: { asset_id: id } }));
        left.delete(id);
      } catch (err) {
        failed.push(`${name}: ${errorMessage(err)}`);
      }
    }
    setBusy(false);
    setSelected(left);
    if (failed.length) setErrors(failed);
    else onDone();
  };

  return (
    <form onSubmit={submit} className="flex flex-col gap-3 pb-1">
      {errors.length ? (
        <Alert kind="danger" title={errors.length === 1 ? "A file couldn't be added" : `${errors.length} files couldn't be added`}>
          <ul className="list-disc pl-4">
            {errors.map((m) => (
              <li key={m}>{m}</li>
            ))}
          </ul>
        </Alert>
      ) : null}
      <div className="relative">
        <label htmlFor="kb-pick-search" className="sr-only">
          Search documents by name
        </label>
        <IconSearch size={15} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-subtle" />
        <input
          id="kb-pick-search"
          type="search"
          className="input pl-9"
          placeholder="Search documents in this workspace"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
      </div>
      <fieldset className="min-w-0">
        <legend className="sr-only">Documents to add</legend>
        {loadError ? (
          <Alert
            kind="danger"
            action={
              <button type="button" className="btn btn-ghost btn-sm" onClick={load}>
                Retry
              </button>
            }
          >
            {loadError}
          </Alert>
        ) : assets === null ? (
          <div className="space-y-2" role="status" aria-label="Loading documents">
            {[0, 1, 2].map((i) => (
              <div key={i} className="skeleton h-11" />
            ))}
          </div>
        ) : assets.length === 0 ? (
          <p className="rounded-xl border border-dashed border-border-strong px-4 py-8 text-center text-sm text-muted">
            {q ? `No documents match “${q}”.` : "No documents in this workspace yet. Upload one in the Upload tab."}
          </p>
        ) : (
          <ul className="scroll-thin max-h-72 divide-y divide-border overflow-y-auto rounded-xl border border-border">
            {assets.map((a) => {
              const already = existingAssetIds.has(a.id);
              const inputId = `kb-pick-${a.id}`;
              return (
                <li key={a.id}>
                  <label
                    htmlFor={inputId}
                    className={`flex items-center gap-3 px-3 py-2.5 ${already ? "cursor-not-allowed opacity-60" : "cursor-pointer hover:bg-surface-2"}`}
                  >
                    <input
                      id={inputId}
                      type="checkbox"
                      className="h-4 w-4 shrink-0 accent-[var(--accent)]"
                      checked={already || selected.has(a.id)}
                      disabled={already || busy}
                      onChange={() => toggle(a.id)}
                    />
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-sm font-medium">{a.name}</span>
                      <span className="block text-xs text-muted">
                        {formatBytes(a.size_bytes)} · {relativeTime(a.created_at)}
                        {already ? " · already in this collection" : ""}
                      </span>
                    </span>
                  </label>
                </li>
              );
            })}
          </ul>
        )}
      </fieldset>
      <div className="flex items-center justify-end gap-2">
        <button type="button" className="btn btn-secondary" onClick={onDone} disabled={busy}>
          Cancel
        </button>
        <SubmitButton busy={busy} disabled={selected.size === 0}>
          {selected.size > 1 ? `Add ${selected.size} documents` : "Add document"}
        </SubmitButton>
      </div>
    </form>
  );
}

/* ------------------------------------------------------------------ web page */

function AddUrl({ collection, onAdded, onDone }: { collection: KnowledgeCollection; onAdded: (d: AddedDocument) => void; onDone: () => void }) {
  const [url, setUrl] = useState("");
  const [title, setTitle] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const u = url.trim();
    if (!u) return;
    setBusy(true);
    setError(null);
    try {
      onAdded(
        await api<AddedDocument>(`/knowledge/${collection.id}/documents`, {
          body: { url: u, ...(title.trim() ? { title: title.trim() } : {}) },
        }),
      );
      onDone();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <form onSubmit={submit} className="flex flex-col gap-4 pb-1">
      {error ? <Alert kind="danger">{error}</Alert> : null}
      <Field label="Page address" htmlFor="kb-url" hint="The page is fetched and indexed on the server. Only http and https addresses work.">
        <input
          id="kb-url"
          type="url"
          inputMode="url"
          className="input"
          placeholder="https://example.com/handbook"
          value={url}
          maxLength={2000}
          onChange={(e) => setUrl(e.target.value)}
          required
          autoFocus
        />
      </Field>
      <Field label="Title (optional)" htmlFor="kb-url-title" hint="Defaults to the address.">
        <input id="kb-url-title" className="input" value={title} maxLength={300} onChange={(e) => setTitle(e.target.value)} />
      </Field>
      <div className="flex justify-end gap-2">
        <button type="button" className="btn btn-secondary" onClick={onDone} disabled={busy}>
          Cancel
        </button>
        <SubmitButton busy={busy} disabled={!url.trim()}>
          Add page
        </SubmitButton>
      </div>
    </form>
  );
}

/* ------------------------------------------------------------------ dialog */

export function AddDocumentDialog({ open, onClose, workspaceId, collection, existingAssetIds, onAdded, onUpload }: {
  open: boolean;
  onClose: () => void;
  workspaceId: string;
  collection: KnowledgeCollection;
  existingAssetIds: Set<string>;
  onAdded: (d: AddedDocument) => void;
  /** Upload new files; each is added to the collection once stored. Progress shows on the page. */
  onUpload: (files: File[]) => void;
}) {
  const [mode, setMode] = useState<Mode>("file");
  useEffect(() => {
    if (open) setMode("file");
  }, [open]);

  const upload = (files: File[]) => {
    onUpload(files);
    onClose();
  };

  return (
    <Dialog open={open} onClose={onClose} wide title="Add documents" description={<>Add to <span className="font-semibold text-fg">{collection.name}</span>. Documents are indexed in the background.</>}>
      <div className="flex flex-col gap-4">
        <Tabs tabs={MODES} value={mode} onChange={setMode} label="How to add" idBase="kb-add" />
        <div id="kb-add-panel" role="tabpanel" aria-labelledby={`kb-add-tab-${mode}`}>
          {mode === "file" ? (
            <PickFiles workspaceId={workspaceId} collection={collection} existingAssetIds={existingAssetIds} onAdded={onAdded} onDone={onClose} />
          ) : mode === "upload" ? (
            <DropZone onFiles={upload} label="Drop to upload and add" className="pb-1">
              <div className="flex flex-col items-center gap-3 rounded-xl border-2 border-dashed border-border-strong px-6 py-10 text-center">
                <div className="flex h-12 w-12 items-center justify-center rounded-2xl bg-accent-soft text-accent-soft-fg">
                  <IconUpload size={22} />
                </div>
                <div>
                  <p className="text-sm font-semibold">Drop files here, or choose them</p>
                  <p className="mt-1 text-sm text-muted">PDF, Word, PowerPoint, Excel, HTML, CSV, JSON, Markdown or plain text. Each file is saved to Files, then indexed.</p>
                </div>
                <FilePickerButton onFiles={upload}>
                  <IconUpload size={16} /> Choose files
                </FilePickerButton>
              </div>
            </DropZone>
          ) : (
            <AddUrl collection={collection} onAdded={onAdded} onDone={onClose} />
          )}
        </div>
      </div>
    </Dialog>
  );
}
