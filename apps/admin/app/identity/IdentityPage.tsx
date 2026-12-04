// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useState, type FormEvent, type ReactNode } from "react";
import { IconKey, IconPencil, IconPlus, IconRefresh, IconTrash } from "@/components/icons";
import { Alert, ConfirmDialog, CopyButton, Dialog, EmptyState, ErrorState, Field, LoadingState, PageHeader, Section, SubmitButton } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { formatDateTime } from "@/lib/format";
import { useApi } from "@/lib/hooks";
import type { IdentityProvider, IdentityProviderKind } from "@/lib/types";

const KINDS: { value: IdentityProviderKind; label: string; help: string; console: string }[] = [
  {
    value: "google",
    label: "Google",
    help: "Google accounts and Google Workspace. Create an OAuth client of type “Web application”.",
    console: "Google Cloud console → APIs & Services → Credentials",
  },
  {
    value: "microsoft",
    label: "Microsoft (Entra ID)",
    help: "Work, school and (with “common” or “consumers”) personal Microsoft accounts. Register a web app with a client secret.",
    console: "Microsoft Entra admin center → App registrations",
  },
  {
    value: "github",
    label: "GitHub",
    help: "GitHub accounts through an OAuth app. Only the primary, verified email address is used.",
    console: "GitHub → Settings → Developer settings → OAuth Apps",
  },
  {
    value: "oidc",
    label: "OpenID Connect (any provider)",
    help: "Keycloak, Authentik, Authelia, Zitadel, Okta, Auth0 and others. The issuer must be reachable at a public https address.",
    console: "Your identity provider's client / application settings",
  },
];

const kindInfo = (k: IdentityProviderKind) => KINDS.find((x) => x.value === k)!;

/** Google and GitHub verify addresses themselves; for the others matching by email is opt-in. */
const DEFAULT_MATCH_BY_EMAIL: Record<IdentityProviderKind, boolean> = { google: true, github: true, oidc: false, microsoft: false };

/** Microsoft tenants that admit accounts from any organisation (or personal accounts). */
const MS_MULTI_TENANT = new Set(["", "common", "organizations", "consumers"]);
const isMultiTenant = (tenant: string) => MS_MULTI_TENANT.has(tenant.trim().toLowerCase());

/** Mirrors the API: trusting addresses is only possible where one organisation controls every account. */
const trustAllowed = (kind: IdentityProviderKind, tenant: string) => kind === "oidc" || (kind === "microsoft" && !isMultiTenant(tenant));

type Form = {
  kind: IdentityProviderKind;
  slug: string;
  display_name: string;
  client_id: string;
  client_secret: string;
  issuer: string;
  tenant: string;
  scopes: string;
  allowed_domains: string;
  trust_email: boolean;
  match_by_email: boolean;
  enabled: boolean;
};

const emptyForm = (kind: IdentityProviderKind = "google"): Form => ({
  kind,
  slug: "",
  display_name: "",
  client_id: "",
  client_secret: "",
  issuer: "",
  tenant: kind === "microsoft" ? "organizations" : "",
  scopes: "",
  allowed_domains: "",
  trust_email: false,
  match_by_email: DEFAULT_MATCH_BY_EMAIL[kind],
  enabled: false,
});

function toForm(p: IdentityProvider): Form {
  return {
    kind: p.kind,
    slug: p.slug,
    display_name: p.display_name,
    client_id: p.client_id,
    client_secret: "",
    issuer: p.issuer,
    tenant: p.tenant,
    scopes: p.scopes,
    allowed_domains: p.allowed_domains.join("\n"),
    trust_email: p.trust_email,
    match_by_email: p.match_by_email,
    enabled: p.enabled,
  };
}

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

function ProviderForm({ editing, onClose, onSaved }: { editing: IdentityProvider | "new"; onClose: () => void; onSaved: () => void }) {
  const isNew = editing === "new";
  const existing = isNew ? null : editing;
  const [f, setF] = useState<Form>(() => (existing ? toForm(existing) : emptyForm()));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const set = <K extends keyof Form>(k: K, v: Form[K]) => setF((prev) => ({ ...prev, [k]: v }));
  const info = kindInfo(f.kind);
  const canTrust = trustAllowed(f.kind, f.tenant);
  const multiTenant = f.kind === "microsoft" && isMultiTenant(f.tenant);
  // Identities are tied to the issuer (for Microsoft: the tenant) that signed them in, and many providers
  // issue different user IDs per client.
  const identityChanged =
    !!existing &&
    existing.linked_users > 0 &&
    (f.issuer.trim().replace(/\/+$/, "") !== existing.issuer || f.tenant.trim() !== existing.tenant || f.client_id.trim() !== existing.client_id);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    if (f.kind === "oidc" && !/^https:\/\/\S+$/.test(f.issuer.trim())) return setError("Enter the issuer as an https URL.");
    if (f.enabled && (!f.client_id.trim() || (!f.client_secret && !existing?.client_secret_set))) {
      return setError("Enter the client ID and client secret before enabling the provider.");
    }
    const body: Record<string, unknown> = {
      display_name: f.display_name.trim() || null,
      client_id: f.client_id.trim(),
      client_secret: f.client_secret ? f.client_secret : null,
      issuer: f.kind === "oidc" ? f.issuer.trim() : "",
      tenant: f.kind === "microsoft" ? f.tenant.trim() : "",
      scopes: f.scopes.trim(),
      allowed_domains: f.allowed_domains.split(/[\s,]+/).map((d) => d.trim()).filter(Boolean),
      trust_email: canTrust && f.trust_email,
      match_by_email: f.match_by_email,
      enabled: f.enabled,
    };
    setBusy(true);
    try {
      if (isNew) await api("/api/admin/identity-providers", { body: { ...body, kind: f.kind, slug: f.slug.trim() || null } });
      else await api(`/api/admin/identity-providers/${existing!.id}`, { method: "PATCH", body });
      onSaved();
      onClose();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog open onClose={busy ? () => {} : onClose} wide title={isNew ? "Add a sign-in provider" : `Edit ${existing!.display_name}`} description={info.help}>
      <form onSubmit={submit} className="flex flex-col gap-4 pb-5" noValidate>
        {isNew ? (
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Provider" htmlFor="idp-kind">
              <select
                id="idp-kind"
                className="select"
                value={f.kind}
                onChange={(e) => {
                  const kind = e.target.value as IdentityProviderKind;
                  setF((prev) => {
                    const tenant = kind === "microsoft" ? prev.tenant || "organizations" : "";
                    return { ...prev, kind, tenant, match_by_email: DEFAULT_MATCH_BY_EMAIL[kind], trust_email: prev.trust_email && trustAllowed(kind, tenant) };
                  });
                }}
              >
                {KINDS.map((k) => (
                  <option key={k.value} value={k.value}>
                    {k.label}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Short name" htmlFor="idp-slug" hint={`Used in the callback URL. Default: “${f.kind}”.`}>
              <input id="idp-slug" className="input font-mono text-sm" value={f.slug} onChange={(e) => set("slug", e.target.value.toLowerCase())} placeholder={f.kind} maxLength={40} autoComplete="off" spellCheck={false} />
            </Field>
          </div>
        ) : (
          <Field label="Callback (redirect) URL" htmlFor="idp-redirect" hint="Register exactly this URL with the provider.">
            <div className="flex gap-2">
              <input id="idp-redirect" className="input font-mono text-xs" readOnly value={existing!.redirect_uri} />
              <CopyButton text={existing!.redirect_uri} label="Copy" className="btn btn-secondary btn-sm" />
            </div>
          </Field>
        )}

        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Button label" htmlFor="idp-name" hint="Shown as “Continue with …” on the sign-in page.">
            <input id="idp-name" className="input" value={f.display_name} onChange={(e) => set("display_name", e.target.value)} placeholder={info.label.split(" (")[0]} maxLength={100} />
          </Field>
          {f.kind === "microsoft" ? (
            <Field label="Tenant" htmlFor="idp-tenant" hint="Your tenant ID or domain; or organizations, common, consumers.">
              <input
                id="idp-tenant"
                className="input font-mono text-sm"
                value={f.tenant}
                onChange={(e) => {
                  const tenant = e.target.value;
                  setF((prev) => ({ ...prev, tenant, trust_email: prev.trust_email && trustAllowed(prev.kind, tenant) }));
                }}
                autoComplete="off"
                spellCheck={false}
              />
            </Field>
          ) : f.kind === "oidc" ? (
            <Field label="Issuer URL" htmlFor="idp-issuer" hint="Discovery is read from <issuer>/.well-known/openid-configuration.">
              <input id="idp-issuer" className="input font-mono text-sm" value={f.issuer} onChange={(e) => set("issuer", e.target.value)} placeholder="https://sso.example.org/realms/main" autoComplete="off" spellCheck={false} />
            </Field>
          ) : null}
        </div>

        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Client ID" htmlFor="idp-client">
            <input id="idp-client" className="input font-mono text-sm" value={f.client_id} onChange={(e) => set("client_id", e.target.value)} autoComplete="off" spellCheck={false} />
          </Field>
          <Field label="Client secret" htmlFor="idp-secret" hint={existing?.client_secret_set ? "A secret is saved (encrypted). Leave blank to keep it." : "Stored encrypted; never shown again."}>
            <input
              id="idp-secret"
              type="password"
              className="input font-mono text-sm"
              value={f.client_secret}
              onChange={(e) => set("client_secret", e.target.value)}
              placeholder={existing?.client_secret_set ? "Saved — leave blank to keep" : ""}
              autoComplete="new-password"
            />
          </Field>
        </div>

        <div className="grid gap-4 sm:grid-cols-2">
          <Field
            label="Allowed email domains"
            htmlFor="idp-domains"
            hint={f.kind === "google" ? "One per line. Empty = any. Google Workspace domains: the account must belong to one of them." : "One per line. Empty = any. Only verified addresses can match."}
          >
            <textarea id="idp-domains" className="textarea font-mono text-sm" rows={3} value={f.allowed_domains} onChange={(e) => set("allowed_domains", e.target.value)} placeholder="example.org" spellCheck={false} />
          </Field>
          <Field label="Scopes" htmlFor="idp-scopes" hint={`Leave blank for the default: ${existing?.default_scopes ?? (f.kind === "github" ? "read:user user:email" : "openid email profile")}`}>
            <input id="idp-scopes" className="input font-mono text-sm" value={f.scopes} onChange={(e) => set("scopes", e.target.value)} autoComplete="off" spellCheck={false} />
          </Field>
        </div>

        {multiTenant ? (
          <Alert kind="warning" title="Accounts from any Microsoft organisation">
            With {f.tenant.trim() ? `“${f.tenant.trim()}”` : "no tenant (common)"} anyone with a work or school account in any organisation
            {f.tenant.trim().toLowerCase() === "organizations" ? "" : ", or a personal Microsoft account,"} can use this button. Any organisation&apos;s
            administrator can put any address in their users&apos; profiles, so addresses count as verified only when the token carries the{" "}
            <code>xms_edov</code> claim, and can&apos;t be marked as trusted. Enter your tenant ID or domain to admit only your organisation.
          </Alert>
        ) : null}
        {identityChanged ? (
          <Alert kind="warning" title="Connected accounts may stop matching">
            {existing!.linked_users} account{existing!.linked_users === 1 ? " is" : "s are"} connected through the current settings. Connections are
            tied to the issuer (for Microsoft, the tenant) that signed them in, and many providers give each client its own user IDs. After this
            change those people may have to sign in another way and connect the provider again from Settings.
          </Alert>
        ) : null}

        <Check checked={f.match_by_email} onChange={(v) => set("match_by_email", v)} title="Match existing accounts by email">
          When the provider confirms an address that belongs to an existing Virelo account, sign in to that account and connect the provider to it;
          the account owner is emailed. Administrator accounts are never matched. When off, people with an existing account connect the provider
          themselves under Settings → Connected accounts.
        </Check>
        {f.match_by_email && (f.kind === "oidc" || f.kind === "microsoft") ? (
          <Alert kind="warning">
            Only turn this on if this provider verifies email addresses and nobody can give their account an address they don&apos;t own. Whoever
            controls a provider account with a matching verified address gets into that Virelo account.
          </Alert>
        ) : null}

        {canTrust ? (
          <Check checked={f.trust_email} onChange={(v) => set("trust_email", v)} title="Treat email addresses from this provider as verified">
            For a provider where your organisation manages every account and its address: your own OpenID Connect server, or a single-tenant Entra
            app. Addresses then count as verified even without an <code>email_verified</code> claim.
          </Check>
        ) : null}
        {canTrust && f.trust_email ? (
          <Alert kind="danger" title="Every address from this provider will be believed">
            Anyone who can change the email address of their account at this provider can claim any address
            {f.match_by_email ? ", including those of existing Virelo accounts, and sign in to them" : " for a new Virelo account"}. Never use this
            where users or other organisations can edit their own address.
          </Alert>
        ) : null}
        <Check checked={f.enabled} onChange={(v) => set("enabled", v)} title="Enabled">
          Show “Continue with {f.display_name || info.label.split(" (")[0]}” on the sign-in page. New people still go through this
          installation&apos;s sign-up mode.
        </Check>

        {error ? <Alert kind="danger">{error}</Alert> : null}
        <div className="flex justify-end gap-2">
          <button type="button" className="btn btn-secondary" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <SubmitButton busy={busy}>{isNew ? "Add provider" : "Save changes"}</SubmitButton>
        </div>
      </form>
    </Dialog>
  );
}

function ProviderCard({ p, onEdit, onDelete, onChanged }: { p: IdentityProvider; onEdit: () => void; onDelete: () => void; onChanged: () => void }) {
  const [testing, setTesting] = useState(false);
  const [result, setResult] = useState<{ ok: boolean; text: string } | null>(null);

  const test = async () => {
    setTesting(true);
    setResult(null);
    try {
      const r = await api<{ issuer: string }>(`/api/admin/identity-providers/${p.id}/test`, { method: "POST" });
      setResult({ ok: true, text: `Discovery OK. Issuer: ${r.issuer}` });
    } catch (e) {
      setResult({ ok: false, text: errorMessage(e) });
    } finally {
      setTesting(false);
    }
  };

  const toggle = async () => {
    setResult(null);
    try {
      await api(`/api/admin/identity-providers/${p.id}`, { method: "PATCH", body: { enabled: !p.enabled } });
      onChanged();
    } catch (e) {
      setResult({ ok: false, text: errorMessage(e) });
    }
  };

  return (
    <Section
      title={
        <span className="flex flex-wrap items-center gap-2">
          {p.display_name}
          <span className="badge">{kindInfo(p.kind).label}</span>
          {p.usable ? <span className="badge badge-success">On sign-in page</span> : p.enabled ? <span className="badge badge-warning">Incomplete</span> : <span className="badge">Disabled</span>}
        </span>
      }
      description={`${p.linked_users} linked account${p.linked_users === 1 ? "" : "s"} · updated ${formatDateTime(p.updated_at)}`}
    >
      <dl className="grid gap-x-6 gap-y-3 text-sm sm:grid-cols-2">
        <div className="sm:col-span-2">
          <dt className="text-xs font-semibold uppercase tracking-wide text-subtle">Callback URL</dt>
          <dd className="mt-1 flex items-center gap-2">
            <code className="min-w-0 break-all font-mono text-xs">{p.redirect_uri}</code>
            <CopyButton text={p.redirect_uri} iconOnly label="Copy callback URL" />
          </dd>
        </div>
        <div>
          <dt className="text-xs font-semibold uppercase tracking-wide text-subtle">Client ID</dt>
          <dd className="mt-1 break-all font-mono text-xs">{p.client_id || "—"}</dd>
        </div>
        <div>
          <dt className="text-xs font-semibold uppercase tracking-wide text-subtle">Client secret</dt>
          <dd className="mt-1">{p.client_secret_set ? "Saved (encrypted)" : "Not set"}</dd>
        </div>
        {p.kind === "oidc" ? (
          <div className="sm:col-span-2">
            <dt className="text-xs font-semibold uppercase tracking-wide text-subtle">Issuer</dt>
            <dd className="mt-1 break-all font-mono text-xs">{p.issuer}</dd>
          </div>
        ) : null}
        {p.kind === "microsoft" ? (
          <div>
            <dt className="text-xs font-semibold uppercase tracking-wide text-subtle">Tenant</dt>
            <dd className="mt-1 font-mono text-xs">{p.tenant || "common"}</dd>
          </div>
        ) : null}
        <div>
          <dt className="text-xs font-semibold uppercase tracking-wide text-subtle">Allowed domains</dt>
          <dd className="mt-1">{p.allowed_domains.length ? p.allowed_domains.join(", ") : "Any"}</dd>
        </div>
        <div>
          <dt className="text-xs font-semibold uppercase tracking-wide text-subtle">Existing accounts</dt>
          <dd className="mt-1">{p.match_by_email ? "Matched by verified email (except administrators)" : "Connected from Settings only"}</dd>
        </div>
        {p.trust_email ? (
          <div>
            <dt className="text-xs font-semibold uppercase tracking-wide text-subtle">Email addresses</dt>
            <dd className="mt-1">
              <span className="badge badge-warning">Trusted as verified</span>
            </dd>
          </div>
        ) : null}
      </dl>
      {result ? (
        <Alert kind={result.ok ? "success" : "danger"} className="mt-4">
          {result.text}
        </Alert>
      ) : null}
      <div className="mt-5 flex flex-wrap gap-2">
        <button type="button" className="btn btn-secondary btn-sm" onClick={onEdit}>
          <IconPencil size={14} /> Edit
        </button>
        <button type="button" className="btn btn-secondary btn-sm" onClick={toggle}>
          {p.enabled ? "Disable" : "Enable"}
        </button>
        {p.kind !== "github" ? (
          <button type="button" className="btn btn-secondary btn-sm" onClick={test} disabled={testing}>
            {testing ? <span className="spinner" aria-hidden="true" /> : <IconRefresh size={14} />} Test discovery
          </button>
        ) : null}
        <button type="button" className="btn btn-ghost btn-sm text-danger" onClick={onDelete}>
          <IconTrash size={14} /> Delete
        </button>
      </div>
    </Section>
  );
}

export function IdentityPage() {
  const { data, error, loading, reload } = useApi<IdentityProvider[]>("/api/admin/identity-providers");
  const [editing, setEditing] = useState<IdentityProvider | "new" | null>(null);
  const [deleting, setDeleting] = useState<IdentityProvider | null>(null);

  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        title="Sign-in providers"
        description="Let people sign in with Google, Microsoft, GitHub or your own OpenID Connect provider. All are off until you add and enable them; nothing is contacted until then."
        actions={
          <button type="button" className="btn btn-primary" onClick={() => setEditing("new")}>
            <IconPlus size={16} /> Add provider
          </button>
        }
      />
      <Alert kind="info" title="How accounts are matched">
        A provider account signs in to an existing Virelo account when its owner connected it under Settings, or when the provider is set to
        match existing accounts by email and confirms the address (never for administrator accounts; the owner is emailed). New people follow
        the sign-up mode (approval, open or invitation only). Two-factor authentication still applies after single sign-on, and administrators
        always need it.
      </Alert>

      {error ? (
        <ErrorState title="Couldn't load sign-in providers" message={error} onRetry={() => reload()} />
      ) : loading && !data ? (
        <LoadingState label="Loading sign-in providers…" />
      ) : !data || data.length === 0 ? (
        <div className="card">
          <EmptyState
            icon={<IconKey size={22} />}
            title="No sign-in providers"
            action={
              <button type="button" className="btn btn-primary" onClick={() => setEditing("new")}>
                <IconPlus size={16} /> Add provider
              </button>
            }
          >
            People sign in with email and password or passkeys. Add a provider to offer single sign-on as well.
          </EmptyState>
        </div>
      ) : (
        data.map((p) => <ProviderCard key={p.id} p={p} onEdit={() => setEditing(p)} onDelete={() => setDeleting(p)} onChanged={() => reload(true)} />)
      )}

      {editing ? <ProviderForm editing={editing} onClose={() => setEditing(null)} onSaved={() => reload(true)} /> : null}
      <ConfirmDialog
        open={deleting !== null}
        onClose={() => setDeleting(null)}
        title={`Delete ${deleting?.display_name ?? "provider"}?`}
        confirmLabel="Delete provider"
        danger
        onConfirm={async () => {
          if (!deleting) return;
          await api(`/api/admin/identity-providers/${deleting.id}`, { method: "DELETE" });
          await reload(true);
        }}
      >
        {deleting?.linked_users
          ? `${deleting.linked_users} account${deleting.linked_users === 1 ? " is" : "s are"} linked to it and will be disconnected. People who only sign in this way will need “Forgot password” or a passkey.`
          : "No accounts are linked to it."}
      </ConfirmDialog>
    </div>
  );
}
