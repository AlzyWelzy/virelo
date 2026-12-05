// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useEffect, useState, type FormEvent } from "react";
import { OutboxStatusBadge } from "@/components/badges";
import { IconMail, IconRefresh, IconSend } from "@/components/icons";
import { Alert, EmptyState, ErrorState, Field, LoadingState, PageHeader, Section, SubmitButton } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { formatDateTime, relativeTime } from "@/lib/format";
import { useApi } from "@/lib/hooks";
import type { EmailProvider, EmailSecurity, EmailSettings, OutboxItem } from "@/lib/types";

const PROVIDERS: { value: EmailProvider; label: string; help: string }[] = [
  { value: "", label: "Not configured", help: "Messages stay in the outbox with status “not configured” until a provider is set." },
  { value: "smtp", label: "SMTP", help: "Any SMTP server, including Office 365, Google Workspace and your own mail server." },
  { value: "ses_smtp", label: "Amazon SES (SMTP)", help: "Amazon Simple Email Service through its SMTP interface, using SES SMTP credentials." },
  { value: "resend", label: "Resend", help: "Sends through the Resend HTTP API with an API key." },
  { value: "brevo", label: "Brevo", help: "Sends through the Brevo (formerly Sendinblue) HTTP API with an API key." },
];

type Form = {
  provider: EmailProvider;
  from_address: string;
  from_name: string;
  host: string;
  port: string;
  security: EmailSecurity;
  username: string;
  password: string;
  api_key: string;
};

function toForm(s: EmailSettings): Form {
  return {
    provider: s.provider ?? "",
    from_address: s.from_address ?? "",
    from_name: s.from_name || "Virelo",
    host: s.host ?? "",
    port: String(s.port ?? 587),
    security: s.security ?? "starttls",
    username: s.username ?? "",
    password: "",
    api_key: "",
  };
}

const usesSmtp = (p: EmailProvider) => p === "smtp" || p === "ses_smtp";
const usesApiKey = (p: EmailProvider) => p === "resend" || p === "brevo";

function SettingsForm({ settings, onSaved }: { settings: EmailSettings; onSaved: () => void }) {
  const [f, setF] = useState<Form>(() => toForm(settings));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);

  useEffect(() => setF(toForm(settings)), [settings]);

  const set = <K extends keyof Form>(k: K, v: Form[K]) => {
    setSaved(false);
    setF((prev) => ({ ...prev, [k]: v }));
  };

  const office365 = () => {
    setSaved(false);
    setF((prev) => ({ ...prev, provider: "smtp", host: "smtp.office365.com", port: "587", security: "starttls" }));
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setSaved(false);
    const port = Number(f.port);
    if (usesSmtp(f.provider)) {
      if (!f.host.trim()) return setError("Enter the SMTP host.");
      if (!Number.isInteger(port) || port < 1 || port > 65535) return setError("Port must be a number between 1 and 65535.");
    }
    if (f.provider && !f.from_address.trim() && !(usesSmtp(f.provider) && f.username.includes("@"))) {
      return setError("Enter the address messages are sent from.");
    }
    if (usesApiKey(f.provider) && !f.api_key && !settings.api_key_set) return setError("Enter the API key.");
    setBusy(true);
    try {
      await api("/api/admin/settings/email", {
        method: "PUT",
        body: {
          provider: f.provider,
          from_address: f.from_address.trim() || null,
          from_name: f.from_name.trim() || "Virelo",
          host: f.host.trim(),
          port: Number.isInteger(port) && port > 0 ? port : 587,
          security: f.security,
          username: f.username.trim(),
          password: f.password ? f.password : null,
          api_key: f.api_key ? f.api_key : null,
        },
      });
      setSaved(true);
      onSaved();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const help = PROVIDERS.find((p) => p.value === f.provider)?.help;

  return (
    <form onSubmit={submit} className="flex flex-col gap-5" noValidate>
      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Provider" htmlFor="em-provider" hint={help}>
          <select id="em-provider" className="select" value={f.provider} onChange={(e) => set("provider", e.target.value as EmailProvider)}>
            {PROVIDERS.map((p) => (
              <option key={p.value} value={p.value}>
                {p.label}
              </option>
            ))}
          </select>
        </Field>
        {f.provider === "smtp" || f.provider === "" ? (
          <div className="flex items-end sm:pb-[1.6rem]">
            <button type="button" className="btn btn-secondary" onClick={office365}>
              Use Office 365 preset
            </button>
          </div>
        ) : null}
      </div>

      {f.provider ? (
        <>
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="From address" htmlFor="em-from" hint="Must be allowed to send through this provider.">
              <input id="em-from" type="email" className="input" value={f.from_address} onChange={(e) => set("from_address", e.target.value)} placeholder="virelo@example.org" autoComplete="off" />
            </Field>
            <Field label="From name" htmlFor="em-name">
              <input id="em-name" className="input" value={f.from_name} onChange={(e) => set("from_name", e.target.value)} autoComplete="off" />
            </Field>
          </div>

          {usesSmtp(f.provider) ? (
            <>
              <div className="grid gap-4 sm:grid-cols-[1fr_8rem_11rem]">
                <Field
                  label="SMTP host"
                  htmlFor="em-host"
                  hint={f.provider === "ses_smtp" ? "email-smtp.<region>.amazonaws.com, e.g. email-smtp.eu-west-1.amazonaws.com" : f.host === "smtp.office365.com" ? "Office 365: sign in with the mailbox address; SMTP AUTH must be enabled for it." : undefined}
                >
                  <input
                    id="em-host"
                    className="input font-mono text-sm"
                    value={f.host}
                    onChange={(e) => set("host", e.target.value)}
                    placeholder={f.provider === "ses_smtp" ? "email-smtp.eu-west-1.amazonaws.com" : "smtp.example.org"}
                    autoComplete="off"
                    spellCheck={false}
                  />
                </Field>
                <Field label="Port" htmlFor="em-port">
                  <input id="em-port" className="input" inputMode="numeric" value={f.port} onChange={(e) => set("port", e.target.value)} />
                </Field>
                <Field label="Security" htmlFor="em-sec">
                  <select id="em-sec" className="select" value={f.security} onChange={(e) => set("security", e.target.value as EmailSecurity)}>
                    <option value="starttls">STARTTLS (587)</option>
                    <option value="ssl">TLS/SSL (465)</option>
                    <option value="none">None (not recommended)</option>
                  </select>
                </Field>
              </div>
              <div className="grid gap-4 sm:grid-cols-2">
                <Field
                  label="Username"
                  htmlFor="em-user"
                  hint={f.provider === "ses_smtp" ? "Your SES SMTP user name (not your AWS access key ID)." : f.host === "smtp.office365.com" ? "The full mailbox address, e.g. virelo@yourcompany.com." : "Leave blank if the server doesn't require sign-in."}
                >
                  <input id="em-user" className="input" value={f.username} onChange={(e) => set("username", e.target.value)} autoComplete="off" spellCheck={false} />
                </Field>
                <Field label="Password" htmlFor="em-pass" hint={settings.password_set ? "A password is saved. Leave blank to keep it." : undefined}>
                  <input
                    id="em-pass"
                    type="password"
                    className="input"
                    value={f.password}
                    onChange={(e) => set("password", e.target.value)}
                    placeholder={settings.password_set ? "Saved — leave blank to keep" : ""}
                    autoComplete="new-password"
                  />
                </Field>
              </div>
              {f.security === "none" ? (
                <Alert kind="warning">Without encryption, the password and every message cross the network in plain text.</Alert>
              ) : null}
            </>
          ) : null}

          {usesApiKey(f.provider) ? (
            <Field label="API key" htmlFor="em-key" hint={settings.api_key_set ? "An API key is saved. Leave blank to keep it." : `Create one in your ${f.provider === "resend" ? "Resend" : "Brevo"} account.`}>
              <input
                id="em-key"
                type="password"
                className="input font-mono text-sm"
                value={f.api_key}
                onChange={(e) => set("api_key", e.target.value)}
                placeholder={settings.api_key_set ? "Saved — leave blank to keep" : ""}
                autoComplete="off"
              />
            </Field>
          ) : null}
        </>
      ) : null}

      {error ? <Alert kind="danger">{error}</Alert> : null}
      {saved ? <Alert kind="success">Email settings saved. Send a test message to confirm delivery.</Alert> : null}
      <div>
        <SubmitButton busy={busy}>Save settings</SubmitButton>
      </div>
    </form>
  );
}

function TestForm({ configured }: { configured: boolean }) {
  const [to, setTo] = useState("");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ ok: boolean; text: string } | null>(null);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!to.trim()) return setResult({ ok: false, text: "Enter a recipient address." });
    setBusy(true);
    setResult(null);
    try {
      const r = await api<{ ok: boolean; provider: string }>("/api/admin/settings/email/test", { body: { to: to.trim() } });
      setResult({ ok: true, text: `Test message sent to ${to.trim()} via ${r.provider}. Check the inbox (and spam folder).` });
    } catch (err) {
      setResult({ ok: false, text: errorMessage(err) });
    } finally {
      setBusy(false);
    }
  };

  return (
    <form onSubmit={submit} className="flex flex-col gap-3" noValidate>
      {!configured ? <Alert kind="info">Save a provider first; the test uses the saved settings.</Alert> : null}
      <div className="flex flex-col gap-2 sm:flex-row">
        <label htmlFor="em-test" className="sr-only">
          Recipient address
        </label>
        <input id="em-test" type="email" className="input sm:max-w-sm" placeholder="you@example.org" value={to} onChange={(e) => setTo(e.target.value)} />
        <SubmitButton busy={busy} className="btn btn-secondary" disabled={!configured}>
          <IconSend size={14} />
          Send test
        </SubmitButton>
      </div>
      {result ? <Alert kind={result.ok ? "success" : "danger"}>{result.text}</Alert> : null}
    </form>
  );
}

function Outbox() {
  const { data, error, loading, reload } = useApi<OutboxItem[]>("/api/admin/outbox?limit=200");
  const [busy, setBusy] = useState<string | null>(null);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const notConfigured = data?.filter((m) => m.status === "not_configured").length ?? 0;
  const failed = data?.filter((m) => m.status === "failed").length ?? 0;

  const resend = async (m: OutboxItem) => {
    setBusy(m.id);
    setMsg(null);
    try {
      await api(`/api/admin/outbox/${m.id}/resend`, { method: "POST" });
      setMsg({ ok: true, text: `Re-sending “${m.subject}” to ${m.to}.` });
      await reload(true);
    } catch (err) {
      setMsg({ ok: false, text: errorMessage(err) });
    } finally {
      setBusy(null);
    }
  };

  return (
    <section className="card overflow-hidden" aria-labelledby="outbox-h">
      <div className="flex items-center justify-between gap-3 border-b border-border px-5 py-4">
        <div>
          <h2 id="outbox-h" className="text-base font-semibold">
            Outbox
          </h2>
          <p className="mt-0.5 text-sm text-muted">
            Every message Virelo sends is recorded here first, then delivered with retries.{" "}
            {data?.some((m) => m.body_hidden)
              ? "Message contents are hidden because email delivery is configured: they hold personal sign-in and reset links."
              : "While no email provider is configured you can open a message to pass its link on by hand."}
          </p>
        </div>
        <button type="button" className="btn btn-secondary btn-sm" onClick={() => void reload(true)} disabled={loading}>
          {loading ? <span className="spinner" aria-hidden="true" /> : <IconRefresh size={14} />}
          Refresh
        </button>
      </div>
      {notConfigured > 0 || failed > 0 || msg ? (
        <div className="flex flex-col gap-2 border-b border-border p-4">
          {notConfigured > 0 ? (
            <Alert kind="warning" title={`${notConfigured} message${notConfigured === 1 ? "" : "s"} waiting for an email provider`}>
              These were not sent because no provider was configured at the time. Configure email above, then resend them. Verification and
              invitation links inside them may have expired.
            </Alert>
          ) : null}
          {failed > 0 ? (
            <Alert kind="danger" title={`${failed} message${failed === 1 ? "" : "s"} failed`}>
              Check the error on each message, fix the settings, send a test, then resend.
            </Alert>
          ) : null}
          {msg ? <Alert kind={msg.ok ? "success" : "danger"}>{msg.text}</Alert> : null}
        </div>
      ) : null}
      {error && !data ? (
        <ErrorState title="Couldn't load the outbox" message={error} onRetry={() => void reload()} />
      ) : !data ? (
        <div className="flex flex-col gap-3 p-4" aria-hidden="true">
          {Array.from({ length: 5 }, (_, i) => (
            <div key={i} className="skeleton h-9 w-full" />
          ))}
        </div>
      ) : data.length === 0 ? (
        <EmptyState icon={<IconMail size={22} />} title="No messages yet">
          Verification, approval, invitation and password-reset emails will appear here.
        </EmptyState>
      ) : (
        <div className="scroll-thin overflow-x-auto">
          <table className="table min-w-[60rem]">
            <thead>
              <tr>
                <th scope="col">Created</th>
                <th scope="col">To</th>
                <th scope="col">Subject</th>
                <th scope="col">Status</th>
                <th scope="col">Provider</th>
                <th scope="col" className="text-right">
                  Attempts
                </th>
                <th scope="col">Sent</th>
                <th scope="col">
                  <span className="sr-only">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {data.map((m) => (
                <tr key={m.id}>
                  <td className="whitespace-nowrap" title={formatDateTime(m.created_at)}>
                    {relativeTime(m.created_at)}
                  </td>
                  <td className="max-w-[14rem] truncate" title={m.to}>
                    {m.to}
                  </td>
                  <td className="max-w-md">
                    {m.body !== null ? (
                      <details>
                        <summary className="cursor-pointer">{m.subject}</summary>
                        <pre className="mt-2 max-h-72 overflow-auto whitespace-pre-wrap rounded-md bg-surface-2 p-3 font-mono text-xs">{m.body}</pre>
                      </details>
                    ) : (
                      <span>{m.subject}</span>
                    )}
                    {m.error ? <p className="mt-1 text-xs text-danger">{m.error}</p> : null}
                  </td>
                  <td>
                    <OutboxStatusBadge status={m.status} />
                  </td>
                  <td className="text-muted">{m.provider || "—"}</td>
                  <td className="text-right tabular-nums">{m.attempts}</td>
                  <td className="whitespace-nowrap text-muted" title={m.sent_at ? formatDateTime(m.sent_at) : undefined}>
                    {m.sent_at ? relativeTime(m.sent_at) : "—"}
                  </td>
                  <td className="text-right">
                    <button type="button" className="btn btn-secondary btn-sm" onClick={() => void resend(m)} disabled={busy === m.id}>
                      {busy === m.id ? <span className="spinner" aria-hidden="true" /> : <IconSend size={13} />}
                      Resend
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

export function EmailPage() {
  const { data, error, reload } = useApi<EmailSettings>("/api/admin/settings/email");
  return (
    <div className="flex flex-col gap-6">
      <PageHeader title="Email" description="How Virelo sends verification, approval, invitation and password-reset messages." />
      <Section title="Delivery settings" description="Secrets are stored encrypted and never shown again.">
        {error && !data ? (
          <ErrorState title="Couldn't load email settings" message={error} onRetry={() => void reload()} className="py-6" />
        ) : !data ? (
          <LoadingState label="Loading settings…" />
        ) : (
          <SettingsForm settings={data} onSaved={() => void reload(true)} />
        )}
      </Section>
      <Section title="Send a test message" description="Delivers immediately with the saved settings and reports the provider's error if it fails.">
        <TestForm configured={Boolean(data?.provider)} />
      </Section>
      <Outbox />
    </div>
  );
}
