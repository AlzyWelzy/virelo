// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, errorMessage, toApiError } from "@/lib/api";
import { useRouteWorkspace } from "@/lib/app-context";
import { canWrite, type Workspace } from "@/lib/types";
import { TopBar } from "../AppShell";
import { IconArrowLeft, IconPlus, IconSparkle, IconTrash, IconUpload } from "../icons";
import { Alert, ConfirmDialog, Dialog, EmptyState, ErrorState, Field, LoadingState, PageHeader, Section } from "../ui";
import { AssetField, ColorInput, NumberInput, SelectInput, Toggle } from "./common";
import type { BrandKit, BrandStyle, FontRole, PaletteColor, PaletteRole } from "./types";

const PALETTE_ROLES: PaletteRole[] = ["primary", "secondary", "accent", "text", "background", "other"];
const FONT_ROLES: { value: FontRole; label: string }[] = [
  { value: "heading", label: "Headings" },
  { value: "body", label: "Body text" },
  { value: "caption", label: "Captions" },
];
const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1).replace(/[-_]/g, " ");

/** Upload a font file (multipart) to a kit; returns the updated kit. */
async function uploadFont(kitId: string, file: File, role: FontRole): Promise<BrandKit> {
  const form = new FormData();
  form.append("file", file, file.name);
  form.append("role", role);
  let res: Response;
  try {
    res = await fetch(`/api/brand-kits/${kitId}/fonts`, { method: "POST", body: form, credentials: "same-origin", headers: { Accept: "application/json" } });
  } catch {
    throw toApiError(0, null);
  }
  let data: unknown = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }
  if (!res.ok) throw toApiError(res.status, data);
  return (data as { kit: BrandKit }).kit;
}

function KitEditor({ ws, kit, writable, onSaved, onDelete }: {
  ws: Workspace;
  kit: BrandKit;
  writable: boolean;
  onSaved: (k: BrandKit) => void;
  onDelete: () => void;
}) {
  const [draft, setDraft] = useState<BrandKit>(kit);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [fontRole, setFontRole] = useState<FontRole>("heading");
  const [fontBusy, setFontBusy] = useState(false);
  const [fontError, setFontError] = useState<string | null>(null);

  useEffect(() => {
    setDraft(kit);
    setError(null);
  }, [kit]);

  const style = draft.style;
  const setStyle = (patch: Partial<BrandStyle>) => setDraft((d) => ({ ...d, style: { ...d.style, ...patch } }));
  const setPalette = (palette: PaletteColor[]) => setStyle({ palette });
  const dirty = JSON.stringify(draft) !== JSON.stringify(kit);
  const id = `kit-${kit.id}`;

  const save = async (e?: FormEvent) => {
    e?.preventDefault();
    setBusy(true);
    setError(null);
    setSaved(false);
    try {
      const k = await api<BrandKit>(`/brand-kits/${kit.id}`, {
        method: "PATCH",
        body: {
          name: draft.name.trim(),
          is_default: draft.is_default,
          style: draft.style,
          logo_light_asset_id: draft.logo_light_asset_id,
          logo_dark_asset_id: draft.logo_dark_asset_id,
          intro_asset_id: draft.intro_asset_id,
          outro_asset_id: draft.outro_asset_id,
        },
      });
      onSaved(k);
      setSaved(true);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const addFont = async (file: File | undefined) => {
    if (!file) return;
    setFontBusy(true);
    setFontError(null);
    try {
      const k = await uploadFont(kit.id, file, fontRole);
      onSaved(k);
    } catch (err) {
      setFontError(errorMessage(err));
    } finally {
      setFontBusy(false);
    }
  };

  const removeFont = async (assetId: string) => {
    setFontError(null);
    try {
      onSaved(await api<BrandKit>(`/brand-kits/${kit.id}/fonts/${assetId}`, { method: "DELETE" }));
    } catch (err) {
      setFontError(errorMessage(err));
    }
  };

  return (
    <form className="space-y-6" onSubmit={save}>
      <Section title="Basics">
        <div className="space-y-4">
          <Field label="Name" htmlFor={`${id}-name`}>
            <input id={`${id}-name`} className="input" required maxLength={120} value={draft.name} disabled={!writable} onChange={(e) => setDraft((d) => ({ ...d, name: e.target.value }))} />
          </Field>
          <Toggle
            checked={draft.is_default}
            disabled={!writable}
            onChange={(v) => setDraft((d) => ({ ...d, is_default: v }))}
            label="Default brand kit for this workspace"
            hint="New video projects and agents use the default kit unless told otherwise."
          />
        </div>
      </Section>

      <Section title="Logos" description="PNG with transparency works best. The dark logo goes on light backgrounds, the light logo on dark ones.">
        <div className="grid gap-4 sm:grid-cols-2">
          <AssetField id={`${id}-logo-dark`} label="Logo for light backgrounds (dark)" wsId={ws.id} kinds={["image"]} value={draft.logo_dark_asset_id} writable={writable} onChange={(a) => setDraft((d) => ({ ...d, logo_dark_asset_id: a?.id ?? null }))} />
          <AssetField id={`${id}-logo-light`} label="Logo for dark backgrounds (light)" wsId={ws.id} kinds={["image"]} value={draft.logo_light_asset_id} writable={writable} onChange={(a) => setDraft((d) => ({ ...d, logo_light_asset_id: a?.id ?? null }))} />
        </div>
      </Section>

      <Section title="Colours">
        <div className="space-y-3">
          {style.palette.length === 0 ? <p className="text-sm text-muted">No colours yet.</p> : null}
          {style.palette.map((c, i) => (
            <div key={i} className="grid items-end gap-2 sm:grid-cols-[1fr_1fr_10rem_auto]">
              <ColorInput id={`${id}-pal-${i}`} label={`Colour ${i + 1}`} value={c.hex} disabled={!writable} onChange={(v) => v && setPalette(style.palette.map((x, k) => (k === i ? { ...x, hex: v } : x)))} />
              <Field label="Name" htmlFor={`${id}-pal-${i}-name`}>
                <input id={`${id}-pal-${i}-name`} className="input" maxLength={60} value={c.name} disabled={!writable} onChange={(e) => setPalette(style.palette.map((x, k) => (k === i ? { ...x, name: e.target.value } : x)))} />
              </Field>
              <SelectInput
                id={`${id}-pal-${i}-role`}
                label="Used for"
                value={c.role}
                disabled={!writable}
                onChange={(v) => setPalette(style.palette.map((x, k) => (k === i ? { ...x, role: v } : x)))}
                options={PALETTE_ROLES.map((r) => ({ value: r, label: cap(r) }))}
              />
              {writable ? (
                <button type="button" className="btn btn-ghost" onClick={() => setPalette(style.palette.filter((_, k) => k !== i))} aria-label={`Remove colour ${i + 1}`}>
                  <IconTrash size={15} />
                </button>
              ) : null}
            </div>
          ))}
          {writable && style.palette.length < 16 ? (
            <button type="button" className="btn btn-secondary btn-sm" onClick={() => setPalette([...style.palette, { name: "", hex: "#4A5FD6", role: style.palette.length === 0 ? "primary" : "other" }])}>
              <IconPlus size={14} /> Add colour
            </button>
          ) : null}
        </div>
      </Section>

      <Section title="Fonts" description="TrueType, OpenType or WOFF2 files (up to 10 MB). WOFF2 is converted to TrueType. The file's licence must allow embedding in videos.">
        <div className="space-y-3">
          {draft.fonts.length === 0 ? <p className="text-sm text-muted">No fonts: videos use the built-in DejaVu Sans.</p> : null}
          <ul className="space-y-2">
            {draft.fonts.map((f) => (
              <li key={f.asset_id} className="flex items-center justify-between gap-2 rounded-lg border border-border px-3 py-2 text-sm">
                <span>
                  <span className="font-medium">{f.family}</span> <span className="text-muted">· {FONT_ROLES.find((r) => r.value === f.role)?.label} · {f.format.toUpperCase()}</span>
                </span>
                {writable ? (
                  <button type="button" className="btn btn-ghost btn-sm" onClick={() => removeFont(f.asset_id)} aria-label={`Remove font ${f.family}`}>
                    <IconTrash size={14} />
                  </button>
                ) : null}
              </li>
            ))}
          </ul>
          {writable ? (
            <div className="flex flex-wrap items-end gap-2">
              <div className="w-44">
                <SelectInput id={`${id}-font-role`} label="Use the next font for" value={fontRole} onChange={setFontRole} options={FONT_ROLES} />
              </div>
              <label className={`btn btn-secondary ${fontBusy ? "pointer-events-none opacity-60" : "cursor-pointer"}`}>
                {fontBusy ? <span className="spinner" aria-hidden="true" /> : <IconUpload size={15} />} Upload font
                <input
                  type="file"
                  className="sr-only"
                  accept=".ttf,.otf,.woff2,font/ttf,font/otf,font/woff2"
                  disabled={fontBusy}
                  onChange={(e) => {
                    addFont(e.target.files?.[0]);
                    e.target.value = "";
                  }}
                />
              </label>
            </div>
          ) : null}
          {fontError ? <Alert kind="danger">{fontError}</Alert> : null}
        </div>
      </Section>

      <Section title="Captions" description="How burned-in subtitles look in videos made with this kit.">
        <div className="grid gap-3 sm:grid-cols-2">
          <SelectInput id={`${id}-cap-font`} label="Font" value={style.caption_style.font} disabled={!writable} onChange={(v) => setStyle({ caption_style: { ...style.caption_style, font: v } })} options={FONT_ROLES} />
          <SelectInput
            id={`${id}-cap-size`}
            label="Size"
            value={style.caption_style.size}
            disabled={!writable}
            onChange={(v) => setStyle({ caption_style: { ...style.caption_style, size: v } })}
            options={[
              { value: "s", label: "Small" },
              { value: "m", label: "Medium" },
              { value: "l", label: "Large" },
            ]}
          />
          <ColorInput id={`${id}-cap-text`} label="Text colour" value={style.caption_style.text_color} disabled={!writable} onChange={(v) => v && setStyle({ caption_style: { ...style.caption_style, text_color: v } })} />
          <ColorInput id={`${id}-cap-outline`} label="Outline colour" value={style.caption_style.outline_color} disabled={!writable} onChange={(v) => v && setStyle({ caption_style: { ...style.caption_style, outline_color: v } })} />
          <SelectInput
            id={`${id}-cap-pos`}
            label="Position"
            value={style.caption_style.position}
            disabled={!writable}
            onChange={(v) => setStyle({ caption_style: { ...style.caption_style, position: v } })}
            options={[
              { value: "bottom", label: "Bottom" },
              { value: "top", label: "Top" },
            ]}
          />
          <div className="space-y-2 self-end">
            <Toggle checked={style.caption_style.background} disabled={!writable} onChange={(v) => setStyle({ caption_style: { ...style.caption_style, background: v } })} label="Box behind captions" />
          </div>
          {style.caption_style.background ? (
            <ColorInput id={`${id}-cap-bg`} label="Box colour" value={style.caption_style.background_color} disabled={!writable} onChange={(v) => v && setStyle({ caption_style: { ...style.caption_style, background_color: v } })} />
          ) : null}
        </div>
      </Section>

      <Section title="Watermark" description="The logo in a corner of every rendered video.">
        <div className="grid gap-3 sm:grid-cols-2">
          <div className="sm:col-span-2">
            <Toggle checked={style.watermark.enabled} disabled={!writable} onChange={(v) => setStyle({ watermark: { ...style.watermark, enabled: v } })} label="Add the logo as a watermark" />
          </div>
          <SelectInput
            id={`${id}-wm-pos`}
            label="Corner"
            value={style.watermark.position}
            disabled={!writable || !style.watermark.enabled}
            onChange={(v) => setStyle({ watermark: { ...style.watermark, position: v } })}
            options={(["top-left", "top-right", "bottom-left", "bottom-right"] as const).map((p) => ({ value: p, label: cap(p) }))}
          />
          <SelectInput
            id={`${id}-wm-variant`}
            label="Which logo"
            value={style.watermark.variant}
            disabled={!writable || !style.watermark.enabled}
            onChange={(v) => setStyle({ watermark: { ...style.watermark, variant: v } })}
            options={[
              { value: "auto", label: "Automatic (by brightness)" },
              { value: "dark", label: "Dark logo" },
              { value: "light", label: "Light logo" },
            ]}
          />
          <NumberInput id={`${id}-wm-scale`} label="Width" suffix="% of the frame" step={1} min={4} max={40} value={Math.round(style.watermark.scale * 100)} disabled={!writable || !style.watermark.enabled} onChange={(v) => v !== null && setStyle({ watermark: { ...style.watermark, scale: v / 100 } })} />
          <NumberInput id={`${id}-wm-opacity`} label="Opacity" suffix="%" step={5} min={10} max={100} value={Math.round(style.watermark.opacity * 100)} disabled={!writable || !style.watermark.enabled} onChange={(v) => v !== null && setStyle({ watermark: { ...style.watermark, opacity: v / 100 } })} />
        </div>
      </Section>

      <Section title="Intro and outro" description="Played before and after every video made with this kit (each can be switched off per project).">
        <div className="grid gap-4 sm:grid-cols-2">
          <AssetField id={`${id}-intro`} label="Intro" wsId={ws.id} kinds={["video", "image"]} value={draft.intro_asset_id} writable={writable} onChange={(a) => setDraft((d) => ({ ...d, intro_asset_id: a?.id ?? null }))} />
          <AssetField id={`${id}-outro`} label="Outro" wsId={ws.id} kinds={["video", "image"]} value={draft.outro_asset_id} writable={writable} onChange={(a) => setDraft((d) => ({ ...d, outro_asset_id: a?.id ?? null }))} />
        </div>
      </Section>

      <Section title="Voice and style" description="Given to image generation and to agents writing for this brand.">
        <div className="space-y-4">
          <Field label="Tone of voice" htmlFor={`${id}-tone`} hint="For example: warm, plain English, no jargon, short sentences.">
            <textarea id={`${id}-tone`} className="textarea" rows={3} maxLength={4000} value={style.tone_of_voice} disabled={!writable} onChange={(e) => setStyle({ tone_of_voice: e.target.value })} />
          </Field>
          <Field label="Visual style" htmlFor={`${id}-visual`} hint="Added to image prompts, for example: bright flat illustrations, lots of white space.">
            <textarea id={`${id}-visual`} className="textarea" rows={3} maxLength={2000} value={style.visual_style} disabled={!writable} onChange={(e) => setStyle({ visual_style: e.target.value })} />
          </Field>
          <Field label="Guidelines" htmlFor={`${id}-guide`} hint="Approved claims, things to avoid, audience.">
            <textarea id={`${id}-guide`} className="textarea" rows={4} maxLength={8000} value={style.guidelines} disabled={!writable} onChange={(e) => setStyle({ guidelines: e.target.value })} />
          </Field>
        </div>
      </Section>

      {error ? <Alert kind="danger">{error}</Alert> : null}
      {writable ? (
        <div className="sticky bottom-0 -mx-1 flex flex-wrap items-center justify-between gap-2 border-t border-border bg-surface px-1 py-3">
          <button type="button" className="btn btn-danger-ghost" onClick={onDelete}>
            <IconTrash size={15} /> Delete kit
          </button>
          <div className="flex items-center gap-3">
            <span className="text-xs text-muted" aria-live="polite">
              {dirty ? "Unsaved changes" : saved ? "Saved" : ""}
            </span>
            <button type="submit" className="btn btn-primary" disabled={busy || !dirty} aria-busy={busy}>
              {busy ? <span className="spinner" aria-hidden="true" /> : null}
              Save brand kit
            </button>
          </div>
        </div>
      ) : null}
    </form>
  );
}

function KitsView({ ws }: { ws: Workspace }) {
  const writable = canWrite(ws.role);
  const [kits, setKits] = useState<BrandKit[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [newName, setNewName] = useState("");
  const [createBusy, setCreateBusy] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<BrandKit | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const k = await api<BrandKit[]>(`/workspaces/${ws.id}/brand-kits`);
      setKits(k);
      setSelected((s) => (s && k.some((x) => x.id === s) ? s : k[0]?.id ?? null));
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [ws.id]);

  useEffect(() => {
    load();
  }, [load]);

  const create = async (e: FormEvent) => {
    e.preventDefault();
    setCreateBusy(true);
    setCreateError(null);
    try {
      const k = await api<BrandKit>(`/workspaces/${ws.id}/brand-kits`, { body: { name: newName.trim() } });
      setCreating(false);
      setNewName("");
      await load();
      setSelected(k.id);
    } catch (err) {
      setCreateError(errorMessage(err));
    } finally {
      setCreateBusy(false);
    }
  };

  const kit = kits?.find((k) => k.id === selected) ?? null;

  return (
    <div className="scroll-thin min-h-0 flex-1 overflow-y-auto">
      <div className="mx-auto w-full max-w-4xl space-y-6 px-4 py-6 sm:px-6 sm:py-8">
        <PageHeader
          title="Brand kits"
          description="Logos, colours, fonts, caption style, watermark, intro and outro, and tone of voice, applied to videos and generated images."
          actions={
            writable ? (
              <button type="button" className="btn btn-primary" onClick={() => setCreating(true)}>
                <IconPlus size={15} /> New brand kit
              </button>
            ) : undefined
          }
        />
        {!writable ? <Alert kind="info">You are a viewer in this workspace: brand kits are read-only.</Alert> : null}
        {error ? <ErrorState message={error} onRetry={load} /> : null}
        {!error && kits === null ? <LoadingState /> : null}
        {kits && kits.length === 0 ? (
          <EmptyState
            icon={<IconSparkle size={22} />}
            title="No brand kits yet"
            action={
              writable ? (
                <button type="button" className="btn btn-primary" onClick={() => setCreating(true)}>
                  <IconPlus size={15} /> New brand kit
                </button>
              ) : undefined
            }
          >
            The first kit becomes the workspace default.
          </EmptyState>
        ) : null}
        {kits && kits.length > 0 ? (
          <>
            {kits.length > 1 ? (
              <div className="flex flex-wrap gap-2" role="group" aria-label="Brand kits">
                {kits.map((k) => (
                  <button key={k.id} type="button" aria-pressed={k.id === selected} className={`btn btn-sm ${k.id === selected ? "btn-primary" : "btn-secondary"}`} onClick={() => setSelected(k.id)}>
                    {k.name}
                    {k.is_default ? <span className="badge ml-1">default</span> : null}
                  </button>
                ))}
              </div>
            ) : null}
            {kit ? (
              <KitEditor
                key={kit.id}
                ws={ws}
                kit={kit}
                writable={writable}
                onSaved={(k) => {
                  // Making one kit the default clears it on the others: reload the list when that changes.
                  if (k.is_default !== kit.is_default) load();
                  else setKits((l) => l?.map((x) => (x.id === k.id ? k : x)) ?? null);
                }}
                onDelete={() => setDeleting(kit)}
              />
            ) : null}
          </>
        ) : null}
      </div>
      <Dialog open={creating} onClose={() => setCreating(false)} title="New brand kit">
        <form className="space-y-4 pb-5" onSubmit={create}>
          <Field label="Name" htmlFor="new-kit-name">
            <input id="new-kit-name" className="input" required maxLength={120} value={newName} onChange={(e) => setNewName(e.target.value)} autoFocus />
          </Field>
          {createError ? <Alert kind="danger">{createError}</Alert> : null}
          <div className="flex justify-end gap-2">
            <button type="button" className="btn btn-secondary" onClick={() => setCreating(false)}>
              Cancel
            </button>
            <button type="submit" className="btn btn-primary" disabled={createBusy || !newName.trim()} aria-busy={createBusy}>
              {createBusy ? <span className="spinner" aria-hidden="true" /> : null}
              Create
            </button>
          </div>
        </form>
      </Dialog>
      <ConfirmDialog
        open={deleting !== null}
        onClose={() => setDeleting(null)}
        title="Delete this brand kit?"
        confirmLabel="Delete kit"
        danger
        onConfirm={async () => {
          if (!deleting) return;
          await api(`/brand-kits/${deleting.id}`, { method: "DELETE" });
          await load();
        }}
      >
        Projects using &ldquo;{deleting?.name}&rdquo; will render without a brand until another kit is chosen. Logos, fonts and clips stay in Files.
      </ConfirmDialog>
    </div>
  );
}

export function BrandKitsPage({ workspaceId }: { workspaceId: string }) {
  const ws = useRouteWorkspace(workspaceId);
  return (
    <>
      <TopBar title={ws ? `${ws.name} · Brand kits` : "Brand kits"}>
        <Link href={`/w/${workspaceId}/settings`} className="btn btn-ghost btn-sm">
          <IconArrowLeft size={15} /> <span className="hidden sm:inline">Workspace settings</span>
        </Link>
      </TopBar>
      {ws ? (
        <KitsView key={ws.id} ws={ws} />
      ) : (
        <EmptyState
          className="flex-1"
          icon={<IconSparkle size={22} />}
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

/** Link card for the workspace settings page. */
export function BrandKitsSection({ workspaceId }: { workspaceId: string }) {
  return (
    <Section title="Brand kits" description="Logos, colours, fonts, captions, watermark, intro and outro for videos and generated images.">
      <Link href={`/w/${workspaceId}/settings/brand`} className="btn btn-secondary">
        Manage brand kits
      </Link>
    </Section>
  );
}
