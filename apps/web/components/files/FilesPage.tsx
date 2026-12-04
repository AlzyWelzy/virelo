// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { api, errorMessage } from "@/lib/api";
import { useRouteWorkspace } from "@/lib/app-context";
import { formatBytes, formatDateTime, relativeTime } from "@/lib/format";
import { ASSET_KIND_LABELS, canWrite, type Asset, type AssetKind, type Workspace } from "@/lib/types";
import { TopBar } from "../AppShell";
import { CommentsPanel } from "../collab/Comments";
import { ProvenancePanel } from "../collab/Provenance";
import { IconDots, IconDownload, IconFile, IconFolder, IconImage, IconMusic, IconPencil, IconSearch, IconTrash, IconUpload, IconVideo, IconX } from "../icons";
import { Alert, ConfirmDialog, CopyButton, Dialog, DropdownMenu, EmptyState, ErrorState, Field, PageHeader, SubmitButton, Tabs } from "../ui";
import { DropZone, FilePickerButton, UploadList, useUploads } from "./Uploads";

const PAGE_SIZE = 50;

type KindFilter = AssetKind | "all";
const FILTERS: { value: KindFilter; label: string }[] = [
  { value: "all", label: "All" },
  { value: "image", label: "Images" },
  { value: "video", label: "Video" },
  { value: "audio", label: "Audio" },
  { value: "document", label: "Documents" },
  { value: "file", label: "Other" },
];

export function KindIcon({ kind, size = 16 }: { kind: AssetKind; size?: number }) {
  const Icon = kind === "image" ? IconImage : kind === "video" ? IconVideo : kind === "audio" ? IconMusic : IconFile;
  return <Icon size={size} />;
}

export function downloadUrl(a: Asset): string {
  return `${a.url}${a.url.includes("?") ? "&" : "?"}download=true`;
}

/* ------------------------------------------------------------------ preview */

function PreviewBody({ asset }: { asset: Asset }) {
  const [failed, setFailed] = useState(false);
  useEffect(() => setFailed(false), [asset.id]);
  if (failed) {
    return <Alert kind="warning">This file couldn&apos;t be previewed in the browser. Download it to open it.</Alert>;
  }
  if (asset.kind === "image") {
    return (
      <img
        src={asset.url}
        alt={asset.name}
        className="mx-auto max-h-[60vh] w-auto max-w-full rounded-lg border border-border bg-surface-2 object-contain"
        onError={() => setFailed(true)}
      />
    );
  }
  if (asset.kind === "video") {
    return (
      <video controls preload="metadata" src={asset.url} className="max-h-[60vh] w-full rounded-lg bg-black" onError={() => setFailed(true)}>
        <a href={downloadUrl(asset)}>Download {asset.name}</a>
      </video>
    );
  }
  if (asset.kind === "audio") {
    return (
      <audio controls preload="metadata" src={asset.url} className="w-full" onError={() => setFailed(true)}>
        <a href={downloadUrl(asset)}>Download {asset.name}</a>
      </audio>
    );
  }
  return (
    <div className="flex flex-col items-center gap-3 rounded-xl border border-dashed border-border-strong px-6 py-10 text-center">
      <div className="flex h-12 w-12 items-center justify-center rounded-2xl bg-accent-soft text-accent-soft-fg">
        <IconFile size={22} />
      </div>
      <p className="text-sm text-muted">No preview for this type of file.</p>
      <a href={downloadUrl(asset)} download={asset.name} className="btn btn-primary">
        <IconDownload size={16} /> Download
      </a>
    </div>
  );
}

type PreviewTab = "details" | "provenance" | "comments";

function PreviewDialog({ asset, writable, onClose, onRename, onDelete, onOpen, tab, onTab, highlightComment }: {
  asset: Asset | null;
  writable: boolean;
  onClose: () => void;
  onRename: (a: Asset) => void;
  onDelete: (a: Asset) => void;
  onOpen: (a: Asset) => void;
  tab: PreviewTab;
  onTab: (t: PreviewTab) => void;
  highlightComment: string | null;
}) {
  return (
    <Dialog
      open={asset !== null}
      onClose={onClose}
      wide
      title={<span className="break-all">{asset?.name}</span>}
      description={asset ? `${ASSET_KIND_LABELS[asset.kind]} · ${formatBytes(asset.size_bytes)}` : undefined}
      footer={
        asset ? (
          <>
            {writable ? (
              <>
                <button type="button" className="btn btn-danger-ghost mr-auto" onClick={() => onDelete(asset)}>
                  <IconTrash size={15} /> Delete
                </button>
                <button type="button" className="btn btn-secondary" onClick={() => onRename(asset)}>
                  <IconPencil size={15} /> Rename
                </button>
              </>
            ) : null}
            <a href={downloadUrl(asset)} download={asset.name} className="btn btn-primary">
              <IconDownload size={15} /> Download
            </a>
          </>
        ) : null
      }
    >
      {asset ? (
        <div className="flex flex-col gap-5">
          <PreviewBody asset={asset} />
          <Tabs
            tabs={[
              { value: "details", label: "Details" },
              { value: "provenance", label: "Provenance" },
              { value: "comments", label: "Comments" },
            ]}
            value={tab}
            onChange={onTab}
            label="File information"
            idBase="file-preview"
          />
          <div id="file-preview-panel" role="tabpanel" aria-labelledby={`file-preview-tab-${tab}`}>
          {tab === "provenance" ? (
            <ProvenancePanel asset={asset} onOpen={onOpen} />
          ) : tab === "comments" ? (
            <CommentsPanel
              workspaceId={asset.workspace_id}
              targetType="asset"
              targetId={asset.id}
              highlightId={highlightComment}
              emptyHint="Start a thread about this file. Mention a member with @ to notify them."
            />
          ) : (
          <dl className="grid gap-x-6 gap-y-3 text-sm sm:grid-cols-2">
            <div>
              <dt className="text-xs font-semibold uppercase tracking-wide text-subtle">Type</dt>
              <dd className="mt-0.5 break-all">{asset.mime || "—"}</dd>
            </div>
            <div>
              <dt className="text-xs font-semibold uppercase tracking-wide text-subtle">Added</dt>
              <dd className="mt-0.5">{formatDateTime(asset.created_at)}</dd>
            </div>
            <div>
              <dt className="text-xs font-semibold uppercase tracking-wide text-subtle">Source</dt>
              <dd className="mt-0.5 capitalize">{asset.source || "—"}</dd>
            </div>
            <div className="min-w-0">
              <dt className="text-xs font-semibold uppercase tracking-wide text-subtle">SHA-256</dt>
              <dd className="mt-0.5 flex items-center gap-1">
                <span className="truncate font-mono text-xs" title={asset.sha256}>
                  {asset.sha256 || "—"}
                </span>
                {asset.sha256 ? <CopyButton text={asset.sha256} iconOnly label="Copy SHA-256" className="icon-btn h-7 w-7" /> : null}
              </dd>
            </div>
          </dl>
          )}
          </div>
        </div>
      ) : null}
    </Dialog>
  );
}

/* ------------------------------------------------------------------ rename */

function RenameDialog({ asset, onClose, onSaved }: { asset: Asset | null; onClose: () => void; onSaved: (a: Asset) => void }) {
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (asset) {
      setName(asset.name);
      setError(null);
      setBusy(false);
    }
  }, [asset]);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!asset) return;
    const n = name.trim();
    if (!n || n === asset.name) {
      onClose();
      return;
    }
    setBusy(true);
    setError(null);
    try {
      onSaved(await api<Asset>(`/assets/${asset.id}`, { method: "PATCH", body: { name: n } }));
      onClose();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog open={asset !== null} onClose={() => !busy && onClose()} title="Rename file">
      <form onSubmit={submit} className="flex flex-col gap-4 pb-1">
        {error ? <Alert kind="danger">{error}</Alert> : null}
        <Field label="Name" htmlFor="asset-name">
          <input
            id="asset-name"
            className="input"
            value={name}
            maxLength={300}
            onChange={(e) => setName(e.target.value)}
            onFocus={(e) => {
              const dot = e.target.value.lastIndexOf(".");
              e.target.setSelectionRange(0, dot > 0 ? dot : e.target.value.length);
            }}
            autoFocus
            required
          />
        </Field>
        <div className="flex justify-end gap-2">
          <button type="button" className="btn btn-secondary" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <SubmitButton busy={busy} disabled={!name.trim()}>
            Save
          </SubmitButton>
        </div>
      </form>
    </Dialog>
  );
}

/* ------------------------------------------------------------------ page */

function FilesView({ ws }: { ws: Workspace }) {
  const writable = canWrite(ws.role);
  const [kind, setKind] = useState<KindFilter>("all");
  const [query, setQuery] = useState("");
  const [q, setQ] = useState("");
  const [assets, setAssets] = useState<Asset[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [hasMore, setHasMore] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [moreError, setMoreError] = useState<string | null>(null);
  const [preview, setPreview] = useState<Asset | null>(null);
  const [previewTab, setPreviewTab] = useState<PreviewTab>("details");
  const [highlightComment, setHighlightComment] = useState<string | null>(null);
  const [linkError, setLinkError] = useState<string | null>(null);
  const [renaming, setRenaming] = useState<Asset | null>(null);
  const [deleting, setDeleting] = useState<Asset | null>(null);
  const req = useRef(0);

  useEffect(() => {
    const t = setTimeout(() => setQ(query.trim()), 300);
    return () => clearTimeout(t);
  }, [query]);

  const fetchPage = useCallback(
    (before: string | null) => {
      const params = new URLSearchParams({ limit: String(PAGE_SIZE) });
      if (kind !== "all") params.set("kind", kind);
      if (q) params.set("q", q);
      if (before) params.set("before", before);
      return api<Asset[]>(`/workspaces/${ws.id}/assets?${params}`);
    },
    [ws.id, kind, q],
  );

  const load = useCallback(async () => {
    const id = ++req.current;
    setError(null);
    setMoreError(null);
    setAssets(null);
    try {
      const list = await fetchPage(null);
      if (id !== req.current) return;
      setAssets(list);
      setHasMore(list.length >= PAGE_SIZE);
    } catch (e) {
      if (id === req.current) setError(errorMessage(e));
    }
  }, [fetchPage]);

  useEffect(() => {
    load();
  }, [load]);

  // Deep links from notifications: ?asset=<id>[&comment=<id>]
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const id = params.get("asset");
    if (!id) return;
    const comment = params.get("comment");
    let cancelled = false;
    api<Asset>(`/assets/${id}`)
      .then((a) => {
        if (cancelled || a.workspace_id !== ws.id) return;
        setPreviewTab(comment ? "comments" : "details");
        setHighlightComment(comment);
        setPreview(a);
      })
      .catch((e) => {
        if (!cancelled) setLinkError(errorMessage(e));
      });
    return () => {
      cancelled = true;
    };
  }, [ws.id]);

  const openPreview = (a: Asset) => {
    setPreviewTab("details");
    setHighlightComment(null);
    setPreview(a);
  };

  const loadMore = async () => {
    const last = assets?.[assets.length - 1];
    if (!last?.created_at) return;
    const id = req.current;
    setLoadingMore(true);
    setMoreError(null);
    try {
      const list = await fetchPage(last.created_at);
      if (id !== req.current) return;
      setAssets((cur) => {
        const seen = new Set((cur ?? []).map((a) => a.id));
        return [...(cur ?? []), ...list.filter((a) => !seen.has(a.id))];
      });
      setHasMore(list.length >= PAGE_SIZE);
    } catch (e) {
      if (id === req.current) setMoreError(errorMessage(e));
    } finally {
      setLoadingMore(false);
    }
  };

  const matchesFilter = (a: Asset) => (kind === "all" || a.kind === kind) && (!q || a.name.toLowerCase().includes(q.toLowerCase()));

  const uploads = useUploads<undefined>(ws.id, (asset) => {
    if (!matchesFilter(asset)) return;
    setAssets((list) => (list ? [asset, ...list.filter((x) => x.id !== asset.id)] : list));
  });

  const replace = (a: Asset) => {
    setAssets((list) => list?.map((x) => (x.id === a.id ? a : x)) ?? null);
    setPreview((p) => (p && p.id === a.id ? a : p));
  };

  const filtered = kind !== "all" || q !== "";
  const addFiles = (files: File[]) => uploads.add(files, undefined);
  const uploadButton = (
    <FilePickerButton onFiles={addFiles} disabled={!writable} title={writable ? undefined : "Viewers can't upload files"}>
      <IconUpload size={16} /> Upload
    </FilePickerButton>
  );

  return (
    <DropZone onFiles={addFiles} disabled={!writable} disabledLabel="Viewers can't upload files" className="flex min-h-0 flex-1 flex-col">
      <div className="scroll-thin min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto flex w-full max-w-5xl flex-col gap-5 px-4 py-6 sm:px-6 sm:py-8">
          <PageHeader
            title="Files"
            description={
              writable
                ? "Files in this workspace. Drop files anywhere on this page to upload them."
                : "Files in this workspace. You have read-only access."
            }
            actions={uploadButton}
          />

          {linkError ? (
            <Alert
              kind="warning"
              title="Couldn't open the linked file"
              action={
                <button type="button" className="btn btn-ghost btn-sm" onClick={() => setLinkError(null)}>
                  Dismiss
                </button>
              }
            >
              {linkError}
            </Alert>
          ) : null}

          <UploadList
            items={uploads.items}
            onCancel={uploads.cancel}
            onRetry={uploads.retry}
            onDismiss={uploads.dismiss}
            onClearFinished={uploads.clearFinished}
          />

          <div className="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
            <Tabs tabs={FILTERS} value={kind} onChange={setKind} label="Filter by kind" idBase="files" className="min-w-0" />
            <div className="relative sm:w-64">
              <label htmlFor="files-search" className="sr-only">
                Search files by name
              </label>
              <IconSearch size={15} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-subtle" />
              <input
                id="files-search"
                type="search"
                className="input pl-9"
                placeholder="Search by name"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
              />
            </div>
          </div>

          <div id="files-panel" role="tabpanel" aria-labelledby={`files-tab-${kind}`} aria-busy={assets === null && !error}>
            {error ? (
              <ErrorState title="Couldn't load files" message={error} onRetry={load} className="card" />
            ) : assets === null ? (
              <div className="card space-y-2 p-4" role="status" aria-label="Loading files">
                {[0, 1, 2, 3, 4].map((i) => (
                  <div key={i} className="skeleton h-10" />
                ))}
              </div>
            ) : assets.length === 0 ? (
              filtered ? (
                <EmptyState
                  className="card"
                  icon={<IconSearch size={22} />}
                  title="No matching files"
                  action={
                    <button
                      type="button"
                      className="btn btn-secondary"
                      onClick={() => {
                        setKind("all");
                        setQuery("");
                      }}
                    >
                      <IconX size={15} /> Clear filters
                    </button>
                  }
                >
                  Nothing here matches {kind !== "all" ? `“${FILTERS.find((f) => f.value === kind)?.label}”` : ""}
                  {kind !== "all" && q ? " and " : ""}
                  {q ? `“${q}”` : ""}.
                </EmptyState>
              ) : (
                <EmptyState
                  className="card border-dashed"
                  icon={<IconFolder size={22} />}
                  title="No files yet"
                  action={writable ? uploadButton : undefined}
                >
                  {writable
                    ? "Drag files here or use the Upload button. Images, audio, video and documents can be previewed."
                    : "Nobody has added files to this workspace yet."}
                </EmptyState>
              )
            ) : (
              <div className="card overflow-hidden">
                <div className="overflow-x-auto">
                  <table className="table">
                    <thead>
                      <tr>
                        <th scope="col">Name</th>
                        <th scope="col" className="hidden sm:table-cell">
                          Kind
                        </th>
                        <th scope="col" className="text-right">
                          Size
                        </th>
                        <th scope="col" className="hidden md:table-cell">
                          Added
                        </th>
                        <th scope="col" className="w-12">
                          <span className="sr-only">Actions</span>
                        </th>
                      </tr>
                    </thead>
                    <tbody>
                      {assets.map((a) => (
                        <tr key={a.id}>
                          <td className="w-full max-w-0">
                            <button
                              type="button"
                              className="flex w-full min-w-0 cursor-pointer items-center gap-3 rounded-md border-0 bg-transparent p-0 text-left text-fg"
                              onClick={() => openPreview(a)}
                            >
                              <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-surface-2 text-muted" aria-hidden="true">
                                <KindIcon kind={a.kind} />
                              </span>
                              <span className="min-w-0">
                                <span className="block truncate font-medium hover:underline" title={a.name}>
                                  {a.name}
                                </span>
                                <span className="block truncate text-xs text-muted sm:hidden">
                                  {ASSET_KIND_LABELS[a.kind]} · {relativeTime(a.created_at)}
                                </span>
                              </span>
                            </button>
                          </td>
                          <td className="hidden align-middle sm:table-cell">
                            <span className="badge">{ASSET_KIND_LABELS[a.kind]}</span>
                          </td>
                          <td className="whitespace-nowrap text-right align-middle tabular-nums text-muted">{formatBytes(a.size_bytes)}</td>
                          <td className="hidden whitespace-nowrap align-middle text-muted md:table-cell" title={formatDateTime(a.created_at)}>
                            {relativeTime(a.created_at)}
                          </td>
                          <td className="align-middle">
                            <DropdownMenu label={`Actions for ${a.name}`} align="right" triggerClassName="icon-btn" trigger={<IconDots size={16} />}>
                              {(close) => (
                                <>
                                  <button
                                    type="button"
                                    role="menuitem"
                                    className="menu-item"
                                    onClick={() => {
                                      close();
                                      openPreview(a);
                                    }}
                                  >
                                    <KindIcon kind={a.kind} size={15} /> Preview
                                  </button>
                                  <a role="menuitem" className="menu-item" href={downloadUrl(a)} download={a.name} onClick={close}>
                                    <IconDownload size={15} /> Download
                                  </a>
                                  {writable ? (
                                    <>
                                      <button
                                        type="button"
                                        role="menuitem"
                                        className="menu-item"
                                        onClick={() => {
                                          close();
                                          setRenaming(a);
                                        }}
                                      >
                                        <IconPencil size={15} /> Rename
                                      </button>
                                      <div className="menu-sep" />
                                      <button
                                        type="button"
                                        role="menuitem"
                                        className="menu-item menu-item-danger"
                                        onClick={() => {
                                          close();
                                          setDeleting(a);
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
                {hasMore || moreError ? (
                  <div className="flex flex-col items-center gap-2 border-t border-border p-3">
                    {moreError ? <p className="text-sm text-danger">{moreError}</p> : null}
                    <button type="button" className="btn btn-secondary btn-sm" onClick={loadMore} disabled={loadingMore} aria-busy={loadingMore}>
                      {loadingMore ? <span className="spinner" aria-hidden="true" /> : null}
                      Load more
                    </button>
                  </div>
                ) : null}
              </div>
            )}
          </div>
        </div>
      </div>

      <PreviewDialog
        asset={preview}
        writable={writable}
        tab={previewTab}
        onTab={setPreviewTab}
        highlightComment={highlightComment}
        onOpen={(a) => {
          setHighlightComment(null);
          setPreview(a);
        }}
        onClose={() => setPreview(null)}
        onRename={(a) => setRenaming(a)}
        onDelete={(a) => setDeleting(a)}
      />
      <RenameDialog asset={renaming} onClose={() => setRenaming(null)} onSaved={replace} />
      <ConfirmDialog
        open={deleting !== null}
        onClose={() => setDeleting(null)}
        danger
        title="Delete file?"
        confirmLabel="Delete"
        onConfirm={async () => {
          if (!deleting) return;
          await api(`/assets/${deleting.id}`, { method: "DELETE" });
          const gone = deleting.id;
          setAssets((list) => list?.filter((x) => x.id !== gone) ?? null);
          setPreview((p) => (p && p.id === gone ? null : p));
        }}
      >
        <span className="font-semibold text-fg">{deleting?.name}</span> will be permanently deleted for everyone in this workspace.
      </ConfirmDialog>
    </DropZone>
  );
}

export function FilesPage({ workspaceId }: { workspaceId: string }) {
  const ws = useRouteWorkspace(workspaceId);
  return (
    <>
      <TopBar title={ws ? `${ws.name} · Files` : "Files"} />
      {ws ? (
        <FilesView key={ws.id} ws={ws} />
      ) : (
        <EmptyState
          className="flex-1"
          icon={<IconFolder size={22} />}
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
