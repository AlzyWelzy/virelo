// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import QRCode from "qrcode";
import { useSearchParams } from "next/navigation";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, errorMessage, safeNext } from "@/lib/api";
import { useApp } from "@/lib/app-context";
import { describeUserAgent, formatDate, formatDateTime, relativeTime } from "@/lib/format";
import { hasMfa, type SessionInfo } from "@/lib/types";
import { TopBar } from "../AppShell";
import { DeleteAccount, NotificationPreferences, PersonalExport } from "../collab/AccountData";
import { GitHubSection } from "../code/GitHubSection";
import { IconCheckCircle, IconMonitor, IconShield } from "../icons";
import { CodeInput, MIN_PASSWORD, PasswordHint, PasswordInput } from "../PasswordInput";
import { Alert, Avatar, ConfirmDialog, CopyButton, ErrorState, Field, Section, SubmitButton } from "../ui";
import { ApiKeys } from "./ApiKeys";
import { ConnectedAccounts } from "./ConnectedAccounts";
import { Passkeys } from "./Passkeys";

const STATUS_LABEL: Record<string, string> = {
  active: "Active",
  pending_approval: "Waiting for approval",
  pending_verification: "Email not confirmed",
  suspended: "Suspended",
  rejected: "Rejected",
};

/* ------------------------------------------------------------------ profile */

function Profile() {
  const { me } = useApp();
  const u = me.user;
  return (
    <Section title="Profile" description="Your account on this Virelo installation.">
      <div className="flex items-center gap-4">
        <Avatar name={u.name} email={u.email} size={52} />
        <div className="min-w-0">
          <div className="truncate text-lg font-semibold">{u.name || u.email.split("@")[0]}</div>
          <div className="truncate text-sm text-muted">{u.email}</div>
        </div>
      </div>
      <dl className="mt-5 grid gap-x-6 gap-y-4 text-sm sm:grid-cols-3">
        <div>
          <dt className="text-xs font-semibold uppercase tracking-wide text-subtle">Status</dt>
          <dd className="mt-1">
            <span className={`badge ${u.status === "active" ? "badge-success" : "badge-warning"}`}>{STATUS_LABEL[u.status] ?? u.status}</span>
          </dd>
        </div>
        <div>
          <dt className="text-xs font-semibold uppercase tracking-wide text-subtle">Role</dt>
          <dd className="mt-1">{u.is_superadmin ? <span className="badge badge-accent">Administrator</span> : <span className="badge">User</span>}</dd>
        </div>
        <div>
          <dt className="text-xs font-semibold uppercase tracking-wide text-subtle">Member since</dt>
          <dd className="mt-1">{formatDate(u.created_at)}</dd>
        </div>
      </dl>
      <p className="mt-5 text-xs text-muted">To change your name or email address, ask an administrator of this installation.</p>
    </Section>
  );
}

/* ------------------------------------------------------------------ password */

function ChangePassword({ onChanged }: { onChanged: () => void }) {
  const { me } = useApp();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setDone(false);
    if (next.length < MIN_PASSWORD) return setError(`The new password must be at least ${MIN_PASSWORD} characters.`);
    if (next !== confirm) return setError("The new passwords don't match.");
    setBusy(true);
    setError(null);
    try {
      await api("/auth/password/change", { body: { current_password: current, new_password: next } });
      setCurrent("");
      setNext("");
      setConfirm("");
      setDone(true);
      onChanged();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  if (me.has_password === false) {
    return (
      <Section id="password" title="Password" description="You sign in with a connected account or a passkey.">
        <p className="text-sm text-muted">
          Your account has no password. To add one, use{" "}
          <a href="/forgot-password" className="font-semibold">
            Forgot password
          </a>{" "}
          with {me.user.email}: you&apos;ll get a link to set it.
        </p>
      </Section>
    );
  }

  return (
    <Section id="password" title="Password" description="Changing your password signs you out on all other devices.">
      <form onSubmit={submit} className="flex max-w-md flex-col gap-4">
        {error ? <Alert kind="danger">{error}</Alert> : null}
        {done ? <Alert kind="success">Password changed. Other sessions were signed out.</Alert> : null}
        <Field label="Current password" htmlFor="pw-current">
          <PasswordInput id="pw-current" autoComplete="current-password" required value={current} onChange={(e) => setCurrent(e.target.value)} />
        </Field>
        <div>
          <label className="label" htmlFor="pw-new">
            New password
          </label>
          <PasswordInput id="pw-new" autoComplete="new-password" required minLength={MIN_PASSWORD} value={next} onChange={(e) => setNext(e.target.value)} />
          <PasswordHint value={next} />
        </div>
        <Field label="Confirm new password" htmlFor="pw-confirm" error={confirm && confirm !== next ? "Passwords don't match." : null}>
          <PasswordInput id="pw-confirm" autoComplete="new-password" required value={confirm} onChange={(e) => setConfirm(e.target.value)} />
        </Field>
        <div>
          <SubmitButton busy={busy} disabled={!current || !next || !confirm}>
            Change password
          </SubmitButton>
        </div>
      </form>
    </Section>
  );
}

/* ------------------------------------------------------------------ two-factor */

function formatSecret(s: string): string {
  return s.replace(/(.{4})/g, "$1 ").trim();
}

function TwoFactor({ onEnabled, continueHref }: { onEnabled: () => void; continueHref: string | null }) {
  const { me, refreshMe } = useApp();
  const enabled = me.user.totp_enabled;
  const [setup, setSetup] = useState<{ secret: string; otpauth_uri: string; qr: string } | null>(null);
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  const start = async () => {
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const res = await api<{ secret: string; otpauth_uri: string }>("/auth/mfa/totp/setup", { method: "POST" });
      const qr = await QRCode.toDataURL(res.otpauth_uri, { margin: 1, width: 220, errorCorrectionLevel: "M" });
      setSetup({ ...res, qr });
      setCode("");
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const enable = async (e: FormEvent) => {
    e.preventDefault();
    if (code.length !== 6) return;
    setBusy(true);
    setError(null);
    try {
      await api("/auth/mfa/totp/enable", { body: { code } });
      setSetup(null);
      setCode("");
      await refreshMe();
      setMessage("Two-factor authentication is on. Other sessions were signed out.");
      onEnabled();
    } catch (err) {
      setCode("");
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const disable = async (e: FormEvent) => {
    e.preventDefault();
    if (code.length !== 6) return;
    setBusy(true);
    setError(null);
    try {
      await api("/auth/mfa/totp/disable", { body: { code } });
      setCode("");
      await refreshMe();
      setMessage("Two-factor authentication is off.");
    } catch (err) {
      setCode("");
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Section
      id="security"
      title={
        <span className="inline-flex items-center gap-2">
          Authenticator app
          {enabled ? <span className="badge badge-success">On</span> : <span className="badge">Off</span>}
        </span>
      }
      description="Protect your account with a 6-digit code from an authenticator app (such as Aegis, 2FAS, Google Authenticator or 1Password) when you sign in."
    >
      <div className="flex flex-col gap-4">
        {error ? <Alert kind="danger">{error}</Alert> : null}
        {message ? (
          <Alert
            kind="success"
            action={
              continueHref && enabled ? (
                <a href={continueHref} className="btn btn-primary btn-sm">
                  Continue
                </a>
              ) : undefined
            }
          >
            {message}
          </Alert>
        ) : null}

        {enabled ? (
          me.user.is_superadmin && !(me.mfa_methods ?? []).includes("passkey") ? (
            <Alert kind="info" title="Required for administrators">
              Administrator accounts must keep two-factor authentication on. To turn the authenticator app off, add a passkey
              first. If you lose your device, another administrator can reset it for you.
            </Alert>
          ) : (
            <form onSubmit={disable} className="flex max-w-md flex-col gap-3">
              <p className="text-sm text-muted">To turn it off, enter a current code from your authenticator app.</p>
              <Field label="Authentication code" htmlFor="totp-disable">
                <CodeInput id="totp-disable" value={code} onChange={setCode} autoFocus={false} />
              </Field>
              <div>
                <SubmitButton busy={busy} disabled={code.length !== 6} className="btn btn-danger">
                  Turn off two-factor authentication
                </SubmitButton>
              </div>
            </form>
          )
        ) : setup ? (
          <div className="grid gap-6 md:grid-cols-[auto_1fr]">
            <div className="flex flex-col items-center gap-2">
              <div className="rounded-xl border border-border bg-white p-2.5">
                <img src={setup.qr} alt="QR code for your authenticator app" width={196} height={196} className="block h-[196px] w-[196px]" />
              </div>
              <span className="text-xs text-muted">Scan with your authenticator app</span>
            </div>
            <form onSubmit={enable} className="flex min-w-0 flex-col gap-4">
              <div>
                <div className="text-sm font-semibold">1. Add Virelo to your authenticator</div>
                <p className="mt-1 text-sm text-muted">Scan the QR code, or enter this key manually (time-based, 6 digits):</p>
                <div className="mt-2 flex flex-wrap items-center gap-2">
                  <code className="break-all rounded-lg border border-border bg-surface-2 px-3 py-2 font-mono text-sm tracking-wide">{formatSecret(setup.secret)}</code>
                  <CopyButton text={setup.secret} label="Copy key" className="btn btn-secondary btn-sm" />
                </div>
              </div>
              <div>
                <div className="text-sm font-semibold">2. Enter the code it shows</div>
                <div className="mt-2 max-w-[14rem]">
                  <CodeInput id="totp-enable" value={code} onChange={setCode} />
                </div>
              </div>
              <div className="flex flex-wrap gap-2">
                <SubmitButton busy={busy} disabled={code.length !== 6}>
                  Turn on
                </SubmitButton>
                <button type="button" className="btn btn-ghost" onClick={() => setSetup(null)} disabled={busy}>
                  Cancel
                </button>
              </div>
            </form>
          </div>
        ) : (
          <div>
            <button type="button" className="btn btn-primary" onClick={start} disabled={busy}>
              {busy ? <span className="spinner" aria-hidden="true" /> : <IconShield size={16} />}
              Set up authenticator app
            </button>
          </div>
        )}
      </div>
    </Section>
  );
}

/* ------------------------------------------------------------------ sessions */

function Sessions({ version }: { version: number }) {
  const [sessions, setSessions] = useState<SessionInfo[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      setSessions(await api<SessionInfo[]>("/auth/sessions"));
    } catch (e) {
      setError(errorMessage(e));
    }
  }, []);

  useEffect(() => {
    load();
  }, [load, version]);

  const others = sessions?.filter((s) => !s.current).length ?? 0;

  return (
    <Section id="sessions" title="Active sessions" description="Devices where you're signed in to Virelo.">
      {error ? (
        <ErrorState title="Couldn't load sessions" message={error} onRetry={load} className="py-6" />
      ) : !sessions ? (
        <div className="space-y-3" role="status" aria-label="Loading sessions">
          {[0, 1].map((i) => (
            <div key={i} className="skeleton h-14" />
          ))}
        </div>
      ) : (
        <>
          {notice ? (
            <Alert kind="success" className="mb-4">
              {notice}
            </Alert>
          ) : null}
          <ul className="divide-y divide-border overflow-hidden rounded-xl border border-border">
            {sessions.map((s) => (
              <li key={s.id} className="flex items-center gap-3 px-4 py-3">
                <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-surface-2 text-muted">
                  <IconMonitor size={18} />
                </span>
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2 text-sm font-semibold">
                    {describeUserAgent(s.user_agent)}
                    {s.current ? <span className="badge badge-teal">This device</span> : null}
                  </div>
                  <div className="mt-0.5 truncate text-xs text-muted" title={s.user_agent ?? undefined}>
                    {s.ip || "Unknown IP"} · Signed in {formatDateTime(s.created_at)} · Last active {relativeTime(s.last_seen_at)}
                  </div>
                </div>
              </li>
            ))}
          </ul>
          <div className="mt-4 flex flex-wrap items-center gap-3">
            <button type="button" className="btn btn-secondary" disabled={others === 0} onClick={() => setConfirming(true)}>
              Sign out other sessions
            </button>
            <span className="text-xs text-muted">{others === 0 ? "You're not signed in anywhere else." : `${others} other session${others === 1 ? "" : "s"}`}</span>
          </div>
        </>
      )}
      <ConfirmDialog
        open={confirming}
        onClose={() => setConfirming(false)}
        title="Sign out other sessions?"
        confirmLabel="Sign out others"
        danger
        onConfirm={async () => {
          await api("/auth/sessions/revoke-others", { method: "POST" });
          setNotice("All other sessions were signed out.");
          await load();
        }}
      >
        Every other browser and device signed in to your account will be signed out. This device stays signed in.
      </ConfirmDialog>
    </Section>
  );
}

/* ------------------------------------------------------------------ page */

export function SettingsPage({ focus }: { focus?: "security" }) {
  const { me } = useApp();
  const params = useSearchParams();
  const adminFlow = params.get("admin") === "1";
  const next = safeNext(params.get("next"), "/admin");
  const [sessionsVersion, setSessionsVersion] = useState(0);
  const bump = useCallback(() => setSessionsVersion((v) => v + 1), []);

  useEffect(() => {
    // In the admin flow the two-factor section is already at the top, right under the banner.
    if (focus === "security" && !adminFlow) document.getElementById("security")?.scrollIntoView({ block: "start" });
  }, [focus, adminFlow]);

  return (
    <>
      <TopBar title="Settings" />
      <div className="scroll-thin min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto flex w-full max-w-3xl flex-col gap-6 px-4 py-6 sm:px-6 sm:py-8">
          <div>
            <h1 className="text-2xl font-bold tracking-tight">Account settings</h1>
            <p className="mt-1 text-sm text-muted">Manage your profile, sign-in methods, sessions, API keys, notifications and your data.</p>
          </div>

          {adminFlow ? null : (
            <nav aria-label="Settings sections" className="-mt-2 flex flex-wrap gap-x-4 gap-y-1 text-sm">
              {[
                ["#security", "Authenticator app"],
                ["#passkeys", "Passkeys"],
                ["#connected-accounts", "Connected accounts"],
                ["#password", "Password"],
                ["#sessions", "Sessions"],
                ["#api-keys", "API keys"],
              ].map(([href, label]) => (
                <a key={href} href={href} className="font-medium text-muted hover:text-fg">
                  {label}
                </a>
              ))}
            </nav>
          )}

          {adminFlow ? (
            hasMfa(me) ? (
              <Alert
                kind="success"
                title="Two-factor authentication is on"
                action={
                  <a href={next} className="btn btn-primary btn-sm">
                    <IconCheckCircle size={15} /> Continue to admin console
                  </a>
                }
              >
                You can now open the admin console.
              </Alert>
            ) : (
              <Alert kind="warning" title="Administrators must enable two-factor authentication">
                {me.user.is_superadmin
                  ? "To open the admin console, add a passkey or set up an authenticator app below first. This protects the whole installation if your password leaks."
                  : "The admin console is only available to administrators."}
              </Alert>
            )
          ) : null}

          {adminFlow ? (
            <>
              <Passkeys onChanged={bump} />
              <TwoFactor onEnabled={bump} continueHref={me.user.is_superadmin ? next : null} />
            </>
          ) : null}
          <Profile />
          {adminFlow ? null : (
            <>
              <TwoFactor onEnabled={bump} continueHref={null} />
              <Passkeys onChanged={bump} />
            </>
          )}
          <ConnectedAccounts />
          <ChangePassword onChanged={bump} />
          <Sessions version={sessionsVersion} />
          <ApiKeys />
          <NotificationPreferences />
          <PersonalExport />
          <DeleteAccount />
          <GitHubSection />

          <p className="pb-4 text-center text-xs text-subtle">Virelo · Free and open-source · self-hosted · AGPL-3.0</p>
        </div>
      </div>
    </>
  );
}
