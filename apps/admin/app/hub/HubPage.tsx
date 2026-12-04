// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

// Community Hub administration: import policy, this installation's publisher key,
// package index sources and trusted publishers (routers/admin_hub.py).

import { useEffect, useState, type FormEvent } from "react";
import { IconKey, IconPlus, IconRefresh, IconTrash } from "@/components/icons";
import { Alert, ConfirmDialog, CopyButton, Dialog, EmptyState, ErrorState, Field, LoadingState, PageHeader, Section, Stat, SubmitButton } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { formatBytes, formatDateTime, relativeTime } from "@/lib/format";
import { useApi } from "@/lib/hooks";

type Policy = {
  allow_imports: boolean;
  require_signature: boolean;
  trusted_only: boolean;
  allow_sensitive_tools: boolean;
  allow_index_installs: boolean;
  deny_packages: string[];
};

type PublisherKey = { public_key: string; fingerprint: string; short_fingerprint: string; name: string; created_at: string };

type Overview = {
  policy: Policy;
  publisher_key: PublisherKey | null;
  installed_packages: number;
  sources: number;
  default_index_url: string;
  max_package_bytes: number;
  refresh_hours: number;
};

type Source = {
  id: string;
  url: string;
  name: string;
  enabled: boolean;
  is_default: boolean;
  status: "pending" | "ok" | "error";
  error: string;
  package_count: number;
  fetched_at: string | null;
  created_at: string | null;
};

type Trust = "own" | "trusted" | "tofu" | "blocked";

type Publisher = {
  fingerprint: string;
  short_fingerprint: string;
  public_key: string;
  name: string;
  trust: Trust;
  note: string;
  first_package: string;
  first_seen_at: string | null;
  updated_at: string | null;
};

const TRUST: Record<Trust, { label: string; badge: string; help: string }> = {
  own: { label: "This installation", badge: "badge-accent", help: "Packages exported here are signed with it." },
  trusted: { label: "Trusted", badge: "badge-success", help: "Counts as verified; allowed when only trusted packages may be imported." },
  tofu: { label: "Seen", badge: "badge-info", help: "Recorded the first time a package with this key was imported. A different key for the same package needs confirmation." },
  blocked: { label: "Blocked", badge: "badge-danger", help: "Packages signed with this key are refused." },
};

const POLICY_FIELDS: { key: Exclude<keyof Policy, "deny_packages">; label: string; help: string }[] = [
  { key: "allow_imports", label: "Allow imports", help: "Off: nobody can import packages. Exporting still works." },
  { key: "allow_index_installs", label: "Allow installs from package indexes", help: "Off: packages can only be imported from uploaded files." },
  { key: "require_signature", label: "Require a valid signature", help: "Unsigned packages are refused." },
  { key: "trusted_only", label: "Only trusted publishers", help: "Only packages signed by this installation or a key you mark as trusted." },
  {
    key: "allow_sensitive_tools",
    label: "Allow high-risk tools in imported agents",
    help: "Off: tools such as code writes, media generation or web requests are always removed. On: the importer still has to confirm each one.",
  },
];

function PolicySection({ initial, onSaved }: { initial: Policy; onSaved: () => void }) {
  const [p, setP] = useState(initial);
  const [deny, setDeny] = useState(initial.deny_packages.join("\n"));
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ kind: "success" | "danger"; text: string } | null>(null);
  useEffect(() => {
    setP(initial);
    setDeny(initial.deny_packages.join("\n"));
  }, [initial]);

  const save = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setMsg(null);
    try {
      const deny_packages = deny
        .split("\n")
        .map((x) => x.trim())
        .filter(Boolean);
      await api("/admin/hub/policy", { method: "PUT", body: { ...p, deny_packages } });
      setMsg({ kind: "success", text: "Policy saved." });
      onSaved();
    } catch (err) {
      setMsg({ kind: "danger", text: errorMessage(err) });
    } finally {
      setBusy(false);
    }
  };

  return (
    <Section title="Import policy" description="Applies to every workspace. Package previews show which rule blocks an import.">
      <form onSubmit={save} className="flex flex-col gap-4">
        {msg ? <Alert kind={msg.kind}>{msg.text}</Alert> : null}
        <ul className="flex flex-col gap-3">
          {POLICY_FIELDS.map((f) => (
            <li key={f.key}>
              <label className="flex items-start gap-3">
                <input type="checkbox" className="mt-0.5 h-4 w-4 accent-[var(--accent)]" checked={p[f.key]} onChange={(e) => setP({ ...p, [f.key]: e.target.checked })} />
                <span>
                  <span className="text-sm font-medium">{f.label}</span>
                  <span className="block text-xs text-muted">{f.help}</span>
                </span>
              </label>
            </li>
          ))}
        </ul>
        <Field label="Blocked package names" htmlFor="hub-deny" hint="One per line. Patterns such as crypto-* are allowed.">
          <textarea id="hub-deny" className="textarea min-h-20 font-mono text-xs" value={deny} onChange={(e) => setDeny(e.target.value)} spellCheck={false} />
        </Field>
        <div className="flex justify-end">
          <SubmitButton busy={busy}>Save policy</SubmitButton>
        </div>
      </form>
    </Section>
  );
}

function KeySection({ k, onChanged }: { k: PublisherKey | null; onChanged: () => void }) {
  const [dialog, setDialog] = useState<"create" | "rotate" | "rename" | null>(null);
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const open = (a: "create" | "rotate" | "rename") => {
    setName(k?.name ?? "");
    setError(null);
    setDialog(a);
  };
  const run = async (e: FormEvent) => {
    e.preventDefault();
    if (!dialog) return;
    setBusy(true);
    setError(null);
    try {
      await api("/admin/hub/publisher-key", { body: { action: dialog, name: name.trim() || null } });
      setDialog(null);
      onChanged();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Section title="Publisher key" description="An ed25519 key that signs packages exported from this installation. The private half is stored encrypted and never leaves the server.">
      {k ? (
        <dl className="grid gap-x-6 gap-y-2 text-sm sm:grid-cols-[10rem_1fr]">
          <dt className="text-muted">Publisher name</dt>
          <dd>{k.name || "—"}</dd>
          <dt className="text-muted">Fingerprint</dt>
          <dd className="flex flex-wrap items-center gap-2">
            <code className="kbd break-all">{k.short_fingerprint}</code>
            <CopyButton text={k.fingerprint} label="Copy full fingerprint" />
          </dd>
          <dt className="text-muted">Public key</dt>
          <dd className="flex flex-wrap items-center gap-2">
            <code className="break-all text-xs">{k.public_key}</code>
            <CopyButton text={k.public_key} label="Copy" />
          </dd>
          <dt className="text-muted">Created</dt>
          <dd>{formatDateTime(k.created_at)}</dd>
        </dl>
      ) : (
        <p className="text-sm text-muted">No key yet. One is created automatically the first time someone exports a signed package, or create it now.</p>
      )}
      <p className="mt-3 text-xs text-muted">Publish the fingerprint where people download your packages (for example the README of your hub repository) so they can check it.</p>
      <div className="mt-4 flex flex-wrap gap-2">
        {k ? (
          <>
            <button type="button" className="btn btn-secondary btn-sm" onClick={() => open("rename")}>
              Rename
            </button>
            <button type="button" className="btn btn-secondary btn-sm" onClick={() => open("rotate")}>
              <IconRefresh size={14} /> Rotate key
            </button>
          </>
        ) : (
          <button type="button" className="btn btn-primary btn-sm" onClick={() => open("create")}>
            <IconKey size={14} /> Create key
          </button>
        )}
      </div>
      <Dialog
        open={dialog !== null}
        onClose={() => setDialog(null)}
        title={dialog === "rotate" ? "Rotate the publisher key" : dialog === "rename" ? "Rename the publisher" : "Create the publisher key"}
      >
        <form onSubmit={run} className="flex flex-col gap-4">
          {error ? <Alert kind="danger">{error}</Alert> : null}
          {dialog === "rotate" ? (
            <Alert kind="warning">
              New exports are signed with a new key. Installations that imported your packages will be asked to accept the new key on their next update. The old key stays
              trusted here.
            </Alert>
          ) : null}
          <Field label="Publisher name" htmlFor="hub-pub-name" hint="Shown to people who import your packages.">
            <input id="hub-pub-name" className="input" value={name} onChange={(e) => setName(e.target.value)} maxLength={200} required={dialog === "rename"} />
          </Field>
          <div className="flex justify-end gap-2">
            <button type="button" className="btn btn-secondary" onClick={() => setDialog(null)}>
              Cancel
            </button>
            <SubmitButton busy={busy} className={dialog === "rotate" ? "btn btn-danger" : "btn btn-primary"}>
              {dialog === "rotate" ? "Rotate" : dialog === "rename" ? "Save" : "Create"}
            </SubmitButton>
          </div>
        </form>
      </Dialog>
    </Section>
  );
}

function SourcesSection({ defaultUrl, refreshHours }: { defaultUrl: string; refreshHours: number }) {
  const sources = useApi<Source[]>("/admin/hub/sources");
  const [adding, setAdding] = useState(false);
  const [url, setUrl] = useState("");
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [rowError, setRowError] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<Source | null>(null);
  const reload = sources.reload;

  // While a refresh is pending, poll quietly.
  const pending = sources.data?.some((s) => s.enabled && s.status === "pending");
  useEffect(() => {
    if (!pending) return;
    const t = window.setInterval(() => reload(true), 3000);
    return () => window.clearInterval(t);
  }, [pending, reload]);

  const add = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api("/admin/hub/sources", { body: { url: url.trim(), name: name.trim(), enabled: true } });
      setAdding(false);
      setUrl("");
      setName("");
      reload(true);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };
  const act = async (fn: () => Promise<unknown>) => {
    setRowError(null);
    try {
      await fn();
      await reload(true);
    } catch (err) {
      setRowError(errorMessage(err));
    }
  };
  // Show the new switch position at once; it reverts if the request fails.
  const [toggling, setToggling] = useState<Record<string, boolean>>({});
  const toggle = async (s: Source, enabled: boolean) => {
    setToggling((t) => ({ ...t, [s.id]: enabled }));
    await act(() => api(`/admin/hub/sources/${s.id}`, { method: "PATCH", body: { enabled } }));
    setToggling(({ [s.id]: _, ...rest }) => rest);
  };

  return (
    <Section
      title="Package indexes"
      description={`Static index.json files served over https, for example from a Git repository with Pages. Refreshed every ${refreshHours} hours${refreshHours ? "" : " (automatic refresh is off)"}; nothing is sent to them except the request itself.`}
    >
      <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
        <p className="text-xs text-muted">
          Default index (VIRELO_HUB_DEFAULT_INDEX_URL): {defaultUrl ? <code className="kbd break-all">{defaultUrl}</code> : <span>not set</span>}
        </p>
        <button type="button" className="btn btn-primary btn-sm" onClick={() => setAdding(true)}>
          <IconPlus size={14} /> Add index
        </button>
      </div>
      {rowError ? (
        <Alert kind="danger" className="mb-3">
          {rowError}
        </Alert>
      ) : null}
      {sources.error ? (
        <ErrorState message={sources.error} onRetry={() => reload()} />
      ) : !sources.data ? (
        <LoadingState />
      ) : sources.data.length === 0 ? (
        <EmptyState title="No package indexes">Add the address of an index.json to let people browse and install packages from it.</EmptyState>
      ) : (
        <div className="overflow-x-auto">
          <table className="table">
            <thead>
              <tr>
                <th scope="col">Index</th>
                <th scope="col">Status</th>
                <th scope="col">Packages</th>
                <th scope="col">Enabled</th>
                <th scope="col">
                  <span className="sr-only">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {sources.data.map((s) => (
                <tr key={s.id}>
                  <td className="max-w-md">
                    <div className="font-medium">
                      {s.name} {s.is_default ? <span className="badge">default</span> : null}
                    </div>
                    <div className="break-all text-xs text-muted">{s.url}</div>
                  </td>
                  <td>
                    <span className={`badge ${s.status === "ok" ? "badge-success" : s.status === "error" ? "badge-danger" : ""}`}>
                      {s.status === "ok" ? "OK" : s.status === "error" ? "Error" : "Pending"}
                    </span>
                    {s.fetched_at ? <div className="text-xs text-subtle">checked {relativeTime(s.fetched_at)}</div> : null}
                    {s.error ? <div className="max-w-xs text-xs text-danger">{s.error}</div> : null}
                  </td>
                  <td>{s.package_count}</td>
                  <td>
                    <input
                      type="checkbox"
                      className="h-4 w-4 accent-[var(--accent)]"
                      aria-label={`Enable ${s.name}`}
                      checked={toggling[s.id] ?? s.enabled}
                      disabled={s.id in toggling}
                      onChange={(e) => toggle(s, e.target.checked)}
                    />
                  </td>
                  <td className="whitespace-nowrap text-right">
                    <button
                      type="button"
                      className="btn btn-ghost btn-sm"
                      disabled={!(toggling[s.id] ?? s.enabled)}
                      onClick={() => act(() => api(`/admin/hub/sources/${s.id}/refresh`, { method: "POST" }))}
                    >
                      <IconRefresh size={14} /> Refresh
                    </button>
                    <button type="button" className="btn btn-ghost btn-sm" aria-label={`Remove ${s.name}`} onClick={() => setDeleting(s)}>
                      <IconTrash size={14} />
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <Dialog open={adding} onClose={() => setAdding(false)} title="Add a package index">
        <form onSubmit={add} className="flex flex-col gap-4">
          {error ? <Alert kind="danger">{error}</Alert> : null}
          <Field label="Index address" htmlFor="hub-src-url" hint="https only. Addresses on private networks are refused.">
            <input id="hub-src-url" className="input" type="url" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://example.org/virelo-hub/index.json" required />
          </Field>
          <Field label="Name (optional)" htmlFor="hub-src-name">
            <input id="hub-src-name" className="input" value={name} onChange={(e) => setName(e.target.value)} maxLength={200} />
          </Field>
          <div className="flex justify-end gap-2">
            <button type="button" className="btn btn-secondary" onClick={() => setAdding(false)}>
              Cancel
            </button>
            <SubmitButton busy={busy}>Add</SubmitButton>
          </div>
        </form>
      </Dialog>
      <ConfirmDialog
        open={deleting !== null}
        onClose={() => setDeleting(null)}
        danger
        confirmLabel="Remove"
        title={`Remove ${deleting?.name ?? ""}?`}
        onConfirm={async () => {
          if (!deleting) return;
          await api(`/admin/hub/sources/${deleting.id}`, { method: "DELETE" });
          setDeleting(null);
          reload(true);
        }}
      >
        Its packages disappear from Browse. Packages already installed stay installed.
      </ConfirmDialog>
    </Section>
  );
}

function PublishersSection() {
  const pubs = useApi<Publisher[]>("/admin/hub/publishers");
  const [adding, setAdding] = useState(false);
  const [form, setForm] = useState({ public_key: "", name: "", trust: "trusted" as "trusted" | "blocked", note: "" });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [rowError, setRowError] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<Publisher | null>(null);
  const reload = pubs.reload;

  const add = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api("/admin/hub/publishers", { body: { ...form, public_key: form.public_key.trim(), name: form.name.trim() } });
      setAdding(false);
      setForm({ public_key: "", name: "", trust: "trusted", note: "" });
      reload(true);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };
  const setTrust = async (p: Publisher, trust: Trust) => {
    setRowError(null);
    try {
      await api(`/admin/hub/publishers/${p.fingerprint}`, { method: "PATCH", body: { trust } });
      reload(true);
    } catch (err) {
      setRowError(errorMessage(err));
    }
  };

  return (
    <Section
      title="Publishers"
      description="Signing keys this installation knows. A key is recorded the first time a package signed with it is imported (trust on first use); mark keys you have checked as trusted, or block them."
    >
      <div className="mb-4 flex justify-end">
        <button type="button" className="btn btn-secondary btn-sm" onClick={() => setAdding(true)}>
          <IconPlus size={14} /> Add a key
        </button>
      </div>
      {rowError ? (
        <Alert kind="danger" className="mb-3">
          {rowError}
        </Alert>
      ) : null}
      {pubs.error ? (
        <ErrorState message={pubs.error} onRetry={() => reload()} />
      ) : !pubs.data ? (
        <LoadingState />
      ) : pubs.data.length === 0 ? (
        <EmptyState title="No publishers yet">Keys appear here when packages are exported or imported.</EmptyState>
      ) : (
        <div className="overflow-x-auto">
          <table className="table">
            <thead>
              <tr>
                <th scope="col">Publisher</th>
                <th scope="col">Fingerprint</th>
                <th scope="col">Trust</th>
                <th scope="col">First seen</th>
                <th scope="col">
                  <span className="sr-only">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {pubs.data.map((p) => (
                <tr key={p.fingerprint}>
                  <td>
                    <div className="font-medium">{p.name || "Unnamed"}</div>
                    {p.first_package ? <div className="text-xs text-muted">first package: {p.first_package}</div> : null}
                    {p.note ? <div className="text-xs text-muted">{p.note}</div> : null}
                  </td>
                  <td>
                    <code className="kbd" title={p.fingerprint}>
                      {p.short_fingerprint}
                    </code>
                  </td>
                  <td>
                    {p.trust === "own" ? (
                      <span className={`badge ${TRUST.own.badge}`} title={TRUST.own.help}>
                        {TRUST.own.label}
                      </span>
                    ) : (
                      <select
                        className="select-sm"
                        aria-label={`Trust for ${p.name || p.short_fingerprint}`}
                        value={p.trust}
                        onChange={(e) => setTrust(p, e.target.value as Trust)}
                        title={TRUST[p.trust].help}
                      >
                        {(["trusted", "tofu", "blocked"] as const).map((t) => (
                          <option key={t} value={t}>
                            {TRUST[t].label}
                          </option>
                        ))}
                      </select>
                    )}
                  </td>
                  <td className="whitespace-nowrap text-sm">{formatDateTime(p.first_seen_at)}</td>
                  <td className="text-right">
                    {p.trust !== "own" ? (
                      <button type="button" className="btn btn-ghost btn-sm" aria-label={`Forget ${p.name || p.short_fingerprint}`} onClick={() => setDeleting(p)}>
                        <IconTrash size={14} />
                      </button>
                    ) : null}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <ul className="mt-4 grid gap-1 text-xs text-muted sm:grid-cols-2">
        {(Object.keys(TRUST) as Trust[]).map((t) => (
          <li key={t}>
            <span className={`badge ${TRUST[t].badge}`}>{TRUST[t].label}</span> {TRUST[t].help}
          </li>
        ))}
      </ul>
      <Dialog open={adding} onClose={() => setAdding(false)} title="Add a publisher key">
        <form onSubmit={add} className="flex flex-col gap-4">
          {error ? <Alert kind="danger">{error}</Alert> : null}
          <Field label="Public key" htmlFor="hub-pk" hint="The base64 ed25519 public key the publisher shows on their admin Hub page.">
            <input id="hub-pk" className="input font-mono text-xs" value={form.public_key} onChange={(e) => setForm({ ...form, public_key: e.target.value })} required />
          </Field>
          <Field label="Name" htmlFor="hub-pk-name">
            <input id="hub-pk-name" className="input" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} maxLength={200} />
          </Field>
          <Field label="Trust" htmlFor="hub-pk-trust">
            <select id="hub-pk-trust" className="input" value={form.trust} onChange={(e) => setForm({ ...form, trust: e.target.value as "trusted" | "blocked" })}>
              <option value="trusted">Trusted</option>
              <option value="blocked">Blocked</option>
            </select>
          </Field>
          <Field label="Note" htmlFor="hub-pk-note" hint="For example where you checked the fingerprint.">
            <input id="hub-pk-note" className="input" value={form.note} onChange={(e) => setForm({ ...form, note: e.target.value })} maxLength={500} />
          </Field>
          <div className="flex justify-end gap-2">
            <button type="button" className="btn btn-secondary" onClick={() => setAdding(false)}>
              Cancel
            </button>
            <SubmitButton busy={busy}>Add key</SubmitButton>
          </div>
        </form>
      </Dialog>
      <ConfirmDialog
        open={deleting !== null}
        onClose={() => setDeleting(null)}
        danger
        confirmLabel="Forget"
        title={`Forget ${deleting?.name || deleting?.short_fingerprint || ""}?`}
        onConfirm={async () => {
          if (!deleting) return;
          await api(`/admin/hub/publishers/${deleting.fingerprint}`, { method: "DELETE" });
          setDeleting(null);
          reload(true);
        }}
      >
        The next package signed with this key is treated as coming from a new publisher.
      </ConfirmDialog>
    </Section>
  );
}

export function HubPage() {
  const ov = useApi<Overview>("/admin/hub");
  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        title="Community Hub"
        description="Packages of agents, automations, templates, prompt libraries and knowledge that people share between installations. No accounts, payments or tracking: just files and static indexes."
      />
      {ov.error ? (
        <ErrorState message={ov.error} onRetry={() => ov.reload()} />
      ) : !ov.data ? (
        <LoadingState />
      ) : (
        <>
          <div className="grid gap-3 sm:grid-cols-3">
            <Stat label="Installed packages" value={ov.data.installed_packages}>
              Across all workspaces
            </Stat>
            <Stat label="Package indexes" value={ov.data.sources} />
            <Stat label="Largest package" value={formatBytes(ov.data.max_package_bytes)} />
          </div>
          <PolicySection initial={ov.data.policy} onSaved={() => ov.reload(true)} />
          <KeySection k={ov.data.publisher_key} onChanged={() => ov.reload(true)} />
          <SourcesSection defaultUrl={ov.data.default_index_url} refreshHours={ov.data.refresh_hours} />
          <PublishersSection />
        </>
      )}
    </div>
  );
}
