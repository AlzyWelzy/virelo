// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useEffect, useId, useRef, type ReactNode } from "react";
import { IconX } from "../icons";

/** A side panel for comments. Non-modal on wide screens, full width on phones. Escape closes it. */
export function CommentsDrawer({ open, onClose, title, subtitle, children }: {
  open: boolean;
  onClose: () => void;
  title: ReactNode;
  subtitle?: ReactNode;
  children: ReactNode;
}) {
  const titleId = useId();
  const ref = useRef<HTMLElement>(null);
  const opener = useRef<Element | null>(null);

  useEffect(() => {
    if (!open) return;
    opener.current = document.activeElement;
    ref.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !e.defaultPrevented) onClose();
    };
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("keydown", onKey);
      if (opener.current instanceof HTMLElement) opener.current.focus();
    };
  }, [open, onClose]);

  if (!open) return null;
  return (
    <aside
      ref={ref}
      tabIndex={-1}
      aria-labelledby={titleId}
      className="fixed inset-y-0 right-0 z-40 flex w-full flex-col border-l border-border bg-surface outline-none sm:w-[26rem]"
      style={{ boxShadow: "var(--shadow-lg)" }}
    >
      <div className="flex h-14 shrink-0 items-center gap-2 border-b border-border px-4">
        <div className="min-w-0 flex-1">
          <h2 id={titleId} className="truncate text-[0.95rem] font-semibold">
            {title}
          </h2>
          {subtitle ? <div className="truncate text-xs text-muted">{subtitle}</div> : null}
        </div>
        <button type="button" className="icon-btn" onClick={onClose} aria-label="Close comments">
          <IconX size={18} />
        </button>
      </div>
      <div className="scroll-thin min-h-0 flex-1 overflow-y-auto p-4">{children}</div>
    </aside>
  );
}
