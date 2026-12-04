// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

// Studio templates and prompt libraries: workspace content that packages can carry.

import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, errorMessage } from "@/lib/api";
import { relativeTime } from "@/lib/format";
import { KIND_LABELS, type LibraryItem, type Prompt } from "@/lib/hub";
import { canWrite, type Workspace } from "@/lib/types";
import { Alert, ConfirmDialog, Dialog, EmptyState, ErrorState, Field, SubmitButton } from "../ui";
import { IconPackage } from "./icons";

type Kind = LibraryItem["kind"];
type Media = "image" | "video" | "speech";

/** "key = value" lines to typed params; numbers and true/false keep their type. */
function parseParams(text: string): { params: Record<string, string | number | boolean>; error: string | null } {
  const params: Record<string, string | number | boolean> = {};
  for (const [i, raw] of text.split("\n").entries()) {
    const line = raw.trim();
    if (!line) continue;
    const eq = line.indexOf("=");
    if (eq < 1) return { params, error: `Line ${i + 1}: use "name = value".` };
    const key = line.slice(0, eq).trim();
    const value = line.slice(eq + 1).trim();
    if (!/^[a-z][a-z0-9_]{0,39}$/.test(key)) return { params, error: `Line ${i + 1}: names use lower-case letters, digits and '_'.` };
    params[key] = value === "true" ? true : value === "false" ? false : value !== "" && !Number.isNaN(Number(value)) ? Number(value) : value;
  }
  return { params, error: null };
}

const formatParams = (p: Record<string, string | number | boolean> | undefined) =>
  Object.entries(p ?? {})
    .map(([k, v]) => `${k} = ${v}`)
    .join("\n");

type Draft = { id: string | null; kind: Kind; name: string; description: string; media: Media; params: string; prompts: Prompt[] };

const blank = (kind: Kind): Draft => ({
  id: null,
  kind,
  name: "",
  description: "",
  media: "image",
  params: "prompt = ",
  prompts: [{ title: "", text: "", tags: [] }],
});

function Editor({ ws, draft, onClose, onSaved }: { ws: Workspace; draft: Draft; onClose: () => void; onSaved: () => void }) {
  const [d, setD] = useState(draft);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const parsed = d.kind === "studio_template" ? parseParams(d.params) : null;

  const setPrompt = (i: number, patch: Partial<Prompt>) => setD((x) => ({ ...x, prompts: x.prompts.map((p, j) => (j === i ? { ...p, ...patch } : p)) }));

  const save = async (e: FormEvent) => {
    e.preventDefault();
    if (parsed?.error) return;
    setBusy(true);
    setError(null);
    const data =
      d.kind === "studio_template"
        ? { media: d.media, params: parsed?.params ?? {} }
        : { prompts: d.prompts.filter((p) => p.title.trim() || p.text.trim()).map((p) => ({ ...p, title: p.title.trim(), tags: p.tags.filter(Boolean) })) };
    try {
      if (d.id) await api(`/hub/library/${d.id}`, { method: "PATCH", body: { name: d.name, description: d.description, data } });
      else await api(`/workspaces/${ws.id}/hub/library`, { body: { kind: d.kind, name: d.name, description: d.description, data } });
      onSaved();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog open onClose={onClose} wide title={`${d.id ? "Edit" : "New"} ${KIND_LABELS[d.kind].toLowerCase()}`}>
      <form onSubmit={save} className="flex flex-col gap-4">
        {error ? <Alert kind="danger">{error}</Alert> : null}
        <Field label="Name" htmlFor="lib-name">
          <input id="lib-name" className="input" value={d.name} onChange={(e) => setD({ ...d, name: e.target.value })} maxLength={200} required />
        </Field>
        <Field label="Description" htmlFor="lib-desc">
          <textarea id="lib-desc" className="textarea min-h-16" value={d.description} onChange={(e) => setD({ ...d, description: e.target.value })} maxLength={2000} />
        </Field>
        {d.kind === "studio_template" ? (
          <>
            <Field label="Generator" htmlFor="lib-media">
              <select id="lib-media" className="input" value={d.media} onChange={(e) => setD({ ...d, media: e.target.value as Media })}>
                <option value="image">Image</option>
                <option value="video">Video</option>
                <option value="speech">Speech</option>
              </select>
            </Field>
            <Field
              label="Settings"
              htmlFor="lib-params"
              error={parsed?.error}
              hint={'One "name = value" per line, for example prompt = a watercolour fox, width = 1024. Up to 30.'}
            >
              <textarea id="lib-params" className="textarea min-h-32 font-mono text-xs" value={d.params} onChange={(e) => setD({ ...d, params: e.target.value })} spellCheck={false} />
            </Field>
          </>
        ) : (
          <fieldset className="flex flex-col gap-3">
            <legend className="text-sm font-semibold">Prompts</legend>
            {d.prompts.map((p, i) => (
              <div key={i} className="rounded-md border border-border p-3">
                <div className="flex gap-2">
                  <input className="input" aria-label={`Prompt ${i + 1} title`} placeholder="Title" value={p.title} onChange={(e) => setPrompt(i, { title: e.target.value })} maxLength={200} />
                  <input
                    className="input max-w-48"
                    aria-label={`Prompt ${i + 1} tags`}
                    placeholder="tags, comma separated"
                    value={p.tags.join(", ")}
                    onChange={(e) => setPrompt(i, { tags: e.target.value.split(",").map((t) => t.trim()).slice(0, 10) })}
                  />
                  <button
                    type="button"
                    className="btn btn-ghost btn-sm"
                    aria-label={`Remove prompt ${i + 1}`}
                    disabled={d.prompts.length === 1}
                    onClick={() => setD((x) => ({ ...x, prompts: x.prompts.filter((_, j) => j !== i) }))}
                  >
                    Remove
                  </button>
                </div>
                <textarea
                  className="textarea mt-2 min-h-20"
                  aria-label={`Prompt ${i + 1} text`}
                  placeholder="Prompt text"
                  value={p.text}
                  onChange={(e) => setPrompt(i, { text: e.target.value })}
                  maxLength={20000}
                />
              </div>
            ))}
            <div>
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                disabled={d.prompts.length >= 500}
                onClick={() => setD((x) => ({ ...x, prompts: [...x.prompts, { title: "", text: "", tags: [] }] }))}
              >
                Add prompt
              </button>
            </div>
          </fieldset>
        )}
        <div className="flex justify-end gap-2">
          <button type="button" className="btn btn-secondary" onClick={onClose}>
            Cancel
          </button>
          <SubmitButton busy={busy} disabled={!d.name.trim() || Boolean(parsed?.error)}>
            Save
          </SubmitButton>
        </div>
      </form>
    </Dialog>
  );
}

export function LibraryView({ ws }: { ws: Workspace }) {
  const writable = canWrite(ws.role);
  const [items, setItems] = useState<LibraryItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [editing, setEditing] = useState<Draft | null>(null);
  const [deleting, setDeleting] = useState<LibraryItem | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      setItems(await api<LibraryItem[]>(`/workspaces/${ws.id}/hub/library`));
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [ws.id]);
  useEffect(() => {
    load();
  }, [load]);

  const edit = (li: LibraryItem) =>
    setEditing({
      id: li.id,
      kind: li.kind,
      name: li.name,
      description: li.description,
      media: li.data.media ?? "image",
      params: formatParams(li.data.params),
      prompts: li.data.prompts?.length ? li.data.prompts : [{ title: "", text: "", tags: [] }],
    });

  if (error) return <ErrorState title="Couldn't load the library" message={error} onRetry={load} className="card" />;
  if (!items) return <div className="skeleton h-40" role="status" aria-label="Loading" />;

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm text-muted">Reusable Studio settings and prompt collections. Add them to a package from the Export tab.</p>
        {writable ? (
          <div className="flex gap-2">
            <button type="button" className="btn btn-secondary btn-sm" onClick={() => setEditing(blank("studio_template"))}>
              New Studio template
            </button>
            <button type="button" className="btn btn-primary btn-sm" onClick={() => setEditing(blank("prompt_library"))}>
              New prompt library
            </button>
          </div>
        ) : null}
      </div>
      {!writable ? <Alert kind="info">You have read-only access to this workspace.</Alert> : null}
      {items.length === 0 ? (
        <EmptyState className="card" icon={<IconPackage size={22} />} title="The library is empty">
          Create a Studio template or prompt library, or import one from a package.
        </EmptyState>
      ) : (
        <ul className="card divide-y divide-border p-0">
          {items.map((li) => (
            <li key={li.id} className="flex flex-wrap items-start justify-between gap-3 p-4">
              <div className="min-w-0">
                <p className="font-medium">
                  {li.name} <span className="badge">{KIND_LABELS[li.kind]}</span>
                  {li.kind === "studio_template" && li.data.media ? <span className="badge ml-1">{li.data.media}</span> : null}
                </p>
                {li.description ? <p className="mt-0.5 text-sm text-muted">{li.description}</p> : null}
                <p className="mt-1 text-xs text-subtle">
                  {li.kind === "prompt_library" ? `${li.data.prompts?.length ?? 0} prompts` : `${Object.keys(li.data.params ?? {}).length} settings`}
                  {li.package_name ? ` · from package ${li.package_name}` : ""} · updated {relativeTime(li.updated_at ?? li.created_at)}
                </p>
              </div>
              {writable ? (
                <div className="flex gap-1">
                  <button type="button" className="btn btn-ghost btn-sm" onClick={() => edit(li)}>
                    Edit
                  </button>
                  <button type="button" className="btn btn-ghost btn-sm text-danger" onClick={() => setDeleting(li)}>
                    Delete
                  </button>
                </div>
              ) : null}
            </li>
          ))}
        </ul>
      )}
      {editing ? (
        <Editor
          ws={ws}
          draft={editing}
          onClose={() => setEditing(null)}
          onSaved={() => {
            setEditing(null);
            load();
          }}
        />
      ) : null}
      <ConfirmDialog
        open={deleting !== null}
        onClose={() => setDeleting(null)}
        danger
        confirmLabel="Delete"
        title={`Delete ${deleting?.name ?? ""}?`}
        onConfirm={async () => {
          if (!deleting) return;
          await api(`/hub/library/${deleting.id}`, { method: "DELETE" });
          setDeleting(null);
          load();
        }}
      >
        This removes it from the workspace. Packages you already exported keep their copy.
      </ConfirmDialog>
    </div>
  );
}
