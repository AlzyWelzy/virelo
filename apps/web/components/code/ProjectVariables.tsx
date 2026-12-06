// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

// A project's environment variables (docs/CODING_SESSIONS.md): given to its commands, terminals and the coding
// agent, in the checkout and in every session. Values are write-only; secret ones are masked in command output.
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, errorMessage } from "@/lib/api";
import type { EnvVar } from "@/lib/coding";
import { relativeTime } from "@/lib/format";
import { IconLock, IconTrash } from "../icons";
import { Alert, ConfirmDialog, Field, LoadingState, SubmitButton } from "../ui";

const NAME = /^[A-Za-z_][A-Za-z0-9_]{0,63}$/;

export function ProjectVariables({ projectId, writable }: { projectId: string; writable: boolean }) {
  const [rows, setRows] = useState<EnvVar[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [value, setValue] = useState("");
  const [secret, setSecret] = useState(true);
  const [busy, setBusy] = useState(false);
  const [removing, setRemoving] = useState<string | null>(null);

  const load = useCallback(() => {
    api<EnvVar[]>(`/code/projects/${projectId}/env`).then(setRows, (e) => setError(errorMessage(e)));
  }, [projectId]);
  useEffect(load, [load]);

  const exists = rows?.some((r) => r.name === name.trim());
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api(`/code/projects/${projectId}/env/${encodeURIComponent(name.trim())}`, { method: "PUT", body: { value, secret } });
      setName("");
      setValue("");
      setSecret(true);
      load();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="card flex flex-col gap-3 p-4" aria-labelledby="pv-title">
      <div>
        <h3 id="pv-title" className="text-sm font-semibold">
          Variables
        </h3>
        <p className="text-xs text-muted">
          Environment variables for this project&apos;s commands, terminals and coding agent, in the checkout and every session. Values can&apos;t be read back. Secret values are hidden in command output, but a program in
          the sandbox can still read them: only add what the project&apos;s code may use.
        </p>
      </div>
      {error ? <Alert kind="danger">{error}</Alert> : null}
      {!rows ? (
        !error ? <LoadingState label="Loading variables…" /> : null
      ) : rows.length === 0 ? (
        <p className="text-sm text-muted">No variables.</p>
      ) : (
        <ul className="flex flex-col divide-y divide-border" aria-label="Variables">
          {rows.map((r) => (
            <li key={r.name} className="flex items-center gap-2 py-1.5 text-sm">
              <code className="min-w-0 flex-1 truncate text-xs">{r.name}</code>
              {r.secret ? (
                <span className="badge" title="Hidden in command output">
                  <IconLock size={11} /> secret
                </span>
              ) : (
                <span className="badge">plain</span>
              )}
              <span className="shrink-0 text-xs text-muted">{relativeTime(r.updated_at)}</span>
              {writable ? (
                <button type="button" className="icon-btn size-7" onClick={() => setRemoving(r.name)} aria-label={`Remove ${r.name}`}>
                  <IconTrash size={14} />
                </button>
              ) : null}
            </li>
          ))}
        </ul>
      )}
      {writable ? (
        <form onSubmit={submit} className="flex flex-col gap-2">
          <div className="grid gap-2 sm:grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)]">
            <Field label="Name" htmlFor="pv-name" error={name && !NAME.test(name.trim()) ? "Letters, digits and _, not starting with a digit." : undefined}>
              <input id="pv-name" className="input font-mono" value={name} maxLength={64} onChange={(e) => setName(e.target.value)} placeholder="DATABASE_URL" autoComplete="off" spellCheck={false} />
            </Field>
            <Field label="Value" htmlFor="pv-value">
              <input id="pv-value" className="input font-mono" type={secret ? "password" : "text"} value={value} maxLength={8192} onChange={(e) => setValue(e.target.value)} autoComplete="off" spellCheck={false} />
            </Field>
          </div>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <label className="flex items-center gap-2 text-sm">
              <input type="checkbox" checked={secret} onChange={(e) => setSecret(e.target.checked)} /> Secret (hide in command output)
            </label>
            <SubmitButton busy={busy} disabled={!NAME.test(name.trim())} className="btn btn-secondary btn-sm">
              {exists ? "Replace value" : "Add variable"}
            </SubmitButton>
          </div>
        </form>
      ) : null}
      <ConfirmDialog
        open={!!removing}
        onClose={() => setRemoving(null)}
        danger
        title={`Remove ${removing ?? ""}?`}
        confirmLabel="Remove"
        onConfirm={async () => {
          if (!removing) return;
          await api(`/code/projects/${projectId}/env/${encodeURIComponent(removing)}`, { method: "DELETE" });
          load();
        }}
      >
        Commands and terminals started after this no longer get it.
      </ConfirmDialog>
    </section>
  );
}
