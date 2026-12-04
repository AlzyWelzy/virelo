// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, errorMessage } from "@/lib/api";
import { useApp } from "@/lib/app-context";
import { formatDate, relativeTime } from "@/lib/format";
import type { Passkey } from "@/lib/types";
import { createPasskey, passkeysSupported, webauthnErrorMessage, type PasskeyCreationOptions } from "@/lib/webauthn";
import { IconKey, IconPencil, IconPlus, IconTrash } from "../icons";
import { Alert, ConfirmDialog, Dialog, EmptyState, ErrorState, Field, Section, SubmitButton } from "../ui";

function suggestName(): string {
  if (typeof navigator === "undefined") return "Passkey";
  const ua = navigator.userAgent;
  if (/iPhone|iPad/.test(ua)) return "iPhone or iPad";
  if (/Android/.test(ua)) return "Android phone";
  if (/Mac OS X/.test(ua)) return "Mac";
  if (/Windows/.test(ua)) return "Windows PC";
  if (/Linux/.test(ua)) return "Linux computer";
  return "Passkey";
}

export function Passkeys({ onChanged }: { onChanged?: () => void }) {
  const { me, refreshMe } = useApp();
  const [items, setItems] = useState<Passkey[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [supported, setSupported] = useState(true);
  const [adding, setAdding] = useState(false);
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [renaming, setRenaming] = useState<Passkey | null>(null);
  const [newName, setNewName] = useState("");
  const [removing, setRemoving] = useState<Passkey | null>(null);

  const load = useCallback(async () => {
    setLoadError(null);
    try {
      setItems(await api<Passkey[]>("/auth/passkeys"));
    } catch (e) {
      setLoadError(errorMessage(e));
    }
  }, []);

  useEffect(() => {
    setSupported(passkeysSupported());
    load();
  }, [load]);

  const add = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const { options } = await api<{ options: PasskeyCreationOptions }>("/auth/passkeys/register/options", { method: "POST" });
      let credential;
      try {
        credential = await createPasskey(options);
      } catch (err) {
        throw new Error(webauthnErrorMessage(err));
      }
      await api("/auth/passkeys/register/verify", { body: { credential, name: name.trim() } });
      setAdding(false);
      setName("");
      setNotice("Passkey added. You can use it to sign in, and as your second factor.");
      await Promise.all([load(), refreshMe()]);
      onChanged?.();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const rename = async (e: FormEvent) => {
    e.preventDefault();
    if (!renaming || !newName.trim()) return;
    setBusy(true);
    setError(null);
    try {
      await api(`/auth/passkeys/${renaming.id}`, { method: "PATCH", body: { name: newName.trim() } });
      setRenaming(null);
      await load();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const lastAdminFactor = me.user.is_superadmin && !me.user.totp_enabled && (items?.length ?? 0) <= 1;

  return (
    <Section
      id="passkeys"
      title={
        <span className="inline-flex items-center gap-2">
          Passkeys
          {items && items.length ? <span className="badge badge-success">{items.length}</span> : null}
        </span>
      }
      description="Sign in with your fingerprint, face, screen lock or a security key instead of a password. A passkey also counts as your second factor."
    >
      <div className="flex flex-col gap-4">
        {!supported ? <Alert kind="warning">This browser doesn&apos;t support passkeys. Try a current version of Firefox, Chrome, Edge or Safari.</Alert> : null}
        {notice ? <Alert kind="success">{notice}</Alert> : null}
        {error && !adding && !renaming ? <Alert kind="danger">{error}</Alert> : null}

        {loadError ? (
          <ErrorState title="Couldn't load passkeys" message={loadError} onRetry={load} className="py-6" />
        ) : !items ? (
          <div className="space-y-3" role="status" aria-label="Loading passkeys">
            <div className="skeleton h-14" />
          </div>
        ) : items.length === 0 ? (
          <EmptyState icon={<IconKey size={22} />} title="No passkeys yet" className="py-6">
            Passkeys are phishing-resistant: they only work on this site, and nothing secret ever leaves your device.
          </EmptyState>
        ) : (
          <ul className="divide-y divide-border overflow-hidden rounded-xl border border-border">
            {items.map((k) => (
              <li key={k.id} className="flex items-center gap-3 px-4 py-3">
                <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-surface-2 text-muted">
                  <IconKey size={18} />
                </span>
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2 text-sm font-semibold">
                    <span className="truncate">{k.name}</span>
                    {k.backed_up ? <span className="badge badge-teal">Synced</span> : <span className="badge">This device only</span>}
                  </div>
                  <div className="mt-0.5 text-xs text-muted">
                    Added {formatDate(k.created_at)} · {k.last_used_at ? `Last used ${relativeTime(k.last_used_at)}` : "Not used yet"}
                  </div>
                </div>
                <button
                  type="button"
                  className="icon-btn"
                  aria-label={`Rename ${k.name}`}
                  onClick={() => {
                    setError(null);
                    setNewName(k.name);
                    setRenaming(k);
                  }}
                >
                  <IconPencil size={16} />
                </button>
                <button type="button" className="icon-btn" aria-label={`Delete ${k.name}`} onClick={() => setRemoving(k)}>
                  <IconTrash size={16} />
                </button>
              </li>
            ))}
          </ul>
        )}

        <div>
          <button
            type="button"
            className="btn btn-primary"
            disabled={!supported || !items}
            onClick={() => {
              setError(null);
              setNotice(null);
              setName(suggestName());
              setAdding(true);
            }}
          >
            <IconPlus size={16} />
            Add a passkey
          </button>
        </div>
      </div>

      <Dialog
        open={adding}
        onClose={() => (busy ? undefined : setAdding(false))}
        title="Add a passkey"
        description="Your browser will ask you to confirm with your fingerprint, face, screen lock or security key."
      >
        <form onSubmit={add} className="flex flex-col gap-4 pb-5">
          {error ? <Alert kind="danger">{error}</Alert> : null}
          <Field label="Name" htmlFor="passkey-name" hint="So you can recognise it later, e.g. “Work laptop”.">
            <input id="passkey-name" className="input" maxLength={100} value={name} onChange={(e) => setName(e.target.value)} autoFocus />
          </Field>
          <div className="flex justify-end gap-2">
            <button type="button" className="btn btn-secondary" onClick={() => setAdding(false)} disabled={busy}>
              Cancel
            </button>
            <SubmitButton busy={busy} busyLabel="Waiting for your passkey…">
              Continue
            </SubmitButton>
          </div>
        </form>
      </Dialog>

      <Dialog open={renaming !== null} onClose={() => (busy ? undefined : setRenaming(null))} title="Rename passkey">
        <form onSubmit={rename} className="flex flex-col gap-4 pb-5">
          {error ? <Alert kind="danger">{error}</Alert> : null}
          <Field label="Name" htmlFor="passkey-rename">
            <input id="passkey-rename" className="input" maxLength={100} required value={newName} onChange={(e) => setNewName(e.target.value)} autoFocus />
          </Field>
          <div className="flex justify-end gap-2">
            <button type="button" className="btn btn-secondary" onClick={() => setRenaming(null)} disabled={busy}>
              Cancel
            </button>
            <SubmitButton busy={busy} disabled={!newName.trim()}>
              Save
            </SubmitButton>
          </div>
        </form>
      </Dialog>

      <ConfirmDialog
        open={removing !== null}
        onClose={() => setRemoving(null)}
        title={`Delete “${removing?.name ?? ""}”?`}
        confirmLabel="Delete passkey"
        danger
        onConfirm={async () => {
          if (!removing) return;
          await api(`/auth/passkeys/${removing.id}`, { method: "DELETE" });
          setNotice(null);
          await Promise.all([load(), refreshMe()]);
          onChanged?.();
        }}
      >
        {lastAdminFactor
          ? "Administrators must keep a second factor. Set up an authenticator app before deleting your last passkey."
          : "You won't be able to sign in with this passkey any more. Also remove it from your device or password manager."}
      </ConfirmDialog>
    </Section>
  );
}
