// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useLayoutEffect, useRef } from "react";
import { IconLock, IconSend, IconStop } from "../icons";

export function Composer({ value, onChange, onSend, onStop, running, sending, stopping, disabledReason, autoFocus }: {
  value: string;
  onChange: (v: string) => void;
  onSend: () => void;
  onStop: () => void;
  running: boolean;
  sending: boolean;
  stopping: boolean;
  disabledReason: string | null;
  autoFocus?: boolean;
}) {
  const ref = useRef<HTMLTextAreaElement>(null);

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

  const canSend = value.trim().length > 0 && !running && !sending;

  return (
    <div>
      <form
        className="flex items-end gap-2 rounded-2xl border border-border-strong bg-surface p-2 pl-4 transition-shadow focus-within:border-accent"
        style={{ boxShadow: "var(--shadow-md)" }}
        onSubmit={(e) => {
          e.preventDefault();
          if (canSend) onSend();
        }}
      >
        <label htmlFor="composer" className="sr-only">
          Message Virelo
        </label>
        <textarea
          id="composer"
          ref={ref}
          rows={1}
          value={value}
          autoFocus={autoFocus}
          onChange={(e) => onChange(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              if (canSend) onSend();
            }
          }}
          placeholder={running ? "Virelo is answering… you can type your next message" : "Message Virelo"}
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
            title="Stop"
          >
            {stopping ? <span className="spinner" aria-hidden="true" /> : <IconStop size={16} />}
          </button>
        ) : (
          <button type="submit" className="btn btn-primary h-10 w-10 shrink-0 rounded-xl p-0" disabled={!canSend} aria-label="Send message" title="Send">
            {sending ? <span className="spinner" aria-hidden="true" /> : <IconSend size={18} />}
          </button>
        )}
      </form>
      <p id="composer-hint" className="mt-2 hidden text-center text-xs text-subtle sm:block">
        {running ? (
          "You can send your next message when this answer finishes, or stop it."
        ) : (
          <>
            <span className="kbd">Enter</span> to send · <span className="kbd">Shift</span>+<span className="kbd">Enter</span> for a new line · Virelo can make
            mistakes, so check important information.
          </>
        )}
      </p>
    </div>
  );
}
