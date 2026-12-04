// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, errorMessage } from "@/lib/api";
import { useRouteWorkspace } from "@/lib/app-context";
import { relativeTime } from "@/lib/format";
import { canWrite, type AssetKind, type Workspace } from "@/lib/types";
import { TopBar } from "../AppShell";
import { IconPlus, IconSettings, IconTrash, IconVideo } from "../icons";
import { Alert, ConfirmDialog, Dialog, EmptyState, ErrorState, Field, LoadingState, PageHeader } from "../ui";
import { AssetField } from "./common";
import type { PresetsInfo, VideoProject, VideoTemplate } from "./types";

function expectedKinds(what: string): AssetKind[] {
  if (what.startsWith("audio")) return ["audio", "video"];
  if (what.startsWith("subtitles")) return ["document", "file"];
  return ["video", "image"];
}

function NewProjectDialog({ ws, open, onClose, templates, presets, initialTemplate }: {
  ws: Workspace;
  open: boolean;
  onClose: () => void;
  templates: VideoTemplate[];
  presets: PresetsInfo | null;
  initialTemplate: string;
}) {
  const router = useRouter();
  const [name, setName] = useState("");
  const [templateId, setTemplateId] = useState("");
  const [preset, setPreset] = useState("");
  const [fills, setFills] = useState<Record<string, string>>({});
  const [texts, setTexts] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const tpl = templates.find((t) => t.id === templateId) ?? null;

  useEffect(() => {
    if (!open) return;
    setName("");
    setTemplateId(initialTemplate);
    setFills({});
    setTexts({});
    setError(null);
    setBusy(false);
  }, [open, initialTemplate]);

  useEffect(() => setPreset(tpl?.preset ?? ""), [tpl?.preset]);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const body: Record<string, unknown> = { name: name.trim() || tpl?.name || "Untitled video" };
      if (preset) body.preset = preset;
      if (tpl) {
        body.template_id = tpl.id;
        body.fills = Object.fromEntries(Object.entries(fills).filter(([, v]) => v));
        body.texts = Object.fromEntries(Object.entries(texts).filter(([, v]) => v.trim()));
      }
      const p = await api<VideoProject>(`/workspaces/${ws.id}/video-projects`, { body });
      router.push(`/w/${ws.id}/studio/video/${p.id}`);
    } catch (err) {
      setError(errorMessage(err));
      setBusy(false);
    }
  };

  return (
    <Dialog
      open={open}
      onClose={busy ? () => {} : onClose}
      title="New video project"
      description="Start from an empty timeline or a template. Everything can be changed in the editor."
      wide
      footer={
        <>
          <button type="button" className="btn btn-secondary" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <button type="submit" form="new-video-project" className="btn btn-primary" disabled={busy} aria-busy={busy}>
            {busy ? <span className="spinner" aria-hidden="true" /> : null}
            {busy ? "Creating…" : "Create"}
          </button>
        </>
      }
    >
      <form id="new-video-project" className="space-y-4" onSubmit={submit}>
        <Field label="Name" htmlFor="vp-name">
          <input id="vp-name" className="input" maxLength={200} value={name} placeholder={tpl?.name ?? "Untitled video"} onChange={(e) => setName(e.target.value)} autoFocus />
        </Field>
        <Field label="Start from" htmlFor="vp-template">
          <select id="vp-template" className="select" value={templateId} onChange={(e) => setTemplateId(e.target.value)}>
            <option value="">Empty timeline</option>
            {templates.map((t) => (
              <option key={t.id} value={t.id}>
                {t.name}
                {t.builtin ? "" : " (workspace template)"}
              </option>
            ))}
          </select>
        </Field>
        {tpl?.description ? <p className="text-sm text-muted">{tpl.description}</p> : null}
        <Field label="Format" htmlFor="vp-preset" hint="The platform preset sets the frame size and the longest allowed length.">
          <select id="vp-preset" className="select" value={preset} onChange={(e) => setPreset(e.target.value)}>
            {!tpl ? <option value="">Landscape 16:9 (1080p)</option> : null}
            {presets?.presets.map((p) => (
              <option key={p.key} value={p.key}>
                {p.label}
              </option>
            ))}
          </select>
        </Field>
        {tpl && Object.keys(tpl.placeholders).length > 0 ? (
          <fieldset className="space-y-3">
            <legend className="mb-1 text-sm font-semibold">Files for this template</legend>
            <p className="text-xs text-muted">Optional now: anything left empty can be filled in the editor.</p>
            {Object.entries(tpl.placeholders).map(([key, what]) => (
              <AssetField
                key={key}
                id={`vp-fill-${key}`}
                label={`${key.replace(/_/g, " ")} (${what})`}
                wsId={ws.id}
                kinds={expectedKinds(what)}
                value={fills[key] ?? null}
                writable
                onChange={(a) => setFills((f) => ({ ...f, [key]: a?.id ?? "" }))}
              />
            ))}
          </fieldset>
        ) : null}
        {tpl && tpl.variables.length > 0 ? (
          <fieldset className="space-y-3">
            <legend className="mb-1 text-sm font-semibold">Text</legend>
            {tpl.variables.map((v) => (
              <Field key={v} label={v.replace(/_/g, " ")} htmlFor={`vp-text-${v}`}>
                <input id={`vp-text-${v}`} className="input" maxLength={300} value={texts[v] ?? ""} onChange={(e) => setTexts((t) => ({ ...t, [v]: e.target.value }))} />
              </Field>
            ))}
          </fieldset>
        ) : null}
        {error ? <Alert kind="danger">{error}</Alert> : null}
      </form>
    </Dialog>
  );
}

function ProjectsView({ ws }: { ws: Workspace }) {
  const writable = canWrite(ws.role);
  const [projects, setProjects] = useState<VideoProject[] | null>(null);
  const [templates, setTemplates] = useState<VideoTemplate[]>([]);
  const [presets, setPresets] = useState<PresetsInfo | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [creating, setCreating] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<VideoProject | null>(null);
  const [deletingTpl, setDeletingTpl] = useState<VideoTemplate | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const [p, t, pr] = await Promise.all([
        api<VideoProject[]>(`/workspaces/${ws.id}/video-projects`),
        api<VideoTemplate[]>(`/workspaces/${ws.id}/video-templates`),
        api<PresetsInfo>("/creative/presets"),
      ]);
      setProjects(p);
      setTemplates(t);
      setPresets(pr);
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [ws.id]);

  useEffect(() => {
    load();
  }, [load]);

  const presetLabel = (key: string) => presets?.presets.find((p) => p.key === key)?.label ?? key;

  return (
    <div className="scroll-thin mx-auto w-full max-w-5xl flex-1 overflow-y-auto px-4 py-6 sm:px-6">
      <PageHeader
        title="Video editor"
        description="Cut clips, images, voice-overs, music and subtitles into finished videos for each platform, with your brand applied. Rendering runs on this server."
        actions={
          <>
            <Link href={`/w/${ws.id}/settings/brand`} className="btn btn-secondary">
              <IconSettings size={15} /> Brand kits
            </Link>
            {writable ? (
              <button type="button" className="btn btn-primary" onClick={() => setCreating("")}>
                <IconPlus size={15} /> New project
              </button>
            ) : null}
          </>
        }
      />
      {!writable ? (
        <Alert kind="info" className="mt-4">
          You are a viewer in this workspace: you can open projects and watch renders, but not change them.
        </Alert>
      ) : null}
      <div className="mt-6 space-y-8">
        {error ? <ErrorState message={error} onRetry={load} /> : null}
        {!error && projects === null ? <LoadingState /> : null}
        {projects && projects.length === 0 ? (
          <EmptyState
            icon={<IconVideo size={22} />}
            title="No video projects yet"
            action={
              writable ? (
                <button type="button" className="btn btn-primary" onClick={() => setCreating("")}>
                  <IconPlus size={15} /> New project
                </button>
              ) : undefined
            }
          >
            A project is a timeline of your files. Start empty or from one of the templates below.
          </EmptyState>
        ) : null}
        {projects && projects.length > 0 ? (
          <section aria-labelledby="vp-projects">
            <h2 id="vp-projects" className="mb-3 text-base font-semibold">
              Projects
            </h2>
            <ul className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
              {projects.map((p) => (
                <li key={p.id} className="card flex flex-col gap-2 p-4">
                  <Link href={`/w/${ws.id}/studio/video/${p.id}`} className="font-semibold">
                    {p.name}
                  </Link>
                  <p className="text-xs text-muted">
                    {presetLabel(p.preset)} · {p.timeline.clips.length} clip{p.timeline.clips.length === 1 ? "" : "s"} · edited {relativeTime(p.updated_at)}
                  </p>
                  {p.problems.length > 0 ? <span className="badge badge-warning self-start">Needs files</span> : null}
                  {writable ? (
                    <div className="mt-auto flex justify-end">
                      <button type="button" className="btn btn-ghost btn-sm" onClick={() => setDeleting(p)} aria-label={`Delete ${p.name}`}>
                        <IconTrash size={14} />
                      </button>
                    </div>
                  ) : null}
                </li>
              ))}
            </ul>
          </section>
        ) : null}
        {templates.length > 0 ? (
          <section aria-labelledby="vp-templates">
            <h2 id="vp-templates" className="mb-3 text-base font-semibold">
              Templates
            </h2>
            <ul className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
              {templates.map((t) => (
                <li key={t.id} className="card flex flex-col gap-2 p-4">
                  <div className="flex items-start justify-between gap-2">
                    <span className="font-semibold">{t.name}</span>
                    <span className="badge">{t.builtin ? "Built in" : "Workspace"}</span>
                  </div>
                  {t.description ? <p className="line-clamp-3 text-sm text-muted">{t.description}</p> : null}
                  <p className="text-xs text-muted">
                    {presetLabel(t.preset)}
                    {Object.keys(t.placeholders).length ? ` · needs ${Object.keys(t.placeholders).length} file(s)` : ""}
                  </p>
                  {writable ? (
                    <div className="mt-auto flex justify-end gap-1">
                      {!t.builtin ? (
                        <button type="button" className="btn btn-ghost btn-sm" onClick={() => setDeletingTpl(t)} aria-label={`Delete template ${t.name}`}>
                          <IconTrash size={14} />
                        </button>
                      ) : null}
                      <button type="button" className="btn btn-secondary btn-sm" onClick={() => setCreating(t.id)}>
                        Use template
                      </button>
                    </div>
                  ) : null}
                </li>
              ))}
            </ul>
          </section>
        ) : null}
      </div>
      <NewProjectDialog ws={ws} open={creating !== null} onClose={() => setCreating(null)} templates={templates} presets={presets} initialTemplate={creating ?? ""} />
      <ConfirmDialog
        open={deleting !== null}
        onClose={() => setDeleting(null)}
        title="Delete this project?"
        confirmLabel="Delete project"
        danger
        onConfirm={async () => {
          if (!deleting) return;
          await api(`/video-projects/${deleting.id}`, { method: "DELETE" });
          setProjects((l) => l?.filter((x) => x.id !== deleting.id) ?? null);
        }}
      >
        &ldquo;{deleting?.name}&rdquo; and its timeline will be deleted. Videos it already rendered stay in Files.
      </ConfirmDialog>
      <ConfirmDialog
        open={deletingTpl !== null}
        onClose={() => setDeletingTpl(null)}
        title="Delete this template?"
        confirmLabel="Delete template"
        danger
        onConfirm={async () => {
          if (!deletingTpl) return;
          await api(`/video-templates/${deletingTpl.id}`, { method: "DELETE" });
          setTemplates((l) => l.filter((x) => x.id !== deletingTpl.id));
        }}
      >
        Projects already made from &ldquo;{deletingTpl?.name}&rdquo; are not affected.
      </ConfirmDialog>
    </div>
  );
}

export function VideoProjectsPage({ workspaceId }: { workspaceId: string }) {
  const ws = useRouteWorkspace(workspaceId);
  return (
    <>
      <TopBar title={ws ? `${ws.name} · Video editor` : "Video editor"} />
      {ws ? (
        <ProjectsView key={ws.id} ws={ws} />
      ) : (
        <EmptyState
          className="flex-1"
          icon={<IconVideo size={22} />}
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
