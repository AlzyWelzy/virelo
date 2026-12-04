// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import { IconPencil, IconSend } from "@/components/icons";
import { Alert, CopyButton, Dialog, ErrorState, Field, LoadingState, PageHeader, Section, SubmitButton } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { useApi } from "@/lib/hooks";

/** GET /api/admin/social/platforms (routers/admin_social.py). Client secrets are never returned. */
type Platform = {
  key: string;
  label: string;
  auth: "oauth" | "instance_oauth" | "app_password";
  needs_admin_app: boolean;
  app_key: string;
  shares_app_with: string | null;
  enabled: boolean;
  usable: boolean;
  client_id: string;
  client_secret_set: boolean;
  api_version: string;
  redirect_uri: string;
  developer_console: string;
  notes: string;
  connected_accounts: number;
};

type Overview = { platforms: Platform[]; private_hosts: string[]; redirect_uri: string };

const VERSIONED: Record<string, string> = { linkedin: "202610", facebook: "v23.0" };

function Check({ checked, onChange, title, children }: { checked: boolean; onChange: (v: boolean) => void; title: string; children: ReactNode }) {
  return (
    <label className="flex cursor-pointer items-start gap-3 rounded-lg border border-border p-3 hover:bg-surface-2">
      <input type="checkbox" className="mt-1 h-4 w-4" style={{ accentColor: "var(--accent)" }} checked={checked} onChange={(e) => onChange(e.target.checked)} />
      <span>
        <span className="block text-sm font-semibold">{title}</span>
        <span className="block text-sm text-muted">{children}</span>
      </span>
    </label>
  );
}

function status(p: Platform): { label: string; cls: string } {
  if (p.usable) return { label: "On", cls: "badge badge-success" };
  if (p.enabled) return { label: "Needs credentials", cls: "badge badge-warning" };
  return { label: "Off", cls: "badge" };
}

function PlatformDialog({ p, sharedWith, onClose, onSaved }: { p: Platform | null; sharedWith: Platform | null; onClose: () => void; onSaved: () => void }) {
  const [enabled, setEnabled] = useState(false);
  const [clientId, setClientId] = useState("");
  const [secret, setSecret] = useState("");
  const [version, setVersion] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!p) return;
    setEnabled(p.enabled);
    setClientId(p.client_id);
    setSecret("");
    setVersion(p.api_version);
    setError(null);
    setBusy(false);
  }, [p]);

  if (!p) return null;
  const ownApp = p.needs_admin_app && !p.shares_app_with;

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    const body: Record<string, unknown> = { enabled };
    if (ownApp) {
      body.client_id = clientId.trim();
      if (secret) body.client_secret = secret;
      if (p.key in VERSIONED) body.api_version = version.trim();
    }
    try {
      await api(`/api/admin/social/platforms/${p.key}`, { method: "PUT", body });
      onSaved();
      onClose();
    } catch (err) {
      setError(errorMessage(err));
      setBusy(false);
    }
  };

  return (
    <Dialog open onClose={() => !busy && onClose()} wide title={p.label} description={p.notes || undefined}>
      <form onSubmit={submit} className="flex flex-col gap-4 pb-1">
        {error ? <Alert kind="danger">{error}</Alert> : null}
        {ownApp ? (
          <>
            <Alert kind="info" title="Create a developer app first">
              {p.developer_console}. Use this redirect URL:
              <span className="mt-2 flex items-center gap-2">
                <code className="break-all rounded bg-surface-2 px-1.5 py-0.5 text-xs">{p.redirect_uri}</code>
                <CopyButton text={p.redirect_uri} iconOnly label="Copy redirect URL" />
              </span>
            </Alert>
            <Field label={p.key === "tiktok" ? "Client key" : p.key === "facebook" ? "App ID" : "Client ID"} htmlFor="sp-cid">
              <input id="sp-cid" className="input" value={clientId} onChange={(e) => setClientId(e.target.value)} maxLength={500} autoComplete="off" />
            </Field>
            <Field
              label={p.key === "facebook" ? "App secret" : "Client secret"}
              htmlFor="sp-secret"
              hint={p.client_secret_set ? "A secret is stored (encrypted). Leave empty to keep it." : "Stored encrypted; never shown again."}
            >
              <input id="sp-secret" className="input" type="password" value={secret} onChange={(e) => setSecret(e.target.value)} maxLength={2000} autoComplete="new-password" placeholder={p.client_secret_set ? "••••••••" : ""} />
            </Field>
            {p.key in VERSIONED ? (
              <Field label="API version (optional)" htmlFor="sp-ver" hint={`Default ${VERSIONED[p.key]}. Set a newer one when the platform retires this version.`}>
                <input id="sp-ver" className="input" value={version} onChange={(e) => setVersion(e.target.value)} maxLength={20} placeholder={VERSIONED[p.key]} />
              </Field>
            ) : null}
          </>
        ) : p.shares_app_with ? (
          <Alert kind="info">
            {p.label} uses the {sharedWith?.label ?? p.shares_app_with} app{sharedWith?.usable ? "" : ", which is not set up yet"}. Enable both to let
            people connect {p.label} accounts.
          </Alert>
        ) : (
          <p className="text-sm text-muted">No developer app is needed: people connect with their own server address (Mastodon) or an app password (Bluesky).</p>
        )}
        <Check checked={enabled} onChange={setEnabled} title="Enabled">
          Workspaces can connect {p.label} accounts and publish to them. Switching it off stops publishing to connected accounts too.
        </Check>
        <div className="flex justify-end gap-2">
          <button type="button" className="btn btn-secondary" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <SubmitButton busy={busy}>Save</SubmitButton>
        </div>
      </form>
    </Dialog>
  );
}

function PrivateHosts({ hosts, onSaved }: { hosts: string[]; onSaved: () => void }) {
  const [text, setText] = useState(hosts.join("\n"));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  useEffect(() => setText(hosts.join("\n")), [hosts]);

  const save = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    setSaved(false);
    try {
      const list = text.split(/[\s,]+/).map((h) => h.trim()).filter(Boolean);
      await api("/api/admin/social/network", { method: "PUT", body: { private_hosts: list } });
      setSaved(true);
      onSaved();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Section
      title="Local servers"
      description="Virelo only connects to public addresses. List exact host names (optionally with :port) of Mastodon-compatible servers or Bluesky PDSes on your own network that people may connect to; plain http is allowed for these."
    >
      <form onSubmit={save} className="flex flex-col gap-3">
        {error ? <Alert kind="danger">{error}</Alert> : null}
        <Field label="Allowed local servers" htmlFor="sp-hosts" hint="One per line, for example social.lan or 10.0.0.12:8080.">
          <textarea id="sp-hosts" className="textarea min-h-24 font-mono text-sm" value={text} onChange={(e) => { setText(e.target.value); setSaved(false); }} />
        </Field>
        <div className="flex items-center justify-end gap-3">
          {saved ? <span className="text-sm text-muted" role="status">Saved</span> : null}
          <SubmitButton busy={busy}>Save</SubmitButton>
        </div>
      </form>
    </Section>
  );
}

export function SocialPlatformsPage() {
  const { data, error, loading, reload } = useApi<Overview>("/api/admin/social/platforms");
  const [editing, setEditing] = useState<Platform | null>(null);

  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        title="Social platforms"
        description="Which social networks workspaces can publish to. Mastodon and Bluesky work without setup; the others need a developer app of yours and stay off until you add its credentials and enable them."
      />
      {error ? (
        <ErrorState title="Couldn't load social platforms" message={error} onRetry={() => reload()} />
      ) : loading && !data ? (
        <LoadingState label="Loading social platforms…" />
      ) : data ? (
        <>
          <Section title="Platforms">
            <ul className="flex flex-col divide-y divide-border">
              {data.platforms.map((p) => {
                const s = status(p);
                return (
                  <li key={p.key} className="flex flex-wrap items-center gap-3 py-3">
                    <IconSend size={18} className="text-muted" />
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-semibold">{p.label}</span>
                        <span className={s.cls}>{s.label}</span>
                      </div>
                      <p className="mt-0.5 text-xs text-muted">
                        {p.needs_admin_app ? (p.shares_app_with ? `Uses the ${p.shares_app_with} app` : p.client_id ? `App ${p.client_id}` : "No app configured") : "No setup needed"}
                        {" · "}
                        {p.connected_accounts} connected account{p.connected_accounts === 1 ? "" : "s"}
                      </p>
                    </div>
                    <button type="button" className="btn btn-secondary btn-sm" onClick={() => setEditing(p)}>
                      <IconPencil size={14} /> Configure
                    </button>
                  </li>
                );
              })}
            </ul>
          </Section>
          <PrivateHosts hosts={data.private_hosts} onSaved={() => reload(true)} />
          <Alert kind="info" title="What is shared with the platforms">
            Only what people publish, through each platform&apos;s official API, with the tokens of the accounts they connected. Tokens and client
            secrets are stored encrypted. Virelo sends no telemetry or analytics anywhere; engagement counts are read from the platforms.
          </Alert>
        </>
      ) : null}
      <PlatformDialog
        p={editing}
        sharedWith={editing?.shares_app_with ? data?.platforms.find((x) => x.key === editing.shares_app_with) ?? null : null}
        onClose={() => setEditing(null)}
        onSaved={() => reload(true)}
      />
    </div>
  );
}
