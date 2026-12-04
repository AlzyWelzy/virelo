// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, errorMessage } from "@/lib/api";
import { useApp } from "@/lib/app-context";
import { isActiveExport, type DataExport, type DeletionStatus, type NotificationPrefs } from "@/lib/collab";
import { formatBytes, formatDateTime, relativeTime } from "@/lib/format";
import { IconDownload, IconTrash } from "../icons";
import { CodeInput, PasswordInput } from "../PasswordInput";
import { Alert, ConfirmDialog, Dialog, ErrorState, Field, LoadingState, Section, SubmitButton } from "../ui";
import { IconArchive } from "./icons";

/* ------------------------------------------------------------------ notification preferences */

export function NotificationPreferences() {
  const [prefs, setPrefs] = useState<NotificationPrefs | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [saving, setSaving] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      setPrefs(await api<NotificationPrefs>("/notifications/preferences"));
    } catch (e) {
      setError(errorMessage(e));
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const toggle = async (type: string, channel: "in_app" | "email", value: boolean) => {
    if (!prefs) return;
    const before = prefs;
    const next = { ...prefs, types: prefs.types.map((t) => (t.type === type ? { ...t, [channel]: value } : t)) };
    setPrefs(next);
    setSaving(`${type}:${channel}`);
    setSaveError(null);
    try {
      const body = { prefs: Object.fromEntries(next.types.map((t) => [t.type, { in_app: t.in_app, email: t.email }])) };
      setPrefs(await api<NotificationPrefs>("/notifications/preferences", { method: "PUT", body }));
    } catch (e) {
      setPrefs(before);
      setSaveError(errorMessage(e));
    } finally {
      setSaving(null);
    }
  };

  return (
    <Section
      id="notifications"
      title="Notifications"
      description={
        prefs
          ? `Choose what reaches you in Virelo and by email. Emails are sent at most every ${prefs.email_digest_minutes} minutes, grouped into one message.`
          : "Choose what reaches you in Virelo and by email."
      }
    >
      {error ? (
        <ErrorState title="Couldn't load your preferences" message={error} onRetry={load} className="py-4" />
      ) : !prefs ? (
        <LoadingState label="Loading preferences…" className="min-h-24" />
      ) : (
        <div className="flex flex-col gap-3">
          {saveError ? <Alert kind="danger">{saveError}</Alert> : null}
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="text-left text-xs uppercase tracking-wide text-subtle">
                  <th scope="col" className="pb-2 font-semibold">
                    Event
                  </th>
                  <th scope="col" className="w-20 pb-2 text-center font-semibold">
                    In app
                  </th>
                  <th scope="col" className="w-20 pb-2 text-center font-semibold">
                    Email
                  </th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {prefs.types.map((t) => (
                  <tr key={t.type}>
                    <th scope="row" className="py-2.5 pr-3 text-left font-normal">
                      <span className="block font-medium">{t.label}</span>
                      <span className="block text-xs text-muted">{t.description}</span>
                    </th>
                    {(["in_app", "email"] as const).map((ch) => (
                      <td key={ch} className="text-center">
                        <input
                          type="checkbox"
                          className="h-4 w-4 cursor-pointer accent-[var(--accent)]"
                          checked={t[ch]}
                          disabled={saving !== null}
                          aria-label={`${t.label}: ${ch === "in_app" ? "in app" : "email"}`}
                          onChange={(e) => toggle(t.type, ch, e.target.checked)}
                        />
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </Section>
  );
}

/* ------------------------------------------------------------------ export list (shared with workspace settings) */

const STATUS: Record<DataExport["status"], { label: string; cls: string }> = {
  queued: { label: "Queued", cls: "badge" },
  running: { label: "Preparing", cls: "badge badge-info" },
  ready: { label: "Ready", cls: "badge badge-success" },
  failed: { label: "Failed", cls: "badge badge-danger" },
  expired: { label: "Expired", cls: "badge" },
};

export function ExportList({ items, onDelete }: { items: DataExport[]; onDelete?: (e: DataExport) => void }) {
  const [starting, setStarting] = useState<string | null>(null);
  const [linkError, setLinkError] = useState<string | null>(null);

  // Downloads use a link that lasts 15 minutes and only works for you, signed in.
  const download = async (e: DataExport) => {
    setLinkError(null);
    setStarting(e.id);
    try {
      const r = await api<{ url: string; expires_at: string }>(`/exports/${e.id}/link`, { method: "POST" });
      window.location.assign(r.url);
    } catch (err) {
      setLinkError(errorMessage(err));
    } finally {
      setStarting(null);
    }
  };

  return (
    <div className="flex flex-col gap-2">
      {linkError ? <Alert kind="danger">{linkError}</Alert> : null}
      <ul className="divide-y divide-border rounded-xl border border-border">
        {items.map((e) => {
          const st = STATUS[e.status];
          return (
            <li key={e.id} className="flex flex-col gap-2 px-3 py-2.5 sm:flex-row sm:items-center">
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-2 text-sm">
                  <span className={st.cls}>{st.label}</span>
                  <span title={formatDateTime(e.created_at)}>Requested {relativeTime(e.created_at)}</span>
                  {e.status === "ready" ? <span className="text-muted">{formatBytes(e.size_bytes)}</span> : null}
                </div>
                {e.status === "ready" && e.expires_at ? (
                  <p className="mt-0.5 text-xs text-muted">Available until {formatDateTime(e.expires_at)}</p>
                ) : null}
                {e.status === "failed" && e.error ? <p className="mt-0.5 text-xs text-danger">{e.error}</p> : null}
                {isActiveExport(e.status) ? <p className="mt-0.5 text-xs text-muted">You&apos;ll get a notification and an email when it&apos;s ready.</p> : null}
              </div>
              <div className="flex shrink-0 flex-wrap gap-1.5">
                {e.downloadable ? (
                  <button
                    type="button"
                    className="btn btn-primary btn-sm"
                    onClick={() => download(e)}
                    disabled={starting !== null}
                    aria-busy={starting === e.id}
                  >
                    {starting === e.id ? <span className="spinner" aria-hidden="true" /> : <IconDownload size={14} />} Download
                  </button>
                ) : null}
                {onDelete && !isActiveExport(e.status) ? (
                  <button type="button" className="icon-btn h-8 w-8" onClick={() => onDelete(e)} aria-label="Delete export" title="Delete">
                    <IconTrash size={15} />
                  </button>
                ) : null}
              </div>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

/** Poll while any export is still being prepared. */
export function usePollWhileActive(items: DataExport[] | null, reload: () => void) {
  const active = items?.some((e) => isActiveExport(e.status)) ?? false;
  useEffect(() => {
    if (!active) return;
    const t = setInterval(reload, 4000);
    return () => clearInterval(t);
  }, [active, reload]);
}

/* ------------------------------------------------------------------ personal export */

export function PersonalExport() {
  const [items, setItems] = useState<DataExport[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [deleting, setDeleting] = useState<DataExport | null>(null);

  const load = useCallback(async () => {
    try {
      setItems(await api<DataExport[]>("/account/exports"));
      setError(null);
    } catch (e) {
      setError(errorMessage(e));
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);
  usePollWhileActive(items, load);

  const start = async () => {
    setBusy(true);
    setActionError(null);
    try {
      const e = await api<DataExport>("/account/export", { method: "POST" });
      setItems((cur) => [e, ...(cur ?? [])]);
    } catch (e) {
      setActionError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  const active = items?.some((e) => isActiveExport(e.status)) ?? false;
  return (
    <Section
      id="data"
      title="Your data"
      description="Download a copy of everything you've put into Virelo: your profile, conversations you started, files you added and comments you wrote, across all your workspaces."
    >
      <div className="flex flex-col gap-4">
        <div className="flex flex-wrap items-center gap-3">
          <button type="button" className="btn btn-primary" onClick={start} disabled={busy || active} aria-busy={busy}>
            {busy ? <span className="spinner" aria-hidden="true" /> : <IconArchive size={15} />}
            Export my data
          </button>
          <span className="text-xs text-muted">A ZIP with JSON and Markdown. Kept for 7 days.</span>
        </div>
        {actionError ? <Alert kind="danger">{actionError}</Alert> : null}
        {error ? (
          <ErrorState title="Couldn't load your exports" message={error} onRetry={load} className="py-4" />
        ) : items === null ? (
          <div className="skeleton h-12" role="status" aria-label="Loading exports" />
        ) : items.length ? (
          <ExportList items={items} onDelete={setDeleting} />
        ) : (
          <p className="text-sm text-muted">No exports yet.</p>
        )}
      </div>
      <ConfirmDialog
        open={deleting !== null}
        onClose={() => setDeleting(null)}
        title="Delete this export?"
        confirmLabel="Delete"
        danger
        onConfirm={async () => {
          if (!deleting) return;
          await api(`/exports/${deleting.id}`, { method: "DELETE" });
          const gone = deleting.id;
          setItems((cur) => cur?.filter((e) => e.id !== gone) ?? null);
        }}
      >
        The archive is deleted from storage. Your data in Virelo is not affected.
      </ConfirmDialog>
    </Section>
  );
}

/* ------------------------------------------------------------------ account deletion */

export function DeleteAccount() {
  const { me } = useApp();
  const [status, setStatus] = useState<DeletionStatus | null>(null);
  const [open, setOpen] = useState(false);
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api<DeletionStatus>("/account/deletion")
      .then(setStatus)
      .catch(() => setStatus({ status: "none" }));
  }, []);

  useEffect(() => {
    if (open) {
      setPassword("");
      setCode("");
      setConfirm("");
      setError(null);
    }
  }, [open]);

  const email = me.user.email;
  const totp = me.user.totp_enabled;
  const ready = password.length > 0 && confirm.trim().toLowerCase() === email.toLowerCase() && (!totp || code.length >= 6);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!ready) return;
    setBusy(true);
    setError(null);
    try {
      await api("/account/deletion", { body: { password, code: totp ? code : null, confirm }, redirectOn401: false });
      window.location.assign("/login");
    } catch (err) {
      setError(errorMessage(err));
      setBusy(false);
    }
  };

  return (
    <Section title="Delete account" description="Permanently delete your account, your personal workspaces and the files in them." className="border-danger/40">
      <div className="flex flex-col gap-3 text-sm">
        {status?.status === "pending" ? (
          <Alert kind="warning" title="Deletion scheduled">
            Your account will be deleted on {formatDateTime(status.purge_after)}. Signing in again before then cancels it.
          </Alert>
        ) : null}
        <p className="text-muted">
          After you confirm, you are signed out everywhere and your API keys stop working. Your account is deleted 7 days later.
          Sign in during those 7 days to cancel. Workspaces you share with others pass to another admin or member; the ones only
          you belong to are deleted. Export your data first if you want a copy.
        </p>
        <div>
          <button type="button" className="btn btn-danger" onClick={() => setOpen(true)}>
            <IconTrash size={15} /> Delete my account
          </button>
        </div>
      </div>
      <Dialog
        open={open}
        onClose={() => !busy && setOpen(false)}
        title="Delete your account?"
        description="Confirm who you are. You can still cancel within 7 days by signing in."
      >
        <form onSubmit={submit} className="flex flex-col gap-4 pb-5">
          <Field label="Password" htmlFor="del-password">
            <PasswordInput id="del-password" autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} />
          </Field>
          {totp ? (
            <Field label="Code from your authenticator app" htmlFor="del-code">
              <CodeInput id="del-code" value={code} onChange={setCode} autoFocus={false} />
            </Field>
          ) : null}
          <Field label={`Type your email address (${email}) to confirm`} htmlFor="del-confirm">
            <input
              id="del-confirm"
              className="input"
              autoComplete="off"
              spellCheck={false}
              value={confirm}
              onChange={(e) => setConfirm(e.target.value)}
            />
          </Field>
          {error ? <Alert kind="danger">{error}</Alert> : null}
          <div className="flex flex-wrap justify-end gap-2">
            <button type="button" className="btn btn-secondary" onClick={() => setOpen(false)} disabled={busy}>
              Cancel
            </button>
            <SubmitButton busy={busy} className="btn btn-danger" disabled={!ready} busyLabel="Scheduling…">
              Delete my account
            </SubmitButton>
          </div>
        </form>
      </Dialog>
    </Section>
  );
}
