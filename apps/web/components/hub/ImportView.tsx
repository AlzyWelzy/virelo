// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useCallback, useEffect, useRef, useState, type ChangeEvent } from "react";
import { api, errorMessage } from "@/lib/api";
import { formatBytes, formatDateTime, relativeTime } from "@/lib/format";
import { hasAnalysis, hasResult, uploadPackage, type Analysis, type AnalysisItem, type HubImport, type ItemAction } from "@/lib/hub";
import { canWrite, type Workspace } from "@/lib/types";
import { IconAlert, IconArrowLeft, IconUpload } from "../icons";
import { Alert, ConfirmDialog, EmptyState, ErrorState, ProgressBar, Section } from "../ui";
import { KindBadges, SignatureBadge } from "./HubPage";
import { IconPackage, IconSignature } from "./icons";

const ACTION_LABELS: Record<ItemAction, string> = {
  create: "Add",
  rename: "Add as a copy",
  replace: "Replace existing",
  skip: "Skip",
};

const STATUS_BADGE: Record<AnalysisItem["status"], string> = {
  new: "badge-success",
  conflict: "badge-warning",
  unchanged: "",
  invalid: "badge-danger",
};

function show(v: unknown): string {
  if (v === null || v === undefined || v === "") return "—";
  return typeof v === "string" ? v : JSON.stringify(v);
}

type Decision = { action: ItemAction; confirm_tools: string[] };

/* ------------------------------------------------------------------ preview */

function SignaturePanel({ a }: { a: Analysis }) {
  const sig = a.signature;
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2">
        <IconSignature size={16} />
        <SignatureBadge status={sig.status} trust={sig.trust} />
        {sig.publisher_name ? <span className="text-sm">{sig.publisher_name}</span> : null}
      </div>
      {sig.status === "valid" ? (
        <p className="text-sm text-muted">
          Signer fingerprint{" "}
          <code className="kbd break-all" title={sig.fingerprint}>
            {sig.short_fingerprint}
          </code>
          . Compare it with the one the publisher shows on their site.
        </p>
      ) : sig.status === "invalid" ? (
        <p className="text-sm text-danger">{sig.problem || "The signature does not match the package."}</p>
      ) : (
        <p className="text-sm text-muted">Nobody vouches for this package. Review every item before importing it.</p>
      )}
      {sig.signer_changed ? (
        <Alert kind="warning" title="The signer changed">
          The installed version was signed by <code className="kbd">{sig.previous_fingerprint.slice(0, 16) || "nobody"}</code>. Only continue if
          you know why the publisher changed their key.
        </Alert>
      ) : null}
    </div>
  );
}

function ItemRow({
  item,
  decision,
  writable,
  allowSensitive,
  onChange,
}: {
  item: AnalysisItem;
  decision: Decision;
  writable: boolean;
  allowSensitive: boolean;
  onChange: (d: Decision) => void;
}) {
  const r = item.review;
  const sensitive = r.sensitive_tools ?? [];
  const selectId = `hub-action-${item.ref}`;
  return (
    <li className="rounded-xl border border-border p-4">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <span className="badge">{item.kind_label}</span>
            <span className="font-semibold">{item.name}</span>
            <span className={`badge ${STATUS_BADGE[item.status]}`}>
              {item.status === "new" ? "New" : item.status === "conflict" ? "Differs from existing" : item.status === "unchanged" ? "Already here, unchanged" : "Can't be imported"}
            </span>
          </div>
          {item.conflict ? (
            <p className="mt-1 text-sm text-muted">
              This workspace already has “{item.conflict.name}”{item.conflict.installed_by_this_package ? ", installed from an earlier version of this package" : ""}.
            </p>
          ) : null}
        </div>
        {writable ? (
          <div className="shrink-0">
            <label className="sr-only" htmlFor={selectId}>
              What to do with {item.name}
            </label>
            <select
              id={selectId}
              className="input select-sm w-auto"
              value={decision.action}
              disabled={item.actions.length === 1}
              onChange={(e) => onChange({ ...decision, action: e.target.value as ItemAction })}
            >
              {item.actions.map((a) => (
                <option key={a} value={a}>
                  {item.kind === "knowledge" && a === "replace" ? "Add documents to existing" : ACTION_LABELS[a]}
                </option>
              ))}
            </select>
          </div>
        ) : null}
      </div>

      {item.errors.length ? (
        <Alert kind="danger" className="mt-3">
          <ul className="list-disc pl-4">
            {item.errors.map((e) => (
              <li key={e}>{e}</li>
            ))}
          </ul>
        </Alert>
      ) : null}
      {item.warnings.length ? (
        <ul className="mt-2 list-disc pl-5 text-sm text-warning">
          {item.warnings.map((w) => (
            <li key={w}>{w}</li>
          ))}
        </ul>
      ) : null}

      <div className="mt-2 flex flex-col gap-1 text-sm text-muted">
        {r.tools?.length ? (
          <p>
            Tools:{" "}
            {r.tools.map((t) => (
              <span key={t.name} className={`badge mr-1 ${sensitive.includes(t.name) ? "badge-warning" : ""}`}>
                {t.title ?? t.name}
              </span>
            ))}
          </p>
        ) : null}
        {item.kind === "agent" ? <p>Imported agents are not offered to the assistant for delegation until you turn that on.</p> : null}
        {r.network_hosts?.length ? <p>Calls: {r.network_hosts.join(", ")}</p> : null}
        {r.secrets?.length ? (
          <p>
            Secrets it uses: {r.secrets.join(", ")}
            {r.secrets_missing?.length ? <span className="text-warning"> (to create here: {r.secrets_missing.join(", ")})</span> : null}
          </p>
        ) : null}
        {r.job_kinds?.length ? <p>Starts jobs: {r.job_kinds.join(", ")}</p> : null}
        {item.kind === "automation" ? <p>Automations always arrive disabled; enable them after review.</p> : null}
        {r.placeholders && Object.keys(r.placeholders).length ? <p>Placeholders: {Object.keys(r.placeholders).join(", ")}</p> : null}
        {r.documents !== undefined ? <p>{r.documents} document{r.documents === 1 ? "" : "s"}{r.web_pages?.length ? `, including web pages from ${r.web_pages.length} address${r.web_pages.length === 1 ? "" : "es"}` : ""}</p> : null}
        {r.prompts !== undefined ? <p>{r.prompts} prompt{r.prompts === 1 ? "" : "s"}</p> : null}
        {r.fonts !== undefined ? <p>{r.fonts} font{r.fonts === 1 ? "" : "s"}</p> : null}
      </div>

      {writable && sensitive.length && decision.action !== "skip" ? (
        <fieldset className="mt-3 rounded-lg border border-border bg-surface-2 p-3">
          <legend className="px-1 text-sm font-semibold">High-risk tools</legend>
          {allowSensitive ? (
            <>
              <p className="mb-2 text-sm text-muted">Left unticked, these tools are not given to the agent. Ticked tools still ask for approval in the chat.</p>
              {sensitive.map((t) => (
                <label key={t} className="flex items-center gap-2 text-sm">
                  <input
                    type="checkbox"
                    className="h-4 w-4 accent-[var(--accent)]"
                    checked={decision.confirm_tools.includes(t)}
                    onChange={(e) =>
                      onChange({
                        ...decision,
                        confirm_tools: e.target.checked ? [...decision.confirm_tools, t] : decision.confirm_tools.filter((x) => x !== t),
                      })
                    }
                  />
                  Allow <code className="kbd">{t}</code>
                </label>
              ))}
            </>
          ) : (
            <p className="text-sm text-muted">An administrator has disabled high-risk tools for imported agents: {sensitive.join(", ")} will be removed.</p>
          )}
        </fieldset>
      ) : null}

      {item.diff.length ? (
        <details className="mt-3">
          <summary className="cursor-pointer text-sm font-medium">What changes ({item.diff.length})</summary>
          <div className="mt-2 overflow-x-auto">
            <table className="table text-sm">
              <thead>
                <tr>
                  <th scope="col">Field</th>
                  <th scope="col">In this workspace</th>
                  <th scope="col">In the package</th>
                </tr>
              </thead>
              <tbody>
                {item.diff.map((d) => (
                  <tr key={d.field}>
                    <td className="font-medium">{d.field}</td>
                    <td className="max-w-xs break-words text-muted">{show(d.before)}</td>
                    <td className="max-w-xs break-words">{show(d.after)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      ) : null}
    </li>
  );
}

function ImportDetail({ ws, importId, onClose, onInstalled }: { ws: Workspace; importId: string; onClose: () => void; onInstalled: () => void }) {
  const writable = canWrite(ws.role);
  const [imp, setImp] = useState<HubImport | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [decisions, setDecisions] = useState<Record<string, Decision>>({});
  const [ackUnverified, setAckUnverified] = useState(false);
  const [ackSigner, setAckSigner] = useState(false);
  const [busy, setBusy] = useState(false);
  const [applyError, setApplyError] = useState<string | null>(null);
  const [discarding, setDiscarding] = useState(false);
  const seeded = useRef<string | null>(null);

  const load = useCallback(async () => {
    try {
      const r = await api<HubImport>(`/hub/imports/${importId}`);
      setImp(r);
      setError(null);
      return r;
    } catch (e) {
      setError(errorMessage(e));
      return null;
    }
  }, [importId]);

  useEffect(() => {
    let stop = false;
    let timer: ReturnType<typeof setTimeout> | null = null;
    const tick = async () => {
      const r = await load();
      if (!stop && r && (r.status === "fetching" || r.status === "applying")) timer = setTimeout(tick, 1500);
    };
    tick();
    return () => {
      stop = true;
      if (timer) clearTimeout(timer);
    };
  }, [load]);

  const analysis = imp && hasAnalysis(imp.analysis) ? imp.analysis : null;
  useEffect(() => {
    if (!imp || !analysis || seeded.current === imp.id) return;
    seeded.current = imp.id;
    setDecisions(Object.fromEntries(analysis.items.map((i) => [i.ref, { action: i.default_action, confirm_tools: [] }])));
  }, [imp, analysis]);

  const apply = async () => {
    if (!imp || !analysis) return;
    setBusy(true);
    setApplyError(null);
    try {
      const items = Object.fromEntries(Object.entries(decisions).map(([k, d]) => [k, { action: d.action, confirm_tools: d.confirm_tools }]));
      const r = await api<HubImport>(`/hub/imports/${imp.id}/apply`, {
        body: { items, acknowledge_unverified: ackUnverified, accept_signer_change: ackSigner },
      });
      setImp(r);
      // keep polling until the job finishes
      const poll = async () => {
        const n = await load();
        if (n && n.status === "applying") setTimeout(poll, 1500);
      };
      setTimeout(poll, 1200);
    } catch (e) {
      setApplyError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  if (error && !imp) return <ErrorState title="Couldn't load this import" message={error} onRetry={load} className="card" />;
  if (!imp) return <div className="skeleton h-64" role="status" aria-label="Loading the import" />;

  const back = (
    <button type="button" className="btn btn-ghost btn-sm self-start" onClick={onClose}>
      <IconArrowLeft size={14} /> All imports
    </button>
  );

  if (imp.status === "fetching")
    return (
      <div className="flex flex-col gap-3">
        {back}
        <Section title={`Downloading ${imp.package_name} v${imp.package_version}`} description={imp.source_url}>
          <ProgressBar value={imp.job?.progress ?? null} label="Download progress" />
          <p className="mt-2 text-sm text-muted">The package is downloaded and checked (sha256, structure, signature) before you see what it contains.</p>
        </Section>
      </div>
    );
  if (imp.status === "failed" || imp.status === "discarded")
    return (
      <div className="flex flex-col gap-3">
        {back}
        <Alert kind="danger" title={imp.status === "failed" ? "The package could not be prepared" : "This import was discarded"}>
          {imp.error || "Nothing was imported."}
        </Alert>
      </div>
    );
  if (!analysis) return <ErrorState title="No preview" message="This import has no preview." className="card" />;

  if (imp.status === "applied" && hasResult(imp.result)) {
    const res = imp.result;
    return (
      <div className="flex flex-col gap-4">
        {back}
        <Alert kind="success" title={`${analysis.package.name} v${analysis.package.version} is installed`}>
          {res.items.filter((i) => i.action !== "skip").length} item(s) imported
          {res.documents_indexing ? `, ${res.documents_indexing} document(s) are being indexed` : ""}.
        </Alert>
        <Section title="What happened">
          <ul className="flex flex-col gap-1 text-sm">
            {res.items.map((i) => (
              <li key={i.ref}>
                <span className="badge mr-2">{i.action === "skip" ? "Skipped" : i.action === "replace" ? "Replaced" : "Added"}</span>
                {i.name}
              </li>
            ))}
          </ul>
          {res.warnings.length ? (
            <Alert kind="warning" className="mt-4" title="Review">
              <ul className="list-disc pl-4">
                {res.warnings.map((w) => (
                  <li key={w}>{w}</li>
                ))}
              </ul>
            </Alert>
          ) : null}
          {res.secrets_to_fill.length ? (
            <Alert kind="info" className="mt-4" title="Secrets to create (Automations → Secrets)">
              <ul className="list-disc pl-4">
                {res.secrets_to_fill.map((s) => (
                  <li key={`${s.automation}:${s.name}`}>
                    <code className="kbd">{s.name}</code> for “{s.automation}”{s.allowed_hosts.length ? `, allowed hosts: ${s.allowed_hosts.join(", ")}` : ""}
                  </li>
                ))}
              </ul>
            </Alert>
          ) : null}
          <div className="mt-4 flex gap-2">
            <button type="button" className="btn btn-primary" onClick={onInstalled}>
              See installed packages
            </button>
          </div>
        </Section>
      </div>
    );
  }

  const p = analysis.package;
  const blocked = !analysis.policy.allowed;
  const canApply =
    writable &&
    !blocked &&
    imp.status === "ready" &&
    (!analysis.requires.acknowledge_unverified || ackUnverified) &&
    (!analysis.requires.accept_signer_change || ackSigner);
  const allowSensitive = !analysis.permissions.note;

  return (
    <div className="flex flex-col gap-4">
      {back}
      <Section
        title={
          <span className="flex flex-wrap items-center gap-2">
            {p.name} <span className="badge">v{p.version}</span>
            {analysis.installed ? (
              <span className="badge badge-accent">
                {analysis.version_change === 0 ? "Same version installed" : analysis.version_change && analysis.version_change > 0 ? `Update from v${analysis.installed.version}` : `Older than installed v${analysis.installed.version}`}
              </span>
            ) : null}
          </span>
        }
        description={p.description || undefined}
      >
        <div className="grid gap-4 md:grid-cols-2">
          <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
            <dt className="text-muted">Author</dt>
            <dd>{p.author}</dd>
            <dt className="text-muted">Licence</dt>
            <dd>{p.licence}</dd>
            <dt className="text-muted">Needs Virelo</dt>
            <dd>{p.min_virelo_version} or newer</dd>
            <dt className="text-muted">Size</dt>
            <dd>{formatBytes(p.size)}</dd>
            {p.homepage ? (
              <>
                <dt className="text-muted">Homepage</dt>
                <dd>
                  <a href={p.homepage} target="_blank" rel="noopener noreferrer" className="break-all">
                    {p.homepage}
                  </a>
                </dd>
              </>
            ) : null}
            <dt className="text-muted">Contains</dt>
            <dd>
              <KindBadges kinds={p.kinds} />
            </dd>
          </dl>
          <SignaturePanel a={analysis} />
        </div>
        {analysis.licence_warnings.map((w) => (
          <Alert key={w} kind="warning" className="mt-4">
            {w}
          </Alert>
        ))}
        {blocked ? (
          <Alert kind="danger" className="mt-4" title="This package can't be imported">
            <ul className="list-disc pl-4">
              {analysis.policy.problems.map((x) => (
                <li key={x}>{x}</li>
              ))}
            </ul>
          </Alert>
        ) : null}
      </Section>

      {analysis.permissions.sensitive_tools.length || analysis.permissions.network_hosts.length || analysis.permissions.secrets.length ? (
        <Section title="Security review" description="What the items in this package would be able to do. Nothing is granted silently.">
          <ul className="flex flex-col gap-1 text-sm">
            {analysis.permissions.sensitive_tools.length ? (
              <li className="flex items-start gap-2">
                <IconAlert size={15} className="mt-0.5 shrink-0 text-warning" />
                <span>High-risk agent tools: {analysis.permissions.sensitive_tools.join(", ")}. They are off unless you tick them below.</span>
              </li>
            ) : null}
            {analysis.permissions.network_hosts.length ? <li>Automations call: {analysis.permissions.network_hosts.join(", ")}</li> : null}
            {analysis.permissions.secrets.length ? <li>Secrets referenced by name (values are never in packages): {analysis.permissions.secrets.join(", ")}</li> : null}
            {analysis.permissions.note ? <li>{analysis.permissions.note}</li> : null}
          </ul>
        </Section>
      ) : null}

      <Section title="Items" description={writable ? "Choose what to do with each item. Existing items are only replaced if you say so." : "You have read-only access to this workspace."}>
        <ul className="flex flex-col gap-3">
          {analysis.items.map((i) => (
            <ItemRow
              key={i.ref}
              item={i}
              writable={writable && !blocked}
              allowSensitive={allowSensitive}
              decision={decisions[i.ref] ?? { action: i.default_action, confirm_tools: [] }}
              onChange={(d) => setDecisions((all) => ({ ...all, [i.ref]: d }))}
            />
          ))}
        </ul>
      </Section>

      {writable && blocked ? (
        <div className="card flex justify-end p-4">
          <button type="button" className="btn btn-secondary" onClick={() => setDiscarding(true)}>
            Discard
          </button>
        </div>
      ) : null}
      {writable && !blocked ? (
        <div className="card flex flex-col gap-3 p-4">
          {analysis.requires.acknowledge_unverified ? (
            <label className="flex items-start gap-2 text-sm">
              <input type="checkbox" className="mt-0.5 h-4 w-4 accent-[var(--accent)]" checked={ackUnverified} onChange={(e) => setAckUnverified(e.target.checked)} />
              <span>I reviewed the items. This package is {analysis.signature.status === "valid" ? "signed by a publisher an administrator has not marked as trusted" : "not signed"}.</span>
            </label>
          ) : null}
          {analysis.requires.accept_signer_change ? (
            <label className="flex items-start gap-2 text-sm">
              <input type="checkbox" className="mt-0.5 h-4 w-4 accent-[var(--accent)]" checked={ackSigner} onChange={(e) => setAckSigner(e.target.checked)} />
              <span>I accept that this version is signed by a different key than the installed one.</span>
            </label>
          ) : null}
          {imp.error ? <Alert kind="danger">{imp.error}</Alert> : null}
          {applyError ? <Alert kind="danger">{applyError}</Alert> : null}
          {imp.status === "applying" ? <ProgressBar value={imp.job?.progress ?? null} label="Import progress" /> : null}
          <div className="flex flex-wrap justify-end gap-2">
            <button type="button" className="btn btn-secondary" onClick={() => setDiscarding(true)} disabled={busy || imp.status === "applying"}>
              Discard
            </button>
            <button type="button" className="btn btn-primary" onClick={apply} disabled={!canApply || busy}>
              {busy || imp.status === "applying" ? <span className="spinner" aria-hidden="true" /> : null}
              {imp.status === "applying" ? "Importing…" : analysis.is_update ? "Import update" : "Import"}
            </button>
          </div>
        </div>
      ) : null}
      <ConfirmDialog
        open={discarding}
        onClose={() => setDiscarding(false)}
        title="Discard this import?"
        confirmLabel="Discard"
        danger
        onConfirm={async () => {
          await api(`/hub/imports/${imp.id}`, { method: "DELETE" });
          onClose();
        }}
      >
        The uploaded package is deleted. Nothing was imported.
      </ConfirmDialog>
    </div>
  );
}

/* ------------------------------------------------------------------ list + upload */

export function ImportView({
  ws,
  importId,
  onOpen,
  onClose,
  onInstalled,
}: {
  ws: Workspace;
  importId: string | null;
  onOpen: (id: string) => void;
  onClose: () => void;
  onInstalled: () => void;
}) {
  const writable = canWrite(ws.role);
  const [rows, setRows] = useState<HubImport[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const input = useRef<HTMLInputElement>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      setRows(await api<HubImport[]>(`/workspaces/${ws.id}/hub/imports`));
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [ws.id]);
  useEffect(() => {
    if (!importId) load();
  }, [load, importId]);

  if (importId) return <ImportDetail ws={ws} importId={importId} onClose={onClose} onInstalled={onInstalled} />;

  const onFile = async (e: ChangeEvent<HTMLInputElement>) => {
    const f = e.target.files?.[0];
    e.target.value = "";
    if (!f) return;
    setUploading(true);
    setUploadError(null);
    try {
      const imp = await uploadPackage(ws.id, f);
      onOpen(imp.id);
    } catch (err) {
      setUploadError(errorMessage(err));
    } finally {
      setUploading(false);
    }
  };

  return (
    <div className="flex flex-col gap-4">
      {writable ? (
        <Section title="Import a package" description="Choose a .vpkg file. You see what it contains, who signed it and what it may do before anything is imported.">
          <input ref={input} type="file" accept=".vpkg,application/zip" className="sr-only" id="hub-upload" onChange={onFile} />
          <label htmlFor="hub-upload" className={`btn btn-primary ${uploading ? "pointer-events-none opacity-70" : ""}`} aria-disabled={uploading}>
            {uploading ? <span className="spinner" aria-hidden="true" /> : <IconUpload size={16} />}
            {uploading ? "Checking the package…" : "Choose a .vpkg file"}
          </label>
          {uploadError ? (
            <Alert kind="danger" className="mt-3" title="The package was refused">
              {uploadError}
            </Alert>
          ) : null}
        </Section>
      ) : (
        <Alert kind="info">You have read-only access: viewers can't import packages.</Alert>
      )}
      <Section title="Recent imports">
        {error ? (
          <ErrorState title="Couldn't load imports" message={error} onRetry={load} />
        ) : rows === null ? (
          <div className="skeleton h-24" role="status" aria-label="Loading imports" />
        ) : rows.length === 0 ? (
          <EmptyState icon={<IconPackage size={22} />} title="No imports yet" />
        ) : (
          <ul className="divide-y divide-border">
            {rows.map((r) => (
              <li key={r.id} className="flex flex-wrap items-center justify-between gap-2 py-2.5">
                <div className="min-w-0">
                  <span className="font-medium">{r.package_name || r.filename}</span> {r.package_version ? <span className="badge">v{r.package_version}</span> : null}{" "}
                  <span className={`badge ${r.status === "applied" ? "badge-success" : r.status === "failed" ? "badge-danger" : r.status === "ready" ? "badge-info" : ""}`}>
                    {r.status === "ready" ? "Waiting for review" : r.status}
                  </span>
                  <p className="text-xs text-subtle" title={formatDateTime(r.created_at)}>
                    {r.origin === "index" ? "From a Hub index" : r.filename} · {relativeTime(r.created_at)}
                  </p>
                </div>
                <button type="button" className="btn btn-secondary btn-sm" onClick={() => onOpen(r.id)}>
                  {r.status === "ready" ? "Review" : "Open"}
                </button>
              </li>
            ))}
          </ul>
        )}
      </Section>
    </div>
  );
}
