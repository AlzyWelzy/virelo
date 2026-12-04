// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { api, errorMessage } from "@/lib/api";
import { useRouteWorkspace } from "@/lib/app-context";
import { formatNumber } from "@/lib/format";
import { canWrite, type KnowledgeCollection, type KnowledgeDocument, type Workspace } from "@/lib/types";
import { TopBar } from "../AppShell";
import { useUploads } from "../files/Uploads";
import { IconBook, IconPlus } from "../icons";
import { Alert, ConfirmDialog, Dialog, EmptyState, ErrorState, Field, PageHeader, SubmitButton } from "../ui";
import { ChunkViewer } from "./ChunkViewer";
import { CollectionView, type UploadTarget } from "./CollectionView";
import { KnowledgeSearch } from "./KnowledgeSearch";

/* ------------------------------------------------------------------ create / edit */

function CollectionDialog({ open, workspaceId, editing, onClose, onSaved }: {
  open: boolean;
  workspaceId: string;
  editing: KnowledgeCollection | null;
  onClose: () => void;
  onSaved: (c: KnowledgeCollection) => void;
}) {
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (open) {
      setName(editing?.name ?? "");
      setDescription(editing?.description ?? "");
      setError(null);
      setBusy(false);
    }
  }, [open, editing]);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const n = name.trim();
    if (!n) return;
    setBusy(true);
    setError(null);
    try {
      const body = { name: n, description: description.trim() };
      const c = editing
        ? await api<KnowledgeCollection>(`/knowledge/${editing.id}`, { method: "PATCH", body })
        : await api<KnowledgeCollection>(`/workspaces/${workspaceId}/knowledge`, { body });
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
      title={editing ? "Edit collection" : "New collection"}
      description={editing ? undefined : "Group related documents, for example a handbook, product docs or contracts."}
    >
      <form onSubmit={submit} className="flex flex-col gap-4 pb-1">
        {error ? <Alert kind="danger">{error}</Alert> : null}
        <Field label="Name" htmlFor="kb-col-name">
          <input id="kb-col-name" className="input" value={name} maxLength={200} onChange={(e) => setName(e.target.value)} required autoFocus placeholder="e.g. Employee handbook" />
        </Field>
        <Field label="Description (optional)" htmlFor="kb-col-desc" hint="Helps people and assistants know what is in it.">
          <textarea id="kb-col-desc" className="textarea min-h-24" value={description} maxLength={4000} onChange={(e) => setDescription(e.target.value)} />
        </Field>
        <div className="flex justify-end gap-2">
          <button type="button" className="btn btn-secondary" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <SubmitButton busy={busy} disabled={!name.trim()}>
            {editing ? "Save" : "Create collection"}
          </SubmitButton>
        </div>
      </form>
    </Dialog>
  );
}

/* ------------------------------------------------------------------ page */

function KnowledgeView({ ws }: { ws: Workspace }) {
  const writable = canWrite(ws.role);
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const selectedId = params.get("c");

  const [collections, setCollections] = useState<KnowledgeCollection[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [dialog, setDialog] = useState<{ editing: KnowledgeCollection | null } | null>(null);
  const [deleting, setDeleting] = useState<KnowledgeCollection | null>(null);
  const [viewing, setViewing] = useState<string | null>(null);
  const [docComment, setDocComment] = useState<string | null>(null);
  const [lastAdded, setLastAdded] = useState<{ doc: KnowledgeDocument; n: number } | null>(null);
  const addedSeq = useRef(0);
  const detailRef = useRef<HTMLDivElement>(null);

  // Deep links from notifications: ?c=<collection>&doc=<document>[&comment=<id>]
  const linkedDoc = useRef({ doc: params.get("doc"), comment: params.get("comment") });
  useEffect(() => {
    const { doc, comment } = linkedDoc.current;
    if (!doc) return;
    setViewing(doc);
    setDocComment(comment);
  }, []);

  const select = useCallback(
    (id: string | null, scroll = false) => {
      router.replace(id ? `${pathname}?c=${encodeURIComponent(id)}` : pathname, { scroll: false });
      if (scroll) requestAnimationFrame(() => detailRef.current?.scrollIntoView({ block: "start", behavior: "smooth" }));
    },
    [router, pathname],
  );

  const load = useCallback(async () => {
    setError(null);
    try {
      setCollections(await api<KnowledgeCollection[]>(`/workspaces/${ws.id}/knowledge`));
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [ws.id]);

  useEffect(() => {
    load();
  }, [load]);

  const selected = collections?.find((c) => c.id === selectedId) ?? null;

  // Open the first collection when none (or a stale one) is in the address.
  useEffect(() => {
    if (!collections) return;
    if (collections.length && !selected) select(collections[0].id);
    if (!collections.length && selectedId) select(null);
  }, [collections, selected, selectedId, select]);

  const bumpCount = (colId: string, delta: number) =>
    setCollections((cs) => cs?.map((c) => (c.id === colId ? { ...c, documents: Math.max(0, (c.documents ?? 0) + delta) } : c)) ?? null);

  const onDocCount = useCallback((colId: string, count: number) => {
    setCollections((cs) => (cs?.some((c) => c.id === colId && c.documents !== count) ? cs.map((c) => (c.id === colId ? { ...c, documents: count } : c)) : cs));
  }, []);

  const uploads = useUploads<UploadTarget>(ws.id, async (asset, target) => {
    try {
      const d = await api<KnowledgeDocument & { job_id?: string }>(`/knowledge/${target.collectionId}/documents`, { body: { asset_id: asset.id } });
      const { job_id, ...doc } = d;
      const merged = job_id && !doc.meta?.job_id ? { ...doc, meta: { ...(doc.meta ?? {}), job_id } } : doc;
      setLastAdded({ doc: merged, n: ++addedSeq.current });
      bumpCount(target.collectionId, 1);
    } catch (e) {
      throw new Error(`Uploaded to Files, but couldn't add it to “${target.collectionName}”: ${errorMessage(e)}`);
    }
  });

  const openFromSearch = (documentId: string, collectionId: string) => {
    if (collectionId !== selectedId && collections?.some((c) => c.id === collectionId)) select(collectionId);
    setViewing(documentId);
  };

  return (
    <div className="scroll-thin min-h-0 flex-1 overflow-y-auto">
      <div className="mx-auto flex w-full max-w-6xl flex-col gap-5 px-4 py-6 sm:px-6 sm:py-8">
        <PageHeader
          title="Knowledge"
          description={
            writable
              ? "Collections of documents and web pages, indexed so you and your assistants can search them."
              : "Indexed documents in this workspace. You have read-only access."
          }
          actions={
            writable ? (
              <button type="button" className="btn btn-primary" onClick={() => setDialog({ editing: null })}>
                <IconPlus size={16} /> New collection
              </button>
            ) : null
          }
        />

        {error ? (
          <ErrorState title="Couldn't load the knowledge base" message={error} onRetry={load} className="card" />
        ) : collections === null ? (
          <div className="grid gap-5 lg:grid-cols-[17rem_minmax(0,1fr)]" role="status" aria-label="Loading collections">
            <div className="skeleton h-48" />
            <div className="skeleton h-72" />
          </div>
        ) : collections.length === 0 ? (
          <EmptyState
            className="card"
            icon={<IconBook size={22} />}
            title="No collections yet"
            action={
              writable ? (
                <button type="button" className="btn btn-primary" onClick={() => setDialog({ editing: null })}>
                  <IconPlus size={16} /> New collection
                </button>
              ) : undefined
            }
          >
            {writable
              ? "Create a collection, then add documents from Files, new uploads or web pages. Indexed passages become searchable with citations."
              : "Nobody has created a knowledge collection in this workspace yet."}
          </EmptyState>
        ) : (
          <>
            <KnowledgeSearch workspaceId={ws.id} collections={collections} onOpenDocument={openFromSearch} />
            <div className="grid items-start gap-5 lg:grid-cols-[17rem_minmax(0,1fr)]">
              <nav className="card p-2" aria-label="Collections">
                <h2 className="px-2 pb-1.5 pt-1 text-xs font-semibold uppercase tracking-wider text-subtle">Collections</h2>
                <ul className="space-y-0.5">
                  {collections.map((c) => {
                    const active = c.id === selectedId;
                    return (
                      <li key={c.id}>
                        <button
                          type="button"
                          onClick={() => select(c.id, true)}
                          aria-current={active ? "true" : undefined}
                          className={`flex w-full cursor-pointer items-center gap-2 rounded-lg border-0 px-3 py-2 text-left text-sm ${
                            active ? "bg-accent-soft font-semibold text-accent-soft-fg" : "bg-transparent text-fg hover:bg-surface-2"
                          }`}
                        >
                          <IconBook size={15} className="shrink-0 opacity-70" />
                          <span className="min-w-0 flex-1 truncate" title={c.name}>
                            {c.name}
                          </span>
                          <span className={`badge ${active ? "bg-surface" : ""}`} aria-label={`${c.documents ?? 0} documents`}>
                            {formatNumber(c.documents ?? 0)}
                          </span>
                        </button>
                      </li>
                    );
                  })}
                </ul>
              </nav>
              <div ref={detailRef} className="min-w-0 scroll-mt-4">
                {selected ? (
                  <CollectionView
                    key={selected.id}
                    workspaceId={ws.id}
                    collection={selected}
                    writable={writable}
                    lastAdded={lastAdded}
                    uploads={{ ...uploads, items: uploads.items.filter((i) => i.meta.collectionId === selected.id) }}
                    onUpload={(files) => uploads.add(files, { collectionId: selected.id, collectionName: selected.name })}
                    onDocCount={onDocCount}
                    onEdit={() => setDialog({ editing: selected })}
                    onDelete={() => setDeleting(selected)}
                    onView={setViewing}
                  />
                ) : (
                  <div className="skeleton h-72" />
                )}
              </div>
            </div>
          </>
        )}
      </div>

      <CollectionDialog
        open={dialog !== null}
        workspaceId={ws.id}
        editing={dialog?.editing ?? null}
        onClose={() => setDialog(null)}
        onSaved={(c) => {
          setCollections((cs) => {
            const list = cs ?? [];
            const prev = list.find((x) => x.id === c.id);
            if (prev) return list.map((x) => (x.id === c.id ? { ...c, documents: c.documents ?? prev.documents } : x));
            return [...list, { ...c, documents: c.documents ?? 0 }];
          });
          if (!dialog?.editing) select(c.id, true);
        }}
      />
      <ConfirmDialog
        open={deleting !== null}
        onClose={() => setDeleting(null)}
        danger
        title="Delete collection?"
        confirmLabel="Delete collection"
        onConfirm={async () => {
          if (!deleting) return;
          await api(`/knowledge/${deleting.id}`, { method: "DELETE" });
          const gone = deleting.id;
          setCollections((cs) => cs?.filter((c) => c.id !== gone) ?? null);
          if (gone === selectedId) select(null);
        }}
      >
        <span className="font-semibold text-fg">{deleting?.name}</span>
        {deleting?.documents ? ` and its ${deleting.documents} document${deleting.documents === 1 ? "" : "s"}` : ""} will be removed
        from the knowledge base, along with the search index. The original files stay in Files.
      </ConfirmDialog>
      <ChunkViewer
        documentId={viewing}
        workspaceId={ws.id}
        highlightComment={docComment}
        onClose={() => {
          setViewing(null);
          setDocComment(null);
        }}
      />
    </div>
  );
}

export function KnowledgePage({ workspaceId }: { workspaceId: string }) {
  const ws = useRouteWorkspace(workspaceId);
  return (
    <>
      <TopBar title={ws ? `${ws.name} · Knowledge` : "Knowledge"} />
      {ws ? (
        <KnowledgeView key={ws.id} ws={ws} />
      ) : (
        <EmptyState
          className="flex-1"
          icon={<IconBook size={22} />}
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
