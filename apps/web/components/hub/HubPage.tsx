// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { api, errorMessage } from "@/lib/api";
import { useRouteWorkspace } from "@/lib/app-context";
import { formatBytes, formatDate, relativeTime } from "@/lib/format";
import { KIND_LABELS, shortFingerprint, type HubImport, type HubKind, type IndexPackage, type InstalledPackage, type HubSource } from "@/lib/hub";
import { canWrite, type Workspace } from "@/lib/types";
import { TopBar } from "../AppShell";
import { IconExternal, IconRefresh, IconSearch, IconTrash } from "../icons";
import { Alert, Dialog, EmptyState, ErrorState, PageHeader, Tabs } from "../ui";
import { ExportView } from "./ExportView";
import { IconPackage, IconSignature } from "./icons";
import { ImportView } from "./ImportView";
import { LibraryView } from "./LibraryView";

type Tab = "installed" | "browse" | "import" | "export" | "library";

export function SignatureBadge({ status, trust }: { status: string; trust?: string | null }) {
  if (status === "invalid") return <span className="badge badge-danger">Invalid signature</span>;
  if (status !== "valid") return <span className="badge badge-warning">Unsigned</span>;
  if (trust === "own") return <span className="badge badge-success">Signed by this installation</span>;
  if (trust === "trusted") return <span className="badge badge-success">Trusted publisher</span>;
  if (trust === "blocked") return <span className="badge badge-danger">Blocked publisher</span>;
  if (trust === "tofu") return <span className="badge badge-info">Signed (seen before)</span>;
  return <span className="badge badge-info">Signed (new publisher)</span>;
}

export function KindBadges({ kinds }: { kinds: HubKind[] }) {
  return (
    <span className="flex flex-wrap gap-1">
      {kinds.map((k) => (
        <span key={k} className="badge">
          {KIND_LABELS[k] ?? k}
        </span>
      ))}
    </span>
  );
}

/* ------------------------------------------------------------------ installed */

function InstalledView({ ws, onOpenImport }: { ws: Workspace; onOpenImport: (id: string) => void }) {
  const writable = canWrite(ws.role);
  const [rows, setRows] = useState<InstalledPackage[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [removing, setRemoving] = useState<InstalledPackage | null>(null);
  const [removeItems, setRemoveItems] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      setRows(await api<InstalledPackage[]>(`/workspaces/${ws.id}/hub/installed`));
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [ws.id]);
  useEffect(() => {
    load();
  }, [load]);

  const update = async (p: InstalledPackage) => {
    if (!p.update) return;
    setBusy(p.id);
    setActionError(null);
    try {
      const imp = await api<HubImport>(`/workspaces/${ws.id}/hub/imports/from-index`, {
        body: { source_id: p.update.source_id, name: p.name, version: p.update.version },
      });
      onOpenImport(imp.id);
    } catch (e) {
      setActionError(errorMessage(e));
    } finally {
      setBusy(null);
    }
  };

  const remove = async () => {
    if (!removing) return;
    setBusy(removing.id);
    setActionError(null);
    try {
      const r = await api<{ removed: string[]; kept: string[] }>(`/hub/installed/${removing.id}?remove_items=${removeItems}`, { method: "DELETE" });
      setNotice(
        removeItems
          ? `Removed ${removing.name}${r.removed.length ? ` and ${r.removed.length} item${r.removed.length === 1 ? "" : "s"} it created` : ""}.${r.kept.length ? ` Kept: ${r.kept.join(", ")}.` : ""}`
          : `${removing.name} is no longer listed; its items stay in the workspace.`,
      );
      setRemoving(null);
      load();
    } catch (e) {
      setActionError(errorMessage(e));
    } finally {
      setBusy(null);
    }
  };

  if (error) return <ErrorState title="Couldn't load installed packages" message={error} onRetry={load} className="card" />;
  if (rows === null)
    return (
      <div className="flex flex-col gap-3" role="status" aria-label="Loading installed packages">
        <div className="skeleton h-24" />
        <div className="skeleton h-24" />
      </div>
    );
  return (
    <div className="flex flex-col gap-3">
      {notice ? (
        <Alert kind="success" action={<button type="button" className="btn btn-ghost btn-sm" onClick={() => setNotice(null)}>Dismiss</button>}>
          {notice}
        </Alert>
      ) : null}
      {actionError ? <Alert kind="danger">{actionError}</Alert> : null}
      {rows.length === 0 ? (
        <EmptyState className="card" icon={<IconPackage size={22} />} title="No packages installed">
          Packages bundle agents, automations, templates, prompt libraries and knowledge. Import a .vpkg file or browse a Hub
          index to install one.
        </EmptyState>
      ) : (
        <ul className="flex flex-col gap-3" aria-label="Installed packages">
          {rows.map((p) => (
            <li key={p.id} className="card p-4">
              <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <h3 className="text-base font-semibold">{p.name}</h3>
                    <span className="badge">v{p.version}</span>
                    <SignatureBadge status={p.signature_status} trust={p.signer_trust} />
                    {p.update ? <span className="badge badge-accent">Update: v{p.update.version}</span> : null}
                  </div>
                  {p.description ? <p className="mt-1 text-sm text-muted">{p.description}</p> : null}
                  <p className="mt-1 text-xs text-subtle">
                    {p.author} · {p.licence} · installed {formatDate(p.installed_at)}
                    {p.updated_at && p.updated_at !== p.installed_at ? ` · updated ${relativeTime(p.updated_at)}` : ""}
                  </p>
                  {p.signer_fingerprint ? (
                    <p className="mt-1 flex items-center gap-1 text-xs text-subtle">
                      <IconSignature size={13} /> {p.signer_name || "Signer"} <code className="kbd">{shortFingerprint(p.signer_fingerprint)}</code>
                    </p>
                  ) : null}
                  <div className="mt-2">
                    <KindBadges kinds={p.kinds} />
                  </div>
                  {p.items.length ? (
                    <details className="mt-2 text-sm">
                      <summary className="cursor-pointer text-muted">{p.items.length} item{p.items.length === 1 ? "" : "s"}</summary>
                      <ul className="mt-1 list-disc pl-5 text-muted">
                        {p.items.map((i) => (
                          <li key={`${i.kind}:${i.key}`}>
                            {KIND_LABELS[i.kind] ?? i.kind}: {i.name} <span className="text-subtle">({i.action})</span>
                          </li>
                        ))}
                      </ul>
                    </details>
                  ) : null}
                </div>
                {writable ? (
                  <div className="flex shrink-0 flex-wrap gap-2">
                    {p.update ? (
                      <button type="button" className="btn btn-primary btn-sm" onClick={() => update(p)} disabled={busy === p.id}>
                        {busy === p.id ? <span className="spinner" aria-hidden="true" /> : <IconRefresh size={14} />} Update
                      </button>
                    ) : null}
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      onClick={() => {
                        setRemoveItems(false);
                        setRemoving(p);
                      }}
                    >
                      <IconTrash size={14} /> Remove
                    </button>
                  </div>
                ) : null}
              </div>
            </li>
          ))}
        </ul>
      )}
      <Dialog
        open={removing !== null}
        onClose={() => busy === null && setRemoving(null)}
        title={`Remove ${removing?.name ?? "package"}?`}
        footer={
          <>
            <button type="button" className="btn btn-secondary" onClick={() => setRemoving(null)} disabled={busy !== null}>
              Cancel
            </button>
            <button type="button" className="btn btn-danger" onClick={remove} disabled={busy !== null}>
              {busy !== null ? <span className="spinner" aria-hidden="true" /> : null} Remove
            </button>
          </>
        }
      >
        <p className="text-sm text-muted">The package is no longer listed as installed. Updates for it are no longer offered.</p>
        <label className="mt-3 flex items-start gap-2 text-sm">
          <input type="checkbox" className="mt-0.5 h-4 w-4 accent-[var(--accent)]" checked={removeItems} onChange={(e) => setRemoveItems(e.target.checked)} />
          <span>Also delete the agents, automations, templates and collections it created. Items it replaced are kept.</span>
        </label>
        {actionError ? (
          <Alert kind="danger" className="mt-3">
            {actionError}
          </Alert>
        ) : null}
      </Dialog>
    </div>
  );
}

/* ------------------------------------------------------------------ browse */

function BrowseView({ ws, onOpenImport }: { ws: Workspace; onOpenImport: (id: string) => void }) {
  const writable = canWrite(ws.role);
  const [q, setQ] = useState("");
  const [kind, setKind] = useState("");
  const [data, setData] = useState<{ sources: HubSource[]; packages: IndexPackage[]; total: number } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [versions, setVersions] = useState<Record<string, string>>({});

  const load = useCallback(
    async (query: string, k: string) => {
      setError(null);
      try {
        const params = new URLSearchParams();
        if (query) params.set("q", query);
        if (k) params.set("kind", k);
        setData(await api(`/workspaces/${ws.id}/hub/browse?${params.toString()}`));
      } catch (e) {
        setError(errorMessage(e));
      }
    },
    [ws.id],
  );
  useEffect(() => {
    const t = setTimeout(() => load(q, kind), 250);
    return () => clearTimeout(t);
  }, [q, kind, load]);

  const install = async (p: IndexPackage) => {
    const key = `${p.source_id}:${p.name}`;
    setBusy(key);
    setActionError(null);
    try {
      const imp = await api<HubImport>(`/workspaces/${ws.id}/hub/imports/from-index`, {
        body: { source_id: p.source_id, name: p.name, version: versions[key] || p.latest },
      });
      onOpenImport(imp.id);
    } catch (e) {
      setActionError(errorMessage(e));
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-col gap-2 sm:flex-row">
        <label className="relative flex-1">
          <span className="sr-only">Search packages</span>
          <IconSearch size={16} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-subtle" />
          <input className="input pl-9" placeholder="Search packages" value={q} onChange={(e) => setQ(e.target.value)} maxLength={200} />
        </label>
        <label className="sm:w-56">
          <span className="sr-only">Kind</span>
          <select className="input" value={kind} onChange={(e) => setKind(e.target.value)}>
            <option value="">All kinds</option>
            {(Object.keys(KIND_LABELS) as HubKind[]).map((k) => (
              <option key={k} value={k}>
                {KIND_LABELS[k]}
              </option>
            ))}
          </select>
        </label>
      </div>
      {actionError ? <Alert kind="danger">{actionError}</Alert> : null}
      {error ? (
        <ErrorState title="Couldn't load the Hub indexes" message={error} onRetry={() => load(q, kind)} className="card" />
      ) : data === null ? (
        <div className="skeleton h-40" role="status" aria-label="Loading packages" />
      ) : data.sources.length === 0 ? (
        <EmptyState className="card" icon={<IconPackage size={22} />} title="No Hub indexes configured">
          There is no central Virelo store. An administrator can add Hub indexes (any HTTPS address serving an index.json, for
          example a GitHub Pages site) in the admin console. You can always import .vpkg files directly.
        </EmptyState>
      ) : (
        <>
          <ul className="flex flex-wrap gap-2 text-xs text-muted" aria-label="Hub indexes">
            {data.sources.map((s) => (
              <li key={s.id} className="badge" title={s.url}>
                {s.name} · {s.package_count} package{s.package_count === 1 ? "" : "s"}
                {s.status === "error" ? <span className="text-danger"> · unreachable</span> : null}
                {s.fetched_at ? ` · ${relativeTime(s.fetched_at)}` : s.status === "pending" ? " · not fetched yet" : ""}
              </li>
            ))}
          </ul>
          {data.packages.length === 0 ? (
            <EmptyState className="card" icon={<IconSearch size={22} />} title="No packages found">
              {q || kind ? "Try other words or another kind." : "The configured indexes list no packages yet."}
            </EmptyState>
          ) : (
            <ul className="grid gap-3 md:grid-cols-2" aria-label="Packages">
              {data.packages.map((p) => {
                const key = `${p.source_id}:${p.name}`;
                return (
                  <li key={key} className="card flex flex-col gap-2 p-4">
                    <div className="flex flex-wrap items-center gap-2">
                      <h3 className="font-semibold">{p.name}</h3>
                      <span className="badge">v{p.latest}</span>
                      {p.installed_version ? (
                        <span className={`badge ${p.update_available ? "badge-accent" : "badge-success"}`}>
                          {p.update_available ? `Installed v${p.installed_version} · update` : "Installed"}
                        </span>
                      ) : null}
                    </div>
                    {p.description ? <p className="text-sm text-muted">{p.description}</p> : null}
                    <p className="text-xs text-subtle">
                      {p.author || "Unknown author"} · {p.licence || "licence not stated"} · from {p.source_name}
                    </p>
                    <KindBadges kinds={p.kinds} />
                    <div className="mt-auto flex flex-wrap items-center gap-2 pt-2">
                      {p.homepage ? (
                        <a className="btn btn-ghost btn-sm" href={p.homepage} target="_blank" rel="noopener noreferrer">
                          <IconExternal size={14} /> Homepage
                        </a>
                      ) : null}
                      {writable ? (
                        <>
                          {p.versions.length > 1 ? (
                            <select
                              className="input select-sm w-auto"
                              aria-label={`Version of ${p.name}`}
                              value={versions[key] || p.latest}
                              onChange={(e) => setVersions((v) => ({ ...v, [key]: e.target.value }))}
                            >
                              {p.versions.map((v) => (
                                <option key={v.version} value={v.version}>
                                  v{v.version}
                                  {v.size ? ` (${formatBytes(v.size)})` : ""}
                                </option>
                              ))}
                            </select>
                          ) : null}
                          <button type="button" className="btn btn-primary btn-sm" onClick={() => install(p)} disabled={busy === key}>
                            {busy === key ? <span className="spinner" aria-hidden="true" /> : null}
                            {p.installed_version ? "Review and install" : "Install"}
                          </button>
                        </>
                      ) : null}
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
        </>
      )}
    </div>
  );
}

/* ------------------------------------------------------------------ page */

const TABS: { value: Tab; label: string }[] = [
  { value: "installed", label: "Installed" },
  { value: "browse", label: "Browse" },
  { value: "import", label: "Import" },
  { value: "export", label: "Export" },
  { value: "library", label: "Library" },
];

function HubView({ ws }: { ws: Workspace }) {
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const tab = (TABS.find((t) => t.value === params.get("tab"))?.value ?? "installed") as Tab;
  const importId = params.get("import");

  const go = useCallback(
    (t: Tab, extra?: Record<string, string>) => {
      const qs = new URLSearchParams({ tab: t, ...(extra ?? {}) });
      router.replace(`${pathname}?${qs.toString()}`, { scroll: false });
    },
    [router, pathname],
  );
  const openImport = useCallback((id: string) => go("import", { import: id }), [go]);

  return (
    <div className="scroll-thin min-h-0 flex-1 overflow-y-auto">
      <div className="mx-auto flex w-full max-w-6xl flex-col gap-5 px-4 py-6 sm:px-6 sm:py-8">
        <PageHeader
          title="Community Hub"
          description="Share agents, automations, templates, prompt libraries and knowledge as signed packages. Free and self-hosted: no store, no accounts, no tracking."
        />
        <Tabs tabs={TABS} value={tab} onChange={(t) => go(t)} label="Hub sections" idBase="hub" />
        <div role="tabpanel" id="hub-panel" aria-labelledby={`hub-tab-${tab}`}>
          {tab === "installed" ? <InstalledView ws={ws} onOpenImport={openImport} /> : null}
          {tab === "browse" ? <BrowseView ws={ws} onOpenImport={openImport} /> : null}
          {tab === "import" ? <ImportView ws={ws} importId={importId} onOpen={openImport} onClose={() => go("import")} onInstalled={() => go("installed")} /> : null}
          {tab === "export" ? <ExportView ws={ws} /> : null}
          {tab === "library" ? <LibraryView ws={ws} /> : null}
        </div>
      </div>
    </div>
  );
}

export function HubPage({ workspaceId }: { workspaceId: string }) {
  const ws = useRouteWorkspace(workspaceId);
  return (
    <>
      <TopBar title={ws ? `${ws.name} · Community Hub` : "Community Hub"} />
      {ws ? (
        <HubView key={ws.id} ws={ws} />
      ) : (
        <EmptyState
          className="flex-1"
          icon={<IconPackage size={22} />}
          title="Workspace not found"
          action={
            <Link href="/" className="btn btn-primary">
              Back to chat
            </Link>
          }
        >
          It may have been deleted, or you&apos;re no longer a member.
        </EmptyState>
      )}
    </>
  );
}
