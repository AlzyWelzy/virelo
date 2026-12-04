// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { errorMessage } from "@/lib/api";
import { formatBytes } from "@/lib/format";
import type { Asset } from "@/lib/types";
import { DIRECT_MAX, discardUpload, isAbort, uploadFile } from "@/lib/uploads";
import { IconRefresh, IconUpload, IconX } from "../icons";
import { ProgressBar } from "../ui";

/* ------------------------------------------------------------------ queue */

export type UploadStatus = "queued" | "uploading" | "finishing" | "done" | "error" | "cancelled";

export type UploadItem<M> = {
  key: string;
  file: File;
  meta: M;
  status: UploadStatus;
  loaded: number;
  error: string | null;
  /** Set once the file is stored; a retry then only re-runs the follow-up step. */
  asset: Asset | null;
  uploadId: string | null;
};

/**
 * A queue of uploads to one workspace. Files go up one at a time (parts of a large file are sent in order).
 * `onUploaded` runs after each file is stored; if it throws, the item shows that error and "Retry" re-runs it
 * without uploading again.
 */
export function useUploads<M = undefined>(workspaceId: string, onUploaded?: (asset: Asset, meta: M) => Promise<void> | void) {
  const [items, setItems] = useState<UploadItem<M>[]>([]);
  const itemsRef = useRef<UploadItem<M>[]>([]);
  const active = useRef<{ key: string; ctrl: AbortController } | null>(null);
  const mounted = useRef(true);
  const seq = useRef(0);
  const cb = useRef(onUploaded);
  useEffect(() => {
    cb.current = onUploaded;
  }, [onUploaded]);

  const update = useCallback((fn: (list: UploadItem<M>[]) => UploadItem<M>[]) => {
    itemsRef.current = fn(itemsRef.current);
    if (mounted.current) setItems(itemsRef.current);
  }, []);

  const patch = useCallback(
    (key: string, p: Partial<UploadItem<M>>) => update((list) => list.map((i) => (i.key === key ? { ...i, ...p } : i))),
    [update],
  );

  const pump = useCallback(async () => {
    if (active.current || !mounted.current) return;
    const next = itemsRef.current.find((i) => i.status === "queued");
    if (!next) return;
    const ctrl = new AbortController();
    active.current = { key: next.key, ctrl };
    patch(next.key, { status: "uploading", error: null });
    try {
      let asset = next.asset;
      if (!asset) {
        asset = await uploadFile(workspaceId, next.file, {
          signal: ctrl.signal,
          onProgress: (loaded) => patch(next.key, { loaded }),
          onUploadId: (id) => patch(next.key, { uploadId: id }),
        });
        patch(next.key, { asset, loaded: next.file.size, uploadId: null });
      }
      if (cb.current) {
        patch(next.key, { status: "finishing" });
        await cb.current(asset, next.meta);
      }
      patch(next.key, { status: "done" });
    } catch (e) {
      if (!isAbort(e)) patch(next.key, { status: "error", error: errorMessage(e) });
    } finally {
      active.current = null;
      void pump();
    }
  }, [workspaceId, patch]);

  useEffect(() => {
    mounted.current = true;
    return () => {
      // Leaving the page: stop sending. A large file resumes if it is uploaded again later.
      mounted.current = false;
      active.current?.ctrl.abort();
    };
  }, []);

  const busy = items.some((i) => i.status === "queued" || i.status === "uploading" || i.status === "finishing");
  useEffect(() => {
    if (!busy) return;
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [busy]);

  const add = useCallback(
    (files: File[], meta: M) => {
      const fresh = files.map<UploadItem<M>>((file) => ({
        key: `u${++seq.current}`,
        file,
        meta,
        status: "queued",
        loaded: 0,
        error: null,
        asset: null,
        uploadId: null,
      }));
      update((list) => [...list, ...fresh]);
      void pump();
    },
    [update, pump],
  );

  const cancel = useCallback(
    (key: string) => {
      const item = itemsRef.current.find((i) => i.key === key);
      if (!item || item.asset) return;
      if (item.status === "queued") {
        patch(key, { status: "cancelled" });
        return;
      }
      if (item.status === "uploading" || item.status === "error") {
        if (active.current?.key === key) active.current.ctrl.abort();
        patch(key, { status: "cancelled", error: null });
        if (item.file.size > DIRECT_MAX) void discardUpload(workspaceId, item.file, item.uploadId);
      }
    },
    [patch, workspaceId],
  );

  const retry = useCallback(
    (key: string) => {
      patch(key, { status: "queued", error: null });
      void pump();
    },
    [patch, pump],
  );

  const dismiss = useCallback((key: string) => update((list) => list.filter((i) => i.key !== key)), [update]);

  const clearFinished = useCallback(
    () => update((list) => list.filter((i) => i.status !== "done" && i.status !== "cancelled")),
    [update],
  );

  return { items, add, cancel, retry, dismiss, clearFinished, busy };
}

/* ------------------------------------------------------------------ UI */

function statusText<M>(i: UploadItem<M>): ReactNode {
  const size = i.file.size;
  switch (i.status) {
    case "queued":
      return "Waiting…";
    case "uploading":
      if (i.loaded >= size) return "Finishing…";
      return `${Math.floor((i.loaded / size) * 100)}% · ${formatBytes(i.loaded)} of ${formatBytes(size)}`;
    case "finishing":
      return "Finishing…";
    case "done":
      return <span className="text-success">Done</span>;
    case "cancelled":
      return "Cancelled";
    case "error":
      return <span className="text-danger">{i.error}</span>;
  }
}

export function UploadList<M>({ items, onCancel, onRetry, onDismiss, onClearFinished, describe, title = "Uploads" }: {
  items: UploadItem<M>[];
  onCancel: (key: string) => void;
  onRetry: (key: string) => void;
  onDismiss: (key: string) => void;
  onClearFinished: () => void;
  describe?: (item: UploadItem<M>) => ReactNode;
  title?: string;
}) {
  if (items.length === 0) return null;
  const done = items.filter((i) => i.status === "done").length;
  const failed = items.filter((i) => i.status === "error").length;
  const finished = items.filter((i) => i.status === "done" || i.status === "cancelled").length;
  const pending = items.filter((i) => i.status === "queued" || i.status === "uploading" || i.status === "finishing").length;
  return (
    <section className="card overflow-hidden" aria-label={title}>
      <div className="flex items-center justify-between gap-3 border-b border-border px-4 py-2.5">
        <h2 className="flex items-center gap-2 text-sm font-semibold">
          <IconUpload size={15} className="text-muted" /> {title}
          <span className="font-normal text-muted">
            {done} of {items.length} done
          </span>
        </h2>
        {finished > 0 ? (
          <button type="button" className="btn btn-ghost btn-sm" onClick={onClearFinished}>
            Clear finished
          </button>
        ) : null}
      </div>
      <p className="sr-only" aria-live="polite">
        {pending > 0 ? `${pending} uploading.` : "Uploads finished."} {done} done{failed ? `, ${failed} failed` : ""}.
      </p>
      <ul className="scroll-thin max-h-80 divide-y divide-border overflow-y-auto">
        {items.map((i) => {
          const inFlight = i.status === "queued" || i.status === "uploading";
          const canCancel = !i.asset && (inFlight || i.status === "error");
          return (
            <li key={i.key} className="flex items-start gap-3 px-4 py-3">
              <div className="min-w-0 flex-1">
                <div className="flex items-baseline gap-2">
                  <span className="truncate text-sm font-medium" title={i.file.name}>
                    {i.file.name}
                  </span>
                  <span className="shrink-0 text-xs text-muted">{formatBytes(i.file.size)}</span>
                </div>
                {describe ? <div className="text-xs text-muted">{describe(i)}</div> : null}
                {inFlight || i.status === "finishing" ? (
                  <ProgressBar
                    className="mt-2"
                    value={i.status === "finishing" ? null : i.file.size ? i.loaded / i.file.size : 0}
                    label={`Uploading ${i.file.name}`}
                  />
                ) : null}
                <p className="mt-1 text-xs text-muted">{statusText(i)}</p>
              </div>
              <div className="flex shrink-0 items-center gap-1">
                {i.status === "error" ? (
                  <button type="button" className="btn btn-secondary btn-sm" onClick={() => onRetry(i.key)}>
                    <IconRefresh size={14} /> Retry
                  </button>
                ) : null}
                {canCancel ? (
                  <button type="button" className="btn btn-ghost btn-sm" onClick={() => onCancel(i.key)}>
                    Cancel<span className="sr-only"> upload of {i.file.name}</span>
                  </button>
                ) : i.status === "done" || i.status === "cancelled" || i.status === "error" ? (
                  <button type="button" className="icon-btn" onClick={() => onDismiss(i.key)} aria-label={`Dismiss ${i.file.name}`}>
                    <IconX size={15} />
                  </button>
                ) : null}
              </div>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

/** A button that opens the system file picker. */
export function FilePickerButton({ onFiles, disabled, multiple = true, accept, children, className = "btn btn-primary", title }: {
  onFiles: (files: File[]) => void;
  disabled?: boolean;
  multiple?: boolean;
  accept?: string;
  children: ReactNode;
  className?: string;
  title?: string;
}) {
  const ref = useRef<HTMLInputElement>(null);
  return (
    <>
      <input
        ref={ref}
        type="file"
        multiple={multiple}
        accept={accept}
        className="sr-only"
        tabIndex={-1}
        aria-hidden="true"
        onChange={(e) => {
          const files = Array.from(e.target.files ?? []);
          e.target.value = "";
          if (files.length) onFiles(files);
        }}
      />
      <button type="button" className={className} disabled={disabled} title={title} onClick={() => ref.current?.click()}>
        {children}
      </button>
    </>
  );
}

/** Accepts files dropped anywhere inside it and shows a highlight while files are dragged over. */
export function DropZone({ onFiles, disabled, disabledLabel = "You can't upload here", label = "Drop files to upload", children, className = "" }: {
  onFiles: (files: File[]) => void;
  disabled?: boolean;
  disabledLabel?: string;
  label?: string;
  children: ReactNode;
  className?: string;
}) {
  const [over, setOver] = useState(false);
  const depth = useRef(0);
  const hasFiles = (e: React.DragEvent) => Array.from(e.dataTransfer.types).includes("Files");
  return (
    <div
      className={`relative ${className}`}
      onDragEnter={(e) => {
        if (!hasFiles(e)) return;
        e.preventDefault();
        depth.current += 1;
        setOver(true);
      }}
      onDragOver={(e) => {
        if (!hasFiles(e)) return;
        e.preventDefault();
        e.dataTransfer.dropEffect = disabled ? "none" : "copy";
      }}
      onDragLeave={(e) => {
        if (!hasFiles(e)) return;
        depth.current = Math.max(0, depth.current - 1);
        if (depth.current === 0) setOver(false);
      }}
      onDrop={(e) => {
        if (!hasFiles(e)) return;
        e.preventDefault();
        depth.current = 0;
        setOver(false);
        if (disabled) return;
        const files = Array.from(e.dataTransfer.files);
        if (files.length) onFiles(files);
      }}
    >
      {children}
      {over ? (
        <div
          aria-hidden="true"
          className={`pointer-events-none absolute inset-0 z-30 flex items-center justify-center rounded-xl border-2 border-dashed ${
            disabled ? "border-danger bg-danger-soft/85" : "border-accent bg-accent-soft/85"
          }`}
        >
          <div className={`flex flex-col items-center gap-2 text-sm font-semibold ${disabled ? "text-danger" : "text-accent-soft-fg"}`}>
            <IconUpload size={28} />
            {disabled ? disabledLabel : label}
          </div>
        </div>
      ) : null}
    </div>
  );
}
