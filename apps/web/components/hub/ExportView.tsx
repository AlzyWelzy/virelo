// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, errorMessage } from "@/lib/api";
import { formatBytes, relativeTime } from "@/lib/format";
import { shortFingerprint, type Exportable, type ExportOutput, type PackageFormat } from "@/lib/hub";
import { useJobStream } from "@/lib/jobs";
import { canWrite, type Job, type Workspace } from "@/lib/types";
import { IconDownload } from "../icons";
import { Alert, EmptyState, ErrorState, Field, ProgressBar, Section, SubmitButton } from "../ui";
import { IconPackage } from "./icons";

const GROUPS: { key: keyof Exportable; label: string; hint?: string }[] = [
  { key: "agents", label: "Agents", hint: "Instructions, tools and settings. Importers confirm high-risk tools themselves." },
  { key: "automations", label: "Automations", hint: "Secrets travel as names only; literal credentials and email addresses are removed." },
  { key: "library_items", label: "Studio templates and prompt libraries" },
  { key: "video_templates", label: "Video templates", hint: "Files in a template become placeholders." },
  { key: "brand_kits", label: "Brand kits", hint: "Includes fonts and logos (intro/outro up to 20 MB)." },
  { key: "knowledge", label: "Knowledge collections", hint: "Includes document files up to 20 MB each, and web page addresses." },
];

const SLUG = /^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$/;
const SEMVER = /^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$/;

type Recent = Job & { asset_exists?: boolean };

export function ExportView({ ws }: { ws: Workspace }) {
  const writable = canWrite(ws.role);
  const [items, setItems] = useState<Exportable | null>(null);
  const [format, setFormat] = useState<PackageFormat | null>(null);
  const [recent, setRecent] = useState<Recent[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [picked, setPicked] = useState<Record<string, Set<string>>>({});
  const [step, setStep] = useState<1 | 2>(1);
  const [name, setName] = useState("");
  const [version, setVersion] = useState("1.0.0");
  const [licence, setLicence] = useState("Apache-2.0");
  const [author, setAuthor] = useState("");
  const [description, setDescription] = useState("");
  const [homepage, setHomepage] = useState("");
  const [includeDocs, setIncludeDocs] = useState(true);
  const [sign, setSign] = useState(true);
  const [busy, setBusy] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [jobId, setJobId] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const [ex, fmt, rec] = await Promise.all([
        api<Exportable>(`/workspaces/${ws.id}/hub/exportable`),
        api<PackageFormat>(`/hub/format`),
        api<Recent[]>(`/workspaces/${ws.id}/hub/exports`),
      ]);
      setItems(ex);
      setFormat(fmt);
      setRecent(rec);
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [ws.id]);
  useEffect(() => {
    load();
  }, [load]);

  const job = useJobStream(jobId, () => {
    api<Recent[]>(`/workspaces/${ws.id}/hub/exports`).then(setRecent).catch(() => {});
  });

  const count = Object.values(picked).reduce((n, s) => n + s.size, 0);
  const toggle = (group: string, id: string) =>
    setPicked((p) => {
      const next = new Set(p[group] ?? []);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return { ...p, [group]: next };
    });

  const nameError = name && !SLUG.test(name) ? "Use lower-case letters, digits and '-' (for example support-pack)." : null;
  const versionError = version && !SEMVER.test(version) ? "Use a semantic version such as 1.0.0." : null;

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (nameError || versionError) return;
    setBusy(true);
    setFormError(null);
    try {
      const sel = Object.fromEntries(GROUPS.map((g) => [g.key, Array.from(picked[g.key] ?? [])]));
      const r = await api<{ job_id: string }>(`/workspaces/${ws.id}/hub/exports`, {
        body: {
          name,
          version,
          licence,
          author: author.trim(),
          description: description.trim(),
          homepage: homepage.trim(),
          sign,
          items: { ...sel, include_documents: includeDocs },
        },
      });
      setJobId(r.job_id);
    } catch (err) {
      setFormError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  if (!writable) return <Alert kind="info">You have read-only access: viewers can't export packages.</Alert>;
  if (error) return <ErrorState title="Couldn't load what can be exported" message={error} onRetry={load} className="card" />;
  if (!items || !format) return <div className="skeleton h-64" role="status" aria-label="Loading" />;

  const out = job?.status === "succeeded" ? (job.output as unknown as ExportOutput) : null;
  const total = GROUPS.reduce((n, g) => n + items[g.key].length, 0);

  return (
    <div className="flex flex-col gap-4">
      {jobId ? (
        <Section title={out ? "Package ready" : job?.status === "failed" ? "Export failed" : "Building the package…"}>
          {job?.status === "failed" ? (
            <Alert kind="danger">{job.error || "The export failed."}</Alert>
          ) : out ? (
            <div className="flex flex-col gap-3">
              <p className="text-sm">
                <span className="font-semibold">{out.name}</span> · {formatBytes(out.size)} · {out.items} item{out.items === 1 ? "" : "s"} · saved to Files
              </p>
              {out.signed ? (
                <p className="text-sm text-muted">
                  Signed by this installation, fingerprint <code className="kbd">{shortFingerprint(out.fingerprint)}</code>. Publish this fingerprint
                  where people get the package, so they can check it.
                </p>
              ) : (
                <Alert kind="warning">The package is not signed.</Alert>
              )}
              {out.warnings.length ? (
                <Alert kind="warning" title="Left out or changed">
                  <ul className="list-disc pl-4">
                    {out.warnings.map((w) => (
                      <li key={w}>{w}</li>
                    ))}
                  </ul>
                </Alert>
              ) : null}
              <div className="flex flex-wrap gap-2">
                <a className="btn btn-primary" href={out.url} download>
                  <IconDownload size={16} /> Download .vpkg
                </a>
                <button
                  type="button"
                  className="btn btn-secondary"
                  onClick={() => {
                    setJobId(null);
                    setStep(1);
                    setPicked({});
                  }}
                >
                  Export something else
                </button>
              </div>
            </div>
          ) : (
            <ProgressBar value={job?.progress ?? null} label="Export progress" />
          )}
        </Section>
      ) : total === 0 ? (
        <EmptyState className="card" icon={<IconPackage size={22} />} title="Nothing to export yet">
          Create agents, automations, templates, prompt libraries or knowledge collections first.
        </EmptyState>
      ) : step === 1 ? (
        <Section title="1. Choose items" description="Everything you pick goes into one package.">
          <div className="grid gap-5 md:grid-cols-2">
            {GROUPS.filter((g) => items[g.key].length).map((g) => (
              <fieldset key={g.key}>
                <legend className="text-sm font-semibold">{g.label}</legend>
                {g.hint ? <p className="hint mt-0">{g.hint}</p> : null}
                <ul className="mt-2 flex flex-col gap-1">
                  {items[g.key].map((it) => (
                    <li key={it.id}>
                      <label className="flex items-center gap-2 text-sm">
                        <input type="checkbox" className="h-4 w-4 accent-[var(--accent)]" checked={picked[g.key]?.has(it.id) ?? false} onChange={() => toggle(g.key, it.id)} />
                        <span className="min-w-0 truncate">{it.name}</span>
                        {it.detail ? <span className="text-xs text-subtle">{it.detail}</span> : null}
                      </label>
                    </li>
                  ))}
                </ul>
              </fieldset>
            ))}
          </div>
          <div className="mt-5 flex items-center justify-end gap-3">
            <span className="text-sm text-muted" aria-live="polite">
              {count} selected
            </span>
            <button type="button" className="btn btn-primary" disabled={count === 0} onClick={() => setStep(2)}>
              Next
            </button>
          </div>
        </Section>
      ) : (
        <Section title="2. Describe the package" description="Shown to people before they import it.">
          <form onSubmit={submit} className="grid gap-4 md:grid-cols-2">
            {formError ? <Alert kind="danger" className="md:col-span-2">{formError}</Alert> : null}
            <Field label="Package name" htmlFor="hub-name" error={nameError} hint="Lower-case, e.g. support-pack. Updates must keep the same name.">
              <input id="hub-name" className="input" value={name} onChange={(e) => setName(e.target.value.toLowerCase())} maxLength={64} required />
            </Field>
            <Field label="Version" htmlFor="hub-version" error={versionError} hint="Semantic version; raise it for every update.">
              <input id="hub-version" className="input" value={version} onChange={(e) => setVersion(e.target.value.trim())} maxLength={64} required />
            </Field>
            <Field label="Licence" htmlFor="hub-licence" hint="An OSI/FSF-approved or Creative Commons licence (SPDX identifier).">
              <input id="hub-licence" className="input" list="hub-licences" value={licence} onChange={(e) => setLicence(e.target.value)} maxLength={200} required />
              <datalist id="hub-licences">
                {format.licences.map((l) => (
                  <option key={l} value={l} />
                ))}
              </datalist>
            </Field>
            <Field label="Author" htmlFor="hub-author">
              <input id="hub-author" className="input" value={author} onChange={(e) => setAuthor(e.target.value)} maxLength={200} required placeholder="Your name or organisation" />
            </Field>
            <Field label="Description" htmlFor="hub-desc" className="md:col-span-2">
              <textarea id="hub-desc" className="textarea min-h-20" value={description} onChange={(e) => setDescription(e.target.value)} maxLength={4000} />
            </Field>
            <Field label="Homepage (optional)" htmlFor="hub-home" hint="https:// only, for example the package's Git repository.">
              <input id="hub-home" className="input" type="url" value={homepage} onChange={(e) => setHomepage(e.target.value)} maxLength={500} placeholder="https://" />
            </Field>
            <div className="flex flex-col gap-2 self-center">
              <label className="flex items-center gap-2 text-sm">
                <input type="checkbox" className="h-4 w-4 accent-[var(--accent)]" checked={sign} onChange={(e) => setSign(e.target.checked)} />
                Sign with this installation&apos;s publisher key
              </label>
              {picked.knowledge?.size ? (
                <label className="flex items-center gap-2 text-sm">
                  <input type="checkbox" className="h-4 w-4 accent-[var(--accent)]" checked={includeDocs} onChange={(e) => setIncludeDocs(e.target.checked)} />
                  Include document files
                </label>
              ) : null}
            </div>
            <div className="flex justify-between gap-2 md:col-span-2">
              <button type="button" className="btn btn-secondary" onClick={() => setStep(1)}>
                Back
              </button>
              <SubmitButton busy={busy} disabled={!name || !author.trim() || Boolean(nameError || versionError)}>
                Build package
              </SubmitButton>
            </div>
          </form>
        </Section>
      )}

      <Section title="Recent exports">
        {recent === null ? null : recent.length === 0 ? (
          <p className="text-sm text-muted">No exports yet.</p>
        ) : (
          <ul className="divide-y divide-border">
            {recent.map((j) => {
              const o = j.output as unknown as Partial<ExportOutput> | null;
              const req = (j.input as { request?: { name?: string; version?: string } } | null)?.request;
              return (
                <li key={j.id} className="flex flex-wrap items-center justify-between gap-2 py-2.5 text-sm">
                  <span>
                    <span className="font-medium">
                      {req?.name} v{req?.version}
                    </span>{" "}
                    <span className={`badge ${j.status === "succeeded" ? "badge-success" : j.status === "failed" ? "badge-danger" : ""}`}>{j.status}</span>{" "}
                    <span className="text-subtle">{relativeTime(j.created_at)}</span>
                    {j.status === "failed" && j.error ? <span className="block text-xs text-danger">{j.error}</span> : null}
                  </span>
                  {j.status === "succeeded" && o?.url && j.asset_exists ? (
                    <a className="btn btn-ghost btn-sm" href={o.url} download>
                      <IconDownload size={14} /> Download
                    </a>
                  ) : null}
                </li>
              );
            })}
          </ul>
        )}
      </Section>
    </div>
  );
}
