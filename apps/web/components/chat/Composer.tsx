// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { forwardRef, useImperativeHandle, useLayoutEffect, useRef, useState, type SVGProps } from "react";
import { formatBytes } from "@/lib/format";
import { useModKey } from "@/lib/workspaceui";
import { IconAlert, IconLock, IconPencil, IconSend, IconStop, IconX } from "../icons";

/** A file being attached to the next message: uploading, ready (an asset id) or failed. */
export type PendingAttachment = {
  key: string;
  name: string;
  size: number;
  progress: number;
  assetId: string | null;
  mime: string;
  kind: string;
  error: string | null;
};

export const MAX_ATTACHMENTS = 10;

function IconPaperclip({ size = 18, ...p }: SVGProps<SVGSVGElement> & { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" {...p}>
      <path d="m21.44 11.05-9.19 9.19a6 6 0 0 1-8.49-8.49l8.57-8.57A4 4 0 1 1 18 8.84l-8.59 8.57a2 2 0 0 1-2.83-2.83l8.49-8.48" />
    </svg>
  );
}

export type ComposerHandle = { focus: () => void };

export const Composer = forwardRef<ComposerHandle, {
  value: string;
  onChange: (v: string) => void;
  onSend: () => void;
  onStop: () => void;
  running: boolean;
  sending: boolean;
  stopping: boolean;
  disabledReason: string | null;
  autoFocus?: boolean;
  attachments?: PendingAttachment[];
  onAttach?: (files: File[]) => void;
  onRemoveAttachment?: (key: string) => void;
  /** Editing the last message instead of writing a new one. */
  editing?: boolean;
  onCancelEdit?: () => void;
  /** Arrow-up in an empty box edits the last message. */
  onEditLast?: () => void;
}>(function Composer(
  {
    value,
    onChange,
    onSend,
    onStop,
    running,
    sending,
    stopping,
    disabledReason,
    autoFocus,
    attachments = [],
    onAttach,
    onRemoveAttachment,
    editing = false,
    onCancelEdit,
    onEditLast,
  },
  handle,
) {
  const ref = useRef<HTMLTextAreaElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);
  const mod = useModKey();

  useImperativeHandle(handle, () => ({ focus: () => ref.current?.focus() }), []);

  useLayoutEffect(() => {
    const ta = ref.current;
    if (!ta) return;
    ta.style.height = "auto";
    ta.style.height = `${Math.min(ta.scrollHeight, 240)}px`;
  }, [value]);

  if (disabledReason) {
    return (
      <div className="flex items-center gap-2.5 rounded-2xl border border-border bg-surface-2 px-4 py-3.5 text-sm text-muted">
        <IconLock size={16} className="shrink-0" />
        {disabledReason}
      </div>
    );
  }

  const uploading = attachments.some((a) => !a.assetId && !a.error);
  const broken = attachments.some((a) => a.error);
  const canSend = value.trim().length > 0 && !running && !sending && !uploading && !broken;
  const canAttach = Boolean(onAttach) && attachments.length < MAX_ATTACHMENTS;

  const addFiles = (list: FileList | File[] | null) => {
    if (!list || !onAttach) return;
    const files = Array.from(list).slice(0, Math.max(0, MAX_ATTACHMENTS - attachments.length));
    if (files.length) onAttach(files);
  };

  return (
    <div>
      {editing ? (
        <div className="mb-2 flex items-center justify-between gap-2 rounded-xl border border-border bg-surface-2 px-3 py-2 text-sm">
          <span className="inline-flex items-center gap-2 text-muted">
            <IconPencil size={14} /> Editing your last message. Sending replaces the answer below it.
          </span>
          <button type="button" className="btn btn-ghost btn-sm" onClick={onCancelEdit}>
            Cancel
          </button>
        </div>
      ) : null}
      <form
        className={`rounded-2xl border bg-surface p-2 pl-3 transition-shadow focus-within:border-accent ${dragging ? "border-accent" : "border-border-strong"}`}
        style={{ boxShadow: "var(--shadow-md)" }}
        onSubmit={(e) => {
          e.preventDefault();
          if (canSend) onSend();
        }}
        onDragOver={(e) => {
          if (!canAttach || !e.dataTransfer.types.includes("Files")) return;
          e.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(e) => {
          if (!canAttach || !e.dataTransfer.files.length) return;
          e.preventDefault();
          setDragging(false);
          addFiles(e.dataTransfer.files);
        }}
      >
        {attachments.length ? (
          <ul className="flex flex-wrap gap-1.5 px-1 pb-2 pt-1" aria-label="Files to attach">
            {attachments.map((a) => (
              <li
                key={a.key}
                className={`flex max-w-full items-center gap-2 rounded-lg border px-2.5 py-1.5 text-xs sm:max-w-[16rem] ${a.error ? "border-danger text-danger" : "border-border bg-surface-2"}`}
              >
                {a.error ? <IconAlert size={13} className="shrink-0" /> : <IconPaperclip size={13} className="shrink-0 text-muted" />}
                <span className="min-w-0">
                  <span className="block truncate font-medium" title={a.name}>
                    {a.name}
                  </span>
                  <span className={`block ${a.error ? "" : "text-muted"}`}>
                    {a.error ? a.error : a.assetId ? formatBytes(a.size) : `Uploading… ${Math.round(a.progress * 100)}%`}
                  </span>
                </span>
                {!a.assetId && !a.error ? (
                  <span className="spinner shrink-0 text-muted" role="progressbar" aria-label={`Uploading ${a.name}`} aria-valuenow={Math.round(a.progress * 100)} aria-valuemin={0} aria-valuemax={100} style={{ width: 12, height: 12 }} />
                ) : null}
                <button type="button" className="icon-btn h-6 w-6 shrink-0" onClick={() => onRemoveAttachment?.(a.key)} aria-label={`Remove ${a.name}`}>
                  <IconX size={13} />
                </button>
              </li>
            ))}
          </ul>
        ) : null}
        <div className="flex items-end gap-2">
          {onAttach ? (
            <>
              <input
                ref={fileRef}
                type="file"
                multiple
                className="sr-only"
                tabIndex={-1}
                aria-hidden="true"
                onChange={(e) => {
                  addFiles(e.target.files);
                  e.target.value = "";
                }}
              />
              <button
                type="button"
                className="icon-btn h-10 w-10 shrink-0 rounded-xl"
                onClick={() => fileRef.current?.click()}
                disabled={!canAttach}
                aria-label="Attach files"
                title={canAttach ? "Attach files" : `At most ${MAX_ATTACHMENTS} files per message`}
              >
                <IconPaperclip size={18} />
              </button>
            </>
          ) : null}
          <label htmlFor="composer" className="sr-only">
            {editing ? "Edit your message" : "Message Virelo"}
          </label>
          <textarea
            id="composer"
            ref={ref}
            rows={1}
            value={value}
            autoFocus={autoFocus}
            onChange={(e) => onChange(e.target.value)}
            onPaste={(e) => {
              if (canAttach && e.clipboardData.files.length) {
                e.preventDefault();
                addFiles(e.clipboardData.files);
              }
            }}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                e.preventDefault();
                if (canSend) onSend();
              } else if (e.key === "Escape") {
                if (running) {
                  e.preventDefault();
                  onStop();
                } else if (editing) {
                  e.preventDefault();
                  onCancelEdit?.();
                }
              } else if (e.key === "ArrowUp" && !value && !running && !editing && onEditLast) {
                e.preventDefault();
                onEditLast();
              }
            }}
            placeholder={running ? "Virelo is answering… you can type your next message" : editing ? "Edit your message" : "Message Virelo"}
            maxLength={100000}
            className="scroll-thin max-h-60 min-h-[2.5rem] flex-1 resize-none border-0 bg-transparent py-2 text-[0.9375rem] leading-relaxed text-fg outline-none placeholder:text-subtle focus-visible:outline-none"
            aria-describedby="composer-hint"
          />
          {running ? (
            <button
              type="button"
              className="btn btn-secondary h-10 w-10 shrink-0 rounded-xl p-0"
              onClick={onStop}
              disabled={stopping}
              aria-label={stopping ? "Stopping" : "Stop answer"}
              title="Stop (Esc)"
            >
              {stopping ? <span className="spinner" aria-hidden="true" /> : <IconStop size={16} />}
            </button>
          ) : (
            <button
              type="submit"
              className="btn btn-primary h-10 w-10 shrink-0 rounded-xl p-0"
              disabled={!canSend}
              aria-label={editing ? "Send edited message" : "Send message"}
              title={uploading ? "Wait for the files to finish uploading" : "Send"}
            >
              {sending ? <span className="spinner" aria-hidden="true" /> : <IconSend size={18} />}
            </button>
          )}
        </div>
      </form>
      <p id="composer-hint" className="mt-2 hidden text-center text-xs text-subtle sm:block">
        {running ? (
          <>
            You can send your next message when this answer finishes, or stop it with <span className="kbd">Esc</span>.
          </>
        ) : (
          <>
            <span className="kbd">Enter</span> to send · <span className="kbd">Shift</span>+<span className="kbd">Enter</span> for a new line ·{" "}
            <span className="kbd">{mod}</span>+<span className="kbd">K</span> to search · Virelo can make mistakes, so check important
            information.
          </>
        )}
      </p>
    </div>
  );
});
