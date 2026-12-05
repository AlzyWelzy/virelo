// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useCallback, useRef, useState, type ReactNode } from "react";
import { errorMessage } from "@/lib/api";
import { ACK_TEXT, acknowledgeExternalAI, modelOptionLabel, type ExternalModel, type WorkspaceModels } from "@/lib/byok";
import { IconExternal } from "../icons";
import { Alert, ConfirmDialog } from "../ui";

/** The visible marker of an external (bring-your-own-key) model: data leaves this server when it is used. */
export function ExternalBadge({ className = "" }: { className?: string }) {
  return (
    <span className={`badge badge-warning ${className}`} title="Runs at an external provider: messages leave this server">
      <IconExternal size={12} /> External
    </span>
  );
}

/**
 * The one-time acknowledgement before a user's first use of an external model. `request()` opens the dialog and
 * resolves to true once the user confirmed (and the server recorded it), false if they cancelled.
 */
export function useExternalAck(): { request: (label?: string) => Promise<boolean>; dialog: ReactNode } {
  const [open, setOpen] = useState(false);
  const [label, setLabel] = useState<string | undefined>();
  const resolver = useRef<((ok: boolean) => void) | null>(null);
  const settle = (ok: boolean) => {
    resolver.current?.(ok);
    resolver.current = null;
  };
  const request = useCallback((l?: string) => {
    settle(false);
    setLabel(l);
    setOpen(true);
    return new Promise<boolean>((resolve) => {
      resolver.current = resolve;
    });
  }, []);
  const dialog = (
    <ConfirmDialog
      open={open}
      onClose={() => {
        setOpen(false);
        settle(false);
      }}
      onConfirm={async () => {
        try {
          await acknowledgeExternalAI();
        } catch (e) {
          throw new Error(errorMessage(e));
        }
        settle(true);
      }}
      title="Use an external AI model?"
      confirmLabel="I understand, continue"
    >
      {label ? (
        <p className="mb-2">
          <strong className="text-fg">{label}</strong> is an external model.
        </p>
      ) : null}
      <p>{ACK_TEXT}</p>
      <p className="mt-2">You confirm this once. The local model stays available and keeps everything on this server.</p>
    </ConfirmDialog>
  );
  return { request, dialog };
}

/**
 * A native select of the workspace's models (local first), for agent and evaluation settings. `value` is an
 * external model id or "" for the local model.
 */
export function WorkspaceModelSelect({ id, value, onChange, models, disabled, localHint = "Local model" }: {
  id: string;
  value: string;
  onChange: (v: string) => void;
  models: WorkspaceModels | null;
  disabled?: boolean;
  localHint?: string;
}) {
  const list: ExternalModel[] = models?.models ?? [];
  const current = list.find((m) => m.id === value);
  return (
    <>
      <select id={id} className="select" value={value} onChange={(e) => onChange(e.target.value)} disabled={disabled}>
        <option value="">
          {localHint === "Local model" ? `Local model (${models?.local.model ?? "on this server"})` : localHint}
        </option>
        {list.length ? (
          <optgroup label="External (bring your own key)">
            {list.map((m) => (
              <option key={m.id} value={m.id} disabled={!m.available && m.id !== value}>
                {modelOptionLabel(m)}
                {m.available ? "" : " (unavailable)"}
              </option>
            ))}
          </optgroup>
        ) : null}
        {value && !current ? <option value={value}>Removed model</option> : null}
      </select>
      {current ? (
        <div className="mt-1.5 flex flex-wrap items-center gap-2 text-xs text-muted">
          <ExternalBadge />
          <span>Prompts and data are sent to {current.provider}.</span>
        </div>
      ) : null}
      {current && !current.available ? (
        <Alert kind="warning" className="mt-2">
          {current.unavailable_reason}
        </Alert>
      ) : null}
      {value && !current && models ? (
        <Alert kind="warning" className="mt-2">
          The chosen model no longer exists in this workspace. Choose another one.
        </Alert>
      ) : null}
    </>
  );
}
