// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent, type KeyboardEvent as ReactKeyboardEvent, type PointerEvent as ReactPointerEvent, type ReactNode } from "react";
import { api, ApiError, errorMessage } from "@/lib/api";
import { useRouteWorkspace } from "@/lib/app-context";
import { relativeTime } from "@/lib/format";
import { useJobStream } from "@/lib/jobs";
import { canWrite, isActiveJob, type Asset, type AssetKind, type Job, type Workspace } from "@/lib/types";
import { TopBar } from "../AppShell";
import { downloadUrl } from "../files/FilesPage";
import { IconArrowLeft, IconChevronRight, IconDownload, IconFile, IconMusic, IconPlus, IconRefresh, IconTrash, IconVideo } from "../icons";
import { Alert, Dialog, EmptyState, ErrorState, Field, LoadingState, ProgressBar } from "../ui";
import {
  AssetField,
  AssetPicker,
  AssetThumb,
  ColorInput,
  clipLength,
  emptyTimeline,
  fmtTime,
  newAudio,
  newClip,
  newOverlay,
  NumberInput,
  round,
  SelectInput,
  timelineLength,
  Toggle,
  useAssetMap,
  useMediaDurations,
} from "./common";
import type { AudioTrack, BrandKit, Clip, Fit, PresetName, PresetsInfo, Quality, RenderOutput, TextOverlay, Timeline, VideoProject } from "./types";

type Sel = { type: "clip" | "audio" | "overlay"; id: string } | { type: "captions" } | null;
type PickFor = { what: "clip" | "audio" | "replace-clip" | "replace-audio" | "captions"; id?: string } | null;

const FIT_OPTIONS: { value: Fit; label: string }[] = [
  { value: "smart", label: "Smart (crop or blurred background)" },
  { value: "crop", label: "Crop to fill" },
  { value: "pad", label: "Fit inside (bars)" },
];
const POSITIONS = ["top", "center", "bottom", "top-left", "top-right", "bottom-left", "bottom-right"] as const;
const MIN_CLIP = 0.2;
const clamp = (n: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, n));
const label = (s: string) => s.charAt(0).toUpperCase() + s.slice(1).replace(/[-_]/g, " ");

/* ------------------------------------------------------------------ pointer drags */

/** Follow a pointer drag horizontally and report the distance moved, in seconds at the given scale. */
function dragSeconds(e: ReactPointerEvent<HTMLElement>, pxPerS: number, onMove: (dt: number) => void) {
  if (e.button !== 0) return;
  e.preventDefault();
  e.stopPropagation();
  const el = e.currentTarget;
  const x0 = e.clientX;
  el.setPointerCapture(e.pointerId);
  const move = (ev: PointerEvent) => onMove((ev.clientX - x0) / pxPerS);
  const end = () => {
    el.removeEventListener("pointermove", move);
    el.removeEventListener("pointerup", end);
    el.removeEventListener("pointercancel", end);
  };
  el.addEventListener("pointermove", move);
  el.addEventListener("pointerup", end);
  el.addEventListener("pointercancel", end);
}

/* ------------------------------------------------------------------ trim handle */

function TrimHandle({ side, label: name, value, min, max, onChange, onDrag, disabled }: {
  side: "left" | "right";
  label: string;
  value: number;
  min: number;
  max: number;
  onChange: (v: number) => void;
  onDrag: (e: ReactPointerEvent<HTMLElement>) => void;
  disabled: boolean;
}) {
  const onKey = (e: ReactKeyboardEvent) => {
    const step = e.shiftKey ? 1 : 0.1;
    let v: number | null = null;
    if (e.key === "ArrowLeft" || e.key === "ArrowDown") v = value - step;
    else if (e.key === "ArrowRight" || e.key === "ArrowUp") v = value + step;
    else if (e.key === "Home") v = min;
    else if (e.key === "End" && Number.isFinite(max)) v = max;
    if (v === null) return;
    e.preventDefault();
    e.stopPropagation();
    onChange(round(clamp(v, min, max)));
  };
  return (
    <span
      role="slider"
      tabIndex={disabled ? -1 : 0}
      aria-label={name}
      aria-valuemin={round(min)}
      aria-valuemax={Number.isFinite(max) ? round(max) : undefined}
      aria-valuenow={round(value)}
      aria-valuetext={`${value.toFixed(1)} seconds`}
      aria-disabled={disabled || undefined}
      title={`${name}: ${value.toFixed(1)} s (drag, or focus and use the arrow keys)`}
      className={`absolute inset-y-0 z-10 w-2.5 cursor-ew-resize bg-accent/70 opacity-70 hover:opacity-100 focus-visible:opacity-100 ${side === "left" ? "left-0 rounded-l-md" : "right-0 rounded-r-md"} ${disabled ? "pointer-events-none hidden" : ""}`}
      onKeyDown={onKey}
      onPointerDown={disabled ? undefined : onDrag}
    />
  );
}

/* ------------------------------------------------------------------ render jobs */

function RenderJobCard({ initial, presetLabel, onDone }: { initial: Job; presetLabel: (k: string) => string; onDone: () => void }) {
  const live = useJobStream(isActiveJob(initial.status) ? initial.id : null, onDone);
  const job = live ?? initial;
  const out = (job.output ?? {}) as RenderOutput;
  const assetId = job.status === "succeeded" ? out.asset_ids?.[0] ?? null : null;
  const assets = useAssetMap(assetId ? [assetId] : []);
  const asset = assetId ? assets[assetId] : null;
  const preset = String((job.input as { preset?: string } | null)?.preset ?? "");
  return (
    <li className="space-y-2 rounded-lg border border-border p-3">
      <div className="flex items-center justify-between gap-2 text-sm">
        <span className="min-w-0 truncate font-medium">{presetLabel(preset)}</span>
        <span className={`badge ${job.status === "failed" ? "badge-danger" : job.status === "succeeded" ? "badge-success" : ""}`}>{job.status}</span>
      </div>
      <p className="text-xs text-muted">
        {String((job.input as { quality?: string } | null)?.quality ?? "standard")} quality · {relativeTime(job.created_at)}
        {out.duration_s ? ` · ${fmtTime(out.duration_s)}` : ""}
      </p>
      {isActiveJob(job.status) ? (
        <ProgressBar value={job.status === "queued" ? null : job.progress} label={out.note || (job.status === "queued" ? "Waiting for a free worker…" : "Rendering…")} />
      ) : null}
      {isActiveJob(job.status) ? (
        <p className="text-xs text-muted" aria-live="polite">
          {job.status === "queued" ? "Queued" : `${out.note ? label(out.note) : "Rendering"} · ${Math.round(job.progress * 100)}%`}
        </p>
      ) : null}
      {job.status === "failed" ? <Alert kind="danger">{job.error || "The render failed."}</Alert> : null}
      {out.notes && out.notes.length > 0 ? (
        <ul className="list-disc pl-5 text-xs text-muted">
          {out.notes.map((n, i) => (
            <li key={i}>{n}</li>
          ))}
        </ul>
      ) : null}
      {asset ? (
        <div className="space-y-1.5">
          <video controls preload="metadata" src={asset.url} className="max-h-64 w-full rounded-md bg-black" />
          <div className="flex justify-end">
            <a className="btn btn-secondary btn-sm" href={downloadUrl(asset)} download={asset.name}>
              <IconDownload size={14} /> Download MP4
            </a>
          </div>
        </div>
      ) : null}
    </li>
  );
}

function RenderPanel({ project, presets, writable, dirty, saveFirst, estLength }: {
  project: VideoProject;
  presets: PresetsInfo | null;
  writable: boolean;
  dirty: boolean;
  saveFirst: () => Promise<boolean>;
  estLength: number;
}) {
  const [chosen, setChosen] = useState<PresetName[]>([project.preset]);
  const [quality, setQuality] = useState<Quality>("standard");
  const [trim, setTrim] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [jobs, setJobs] = useState<Job[] | null>(null);
  const [jobsError, setJobsError] = useState<string | null>(null);

  useEffect(() => setChosen((c) => (c.length === 0 ? [project.preset] : c)), [project.preset]);

  const loadJobs = useCallback(async () => {
    setJobsError(null);
    try {
      setJobs(await api<Job[]>(`/video-projects/${project.id}/renders`));
    } catch (e) {
      setJobsError(errorMessage(e));
    }
  }, [project.id]);

  useEffect(() => {
    loadJobs();
  }, [loadJobs]);

  const presetLabel = (k: string) => presets?.presets.find((p) => p.key === k)?.label ?? k;
  const tooLong = chosen
    .map((k) => presets?.presets.find((p) => p.key === k))
    .filter((p) => p && p.max_seconds !== null && estLength > (p.max_seconds ?? 0));

  const toggle = (k: PresetName) => setChosen((c) => (c.includes(k) ? c.filter((x) => x !== k) : c.length >= 4 ? c : [...c, k]));

  const render = async () => {
    setError(null);
    setBusy(true);
    try {
      if (dirty && !(await saveFirst())) return;
      const r = await api<{ jobs: Job[] }>(`/video-projects/${project.id}/render`, { body: { presets: chosen, quality, trim_to_max: trim } });
      setJobs((l) => [...r.jobs, ...(l ?? [])]);
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="card p-4" aria-labelledby="render-title">
      <h2 id="render-title" className="text-base font-semibold">
        Render
      </h2>
      {writable ? (
        <div className="mt-3 space-y-3">
          <fieldset>
            <legend className="mb-1.5 text-sm font-medium">Formats (up to 4)</legend>
            <div className="scroll-thin grid max-h-52 gap-1.5 overflow-y-auto pr-1">
              {presets?.presets.map((p) => (
                <Toggle
                  key={p.key}
                  checked={chosen.includes(p.key)}
                  onChange={() => toggle(p.key)}
                  disabled={!chosen.includes(p.key) && chosen.length >= 4}
                  label={
                    <>
                      {p.label} <span className="text-xs text-muted">{p.width}×{p.height}{p.max_seconds ? `, max ${p.max_seconds} s` : ""}</span>
                    </>
                  }
                />
              ))}
            </div>
          </fieldset>
          <SelectInput
            id="render-quality"
            label="Quality"
            value={quality}
            onChange={setQuality}
            options={[
              { value: "draft", label: "Draft (fast, larger file)" },
              { value: "standard", label: "Standard" },
              { value: "high", label: "High (slow)" },
            ]}
          />
          <Toggle checked={trim} onChange={setTrim} label="Trim to the platform's limit" hint="Otherwise a video that is too long fails with a message." />
          {tooLong.length > 0 && !trim ? (
            <Alert kind="warning">
              About {fmtTime(estLength)} long: longer than {tooLong.map((p) => `${p!.label} (${p!.max_seconds} s)`).join(", ")} allows.
            </Alert>
          ) : null}
          {error ? <Alert kind="danger">{error}</Alert> : null}
          <button type="button" className="btn btn-primary btn-block" onClick={render} disabled={busy || chosen.length === 0 || project.problems.length > 0} aria-busy={busy}>
            {busy ? <span className="spinner" aria-hidden="true" /> : <IconVideo size={15} />}
            {dirty ? "Save and render" : "Render"}
            {chosen.length > 1 ? ` ${chosen.length} formats` : ""}
          </button>
          {project.problems.length > 0 ? <p className="hint">Fix the problems listed above first.</p> : null}
        </div>
      ) : null}
      <div className="mt-5 flex items-center justify-between">
        <h3 className="text-sm font-semibold">Renders</h3>
        <button type="button" className="btn btn-ghost btn-sm" onClick={loadJobs}>
          <IconRefresh size={14} /> Refresh
        </button>
      </div>
      {jobsError ? <Alert kind="danger" className="mt-2">{jobsError}</Alert> : null}
      {jobs === null && !jobsError ? <LoadingState label="Loading renders…" className="min-h-0 py-4" /> : null}
      {jobs && jobs.length === 0 ? <p className="mt-2 text-sm text-muted">Nothing rendered yet. Finished videos are also saved to Files.</p> : null}
      {jobs && jobs.length > 0 ? (
        <ul className="mt-2 space-y-2">
          {jobs.map((j) => (
            <RenderJobCard key={j.id} initial={j} presetLabel={presetLabel} onDone={() => {}} />
          ))}
        </ul>
      ) : null}
    </section>
  );
}

/* ------------------------------------------------------------------ inspector */

function ClipInspector({ clip, index, asset, sourceS, writable, onChange, onRemove, onMove, onReplace, count }: {
  clip: Clip;
  index: number;
  count: number;
  asset: Asset | null | undefined;
  sourceS: number | null | undefined;
  writable: boolean;
  onChange: (patch: Partial<Clip>) => void;
  onRemove: () => void;
  onMove: (dir: -1 | 1) => void;
  onReplace: () => void;
}) {
  const isImage = asset?.kind === "image";
  const len = clipLength(clip, asset?.kind, sourceS);
  const end = clip.in_s + len;
  const fit = clip.fit;
  const id = `clip-${clip.id}`;
  return (
    <div className="space-y-4">
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <h3 className="truncate font-semibold" title={asset?.name}>
            Clip {index + 1}: {clip.label || asset?.name || clip.placeholder || (clip.asset_id && asset === undefined ? "loading…" : "missing file")}
          </h3>
          <p className="text-xs text-muted">
            {isImage ? "Image" : "Video"} · plays {len.toFixed(1)} s{!isImage && sourceS ? ` of ${sourceS.toFixed(1)} s` : ""}
          </p>
        </div>
        {writable ? (
          <div className="flex shrink-0 gap-1">
            <button type="button" className="btn btn-ghost btn-sm" onClick={() => onMove(-1)} disabled={index === 0} aria-label="Move clip earlier">
              <IconArrowLeft size={14} />
            </button>
            <button type="button" className="btn btn-ghost btn-sm" onClick={() => onMove(1)} disabled={index === count - 1} aria-label="Move clip later">
              <IconChevronRight size={14} />
            </button>
            <button type="button" className="btn btn-ghost btn-sm" onClick={onRemove} aria-label="Remove clip">
              <IconTrash size={14} />
            </button>
          </div>
        ) : null}
      </div>
      {clip.placeholder && !clip.asset_id ? (
        <Alert kind="warning" action={writable ? <button type="button" className="btn btn-secondary btn-sm" onClick={onReplace}>Choose file</button> : undefined}>
          Placeholder &ldquo;{clip.placeholder}&rdquo;: choose a video or image for it.
        </Alert>
      ) : null}
      {asset === null && clip.asset_id ? <Alert kind="danger">This file no longer exists. Replace or remove the clip.</Alert> : null}
      {asset?.kind === "video" ? (
        <video key={`${clip.in_s}-${end}`} controls preload="metadata" src={`${asset.url}#t=${clip.in_s.toFixed(2)},${end.toFixed(2)}`} className="max-h-72 w-full rounded-lg bg-black" aria-label={`Preview of clip ${index + 1}`} />
      ) : asset?.kind === "image" ? (
        <img src={asset.url} alt={`Preview of clip ${index + 1}`} className="max-h-72 w-full rounded-lg border border-border bg-surface-2 object-contain" />
      ) : null}
      <div className="grid gap-3 sm:grid-cols-2">
        {isImage ? (
          <NumberInput id={`${id}-dur`} label="Duration" suffix="s" value={clip.duration_s} min={MIN_CLIP} max={600} disabled={!writable} onChange={(v) => onChange({ duration_s: v })} placeholder="4" />
        ) : (
          <>
            <NumberInput id={`${id}-in`} label="In point" suffix="s" value={clip.in_s} min={0} max={sourceS ?? 21600} disabled={!writable} onChange={(v) => onChange({ in_s: v ?? 0 })} />
            <NumberInput id={`${id}-out`} label="Out point" suffix="s, empty = end" value={clip.out_s} min={0.1} max={sourceS ?? 21600} disabled={!writable} onChange={(v) => onChange({ out_s: v })} placeholder={sourceS ? sourceS.toFixed(1) : "end"} />
          </>
        )}
        <SelectInput
          id={`${id}-tr`}
          label="Transition in"
          value={index === 0 ? "cut" : clip.transition.type}
          disabled={!writable || index === 0}
          onChange={(v) => onChange({ transition: { ...clip.transition, type: v } })}
          options={[
            { value: "cut", label: "Cut" },
            { value: "crossfade", label: "Crossfade" },
          ]}
        />
        {clip.transition.type === "crossfade" && index > 0 ? (
          <NumberInput id={`${id}-trd`} label="Crossfade" suffix="s" value={clip.transition.duration_s} min={0.1} max={3} disabled={!writable} onChange={(v) => onChange({ transition: { ...clip.transition, duration_s: v ?? 0.5 } })} />
        ) : null}
        <div>
          <label className="label" htmlFor={`${id}-fit`}>
            Fit to frame
          </label>
          <select id={`${id}-fit`} className="select" value={fit ?? ""} disabled={!writable} onChange={(e) => onChange({ fit: (e.target.value || null) as Fit | null })}>
            <option value="">Project setting</option>
            {FIT_OPTIONS.map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}
              </option>
            ))}
          </select>
        </div>
        {!isImage ? (
          <NumberInput id={`${id}-vol`} label="Clip sound volume" suffix="0–2" step={0.05} value={clip.volume} min={0} max={2} disabled={!writable || clip.mute} onChange={(v) => onChange({ volume: v ?? 1 })} />
        ) : null}
      </div>
      <div className="grid gap-3 sm:grid-cols-2">
        <div>
          <label className="label" htmlFor={`${id}-fx`}>
            Focus, left to right <span className="font-normal text-muted">({Math.round(clip.focus_x * 100)}%)</span>
          </label>
          <input id={`${id}-fx`} type="range" min={0} max={1} step={0.05} className="w-full accent-[var(--accent)]" value={clip.focus_x} disabled={!writable} onChange={(e) => onChange({ focus_x: e.target.valueAsNumber })} />
        </div>
        <div>
          <label className="label" htmlFor={`${id}-fy`}>
            Focus, top to bottom <span className="font-normal text-muted">({Math.round(clip.focus_y * 100)}%)</span>
          </label>
          <input id={`${id}-fy`} type="range" min={0} max={1} step={0.05} className="w-full accent-[var(--accent)]" value={clip.focus_y} disabled={!writable} onChange={(e) => onChange({ focus_y: e.target.valueAsNumber })} />
        </div>
      </div>
      <p className="hint -mt-2">The focus point decides which part of the picture stays when it is cropped.</p>
      <div className="flex flex-wrap items-center gap-4">
        {!isImage ? <Toggle checked={clip.mute} onChange={(v) => onChange({ mute: v })} disabled={!writable} label="Mute this clip" /> : null}
        {writable ? (
          <button type="button" className="btn btn-secondary btn-sm" onClick={onReplace}>
            Replace file
          </button>
        ) : null}
      </div>
      <Field label="Label (optional)" htmlFor={`${id}-label`}>
        <input id={`${id}-label`} className="input" maxLength={200} value={clip.label} disabled={!writable} onChange={(e) => onChange({ label: e.target.value })} />
      </Field>
    </div>
  );
}

function AudioInspector({ track, index, asset, sourceS, writable, onChange, onRemove, onReplace }: {
  track: AudioTrack;
  index: number;
  asset: Asset | null | undefined;
  sourceS: number | null | undefined;
  writable: boolean;
  onChange: (patch: Partial<AudioTrack>) => void;
  onRemove: () => void;
  onReplace: () => void;
}) {
  const id = `audio-${track.id}`;
  const end = track.out_s ?? sourceS ?? null;
  return (
    <div className="space-y-4">
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <h3 className="truncate font-semibold">
            Audio {index + 1}: {track.label || asset?.name || track.placeholder || (track.asset_id && asset === undefined ? "loading…" : "missing file")}
          </h3>
          <p className="text-xs text-muted">Starts at {fmtTime(track.start_s)} on the timeline</p>
        </div>
        {writable ? (
          <button type="button" className="btn btn-ghost btn-sm" onClick={onRemove} aria-label="Remove audio track">
            <IconTrash size={14} />
          </button>
        ) : null}
      </div>
      {track.placeholder && !track.asset_id ? (
        <Alert kind="warning" action={writable ? <button type="button" className="btn btn-secondary btn-sm" onClick={onReplace}>Choose file</button> : undefined}>
          Placeholder &ldquo;{track.placeholder}&rdquo;: choose an audio file for it.
        </Alert>
      ) : null}
      {asset && (asset.kind === "audio" || asset.kind === "video") ? (
        <audio key={`${track.in_s}-${end}`} controls preload="metadata" src={`${asset.url}#t=${track.in_s.toFixed(2)}${end ? `,${end.toFixed(2)}` : ""}`} className="w-full" aria-label={`Preview of audio track ${index + 1}`} />
      ) : null}
      <div className="grid gap-3 sm:grid-cols-2">
        <SelectInput
          id={`${id}-role`}
          label="Role"
          value={track.role}
          disabled={!writable}
          onChange={(v) => onChange({ role: v, loop: v === "music" ? true : track.loop })}
          options={[
            { value: "voiceover", label: "Voice-over" },
            { value: "music", label: "Music" },
            { value: "sfx", label: "Sound effect" },
          ]}
        />
        <NumberInput id={`${id}-start`} label="Starts at" suffix="s" value={track.start_s} min={0} max={21600} disabled={!writable} onChange={(v) => onChange({ start_s: v ?? 0 })} />
        <NumberInput id={`${id}-in`} label="From (in the file)" suffix="s" value={track.in_s} min={0} max={sourceS ?? 21600} disabled={!writable} onChange={(v) => onChange({ in_s: v ?? 0 })} />
        <NumberInput id={`${id}-out`} label="To (in the file)" suffix="s, empty = end" value={track.out_s} min={0.1} max={sourceS ?? 21600} disabled={!writable} onChange={(v) => onChange({ out_s: v })} placeholder={sourceS ? sourceS.toFixed(1) : "end"} />
        <NumberInput id={`${id}-vol`} label="Volume" suffix="0–2" step={0.05} value={track.volume} min={0} max={2} disabled={!writable} onChange={(v) => onChange({ volume: v ?? 1 })} />
        <NumberInput id={`${id}-fi`} label="Fade in" suffix="s" value={track.fade_in_s} min={0} max={10} disabled={!writable} onChange={(v) => onChange({ fade_in_s: v ?? 0 })} />
        <NumberInput id={`${id}-fo`} label="Fade out" suffix="s" value={track.fade_out_s} min={0} max={10} disabled={!writable} onChange={(v) => onChange({ fade_out_s: v ?? 0 })} />
      </div>
      <div className="flex flex-wrap gap-4">
        <Toggle checked={track.loop} onChange={(v) => onChange({ loop: v })} disabled={!writable} label="Loop to the end" />
        {track.role === "music" ? <Toggle checked={track.duck} onChange={(v) => onChange({ duck: v })} disabled={!writable} label="Lower under the voice-over" /> : null}
        {writable ? (
          <button type="button" className="btn btn-secondary btn-sm" onClick={onReplace}>
            Replace file
          </button>
        ) : null}
      </div>
    </div>
  );
}

function OverlayInspector({ ov, index, writable, onChange, onRemove }: {
  ov: TextOverlay;
  index: number;
  writable: boolean;
  onChange: (patch: Partial<TextOverlay>) => void;
  onRemove: () => void;
}) {
  const id = `ov-${ov.id}`;
  return (
    <div className="space-y-4">
      <div className="flex items-start justify-between gap-2">
        <h3 className="font-semibold">Text {index + 1}</h3>
        {writable ? (
          <button type="button" className="btn btn-ghost btn-sm" onClick={onRemove} aria-label="Remove text">
            <IconTrash size={14} />
          </button>
        ) : null}
      </div>
      <Field label="Text" htmlFor={`${id}-text`} hint="Text in {{double_braces}} is a template variable.">
        <textarea id={`${id}-text`} className="textarea" rows={2} maxLength={300} value={ov.text} disabled={!writable} onChange={(e) => onChange({ text: e.target.value })} />
      </Field>
      <div className="grid gap-3 sm:grid-cols-2">
        <NumberInput id={`${id}-start`} label="From" suffix="s" value={ov.start_s} min={0} max={21600} disabled={!writable} onChange={(v) => onChange({ start_s: v ?? 0 })} />
        <NumberInput id={`${id}-end`} label="To" suffix="s" value={ov.end_s} min={0.1} max={21600} disabled={!writable} onChange={(v) => onChange({ end_s: v ?? ov.start_s + 1 })} />
        <SelectInput id={`${id}-pos`} label="Position" value={ov.position} disabled={!writable} onChange={(v) => onChange({ position: v })} options={POSITIONS.map((p) => ({ value: p, label: label(p) }))} />
        <SelectInput
          id={`${id}-size`}
          label="Size"
          value={ov.size}
          disabled={!writable}
          onChange={(v) => onChange({ size: v })}
          options={[
            { value: "s", label: "Small" },
            { value: "m", label: "Medium" },
            { value: "l", label: "Large" },
            { value: "xl", label: "Extra large" },
          ]}
        />
        <SelectInput
          id={`${id}-font`}
          label="Brand font"
          value={ov.font}
          disabled={!writable}
          onChange={(v) => onChange({ font: v })}
          options={[
            { value: "heading", label: "Heading" },
            { value: "body", label: "Body" },
          ]}
        />
        <ColorInput id={`${id}-color`} label="Colour (empty: brand text colour)" value={ov.color} allowEmpty disabled={!writable} onChange={(v) => onChange({ color: v })} />
      </div>
      <Toggle checked={ov.background} onChange={(v) => onChange({ background: v })} disabled={!writable} label="Box behind the text" />
      {ov.background ? (
        <ColorInput id={`${id}-bg`} label="Box colour (empty: automatic)" value={ov.background_color} allowEmpty disabled={!writable} onChange={(v) => onChange({ background_color: v })} />
      ) : null}
    </div>
  );
}

function CaptionsInspector({ tl, wsId, writable, setTl }: { tl: Timeline; wsId: string; writable: boolean; setTl: (fn: (t: Timeline) => Timeline) => void }) {
  const c = tl.captions;
  if (!c) return null;
  const change = (patch: Partial<NonNullable<Timeline["captions"]>>) => setTl((t) => (t.captions ? { ...t, captions: { ...t.captions, ...patch } } : t));
  return (
    <div className="space-y-4">
      <div className="flex items-start justify-between gap-2">
        <h3 className="font-semibold">Captions</h3>
        {writable ? (
          <button type="button" className="btn btn-ghost btn-sm" onClick={() => setTl((t) => ({ ...t, captions: null }))} aria-label="Remove captions">
            <IconTrash size={14} />
          </button>
        ) : null}
      </div>
      <AssetField
        id="captions-file"
        label="Subtitle file (.srt or .vtt)"
        wsId={wsId}
        kinds={["document", "file"]}
        value={c.asset_id}
        writable={writable}
        hint={c.placeholder && !c.asset_id ? `Placeholder "${c.placeholder}"` : "Transcripts from Studio → Transcribe work as they are."}
        onChange={(a) => (a ? change({ asset_id: a.id, placeholder: null }) : setTl((t) => ({ ...t, captions: null })))}
      />
      <div className="grid gap-3 sm:grid-cols-2">
        <SelectInput
          id="captions-mode"
          label="Show as"
          value={c.mode}
          disabled={!writable}
          onChange={(v) => change({ mode: v })}
          options={[
            { value: "burn", label: "Burned into the picture" },
            { value: "soft", label: "Subtitle track (viewers switch on)" },
          ]}
        />
        <NumberInput id="captions-offset" label="Shift" suffix="s, + later" value={c.offset_s} min={-600} max={600} disabled={!writable} onChange={(v) => change({ offset_s: v ?? 0 })} />
        <Field label="Language code" htmlFor="captions-lang" hint="ISO 639, e.g. en, de, fra">
          <input id="captions-lang" className="input" maxLength={3} value={c.language} disabled={!writable} onChange={(e) => change({ language: e.target.value.toLowerCase().replace(/[^a-z]/g, "") || "und" })} />
        </Field>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ track view */

function Ruler({ length, pxPerS }: { length: number; pxPerS: number }) {
  const step = pxPerS >= 60 ? 1 : pxPerS >= 25 ? 2 : pxPerS >= 10 ? 5 : 10;
  const marks = [];
  for (let s = 0; s <= length + step; s += step) marks.push(s);
  return (
    <div className="relative h-5 border-b border-border text-[0.65rem] text-muted" aria-hidden="true" style={{ width: (length + step) * pxPerS }}>
      {marks.map((s) => (
        <span key={s} className="absolute top-0 border-l border-border pl-1" style={{ left: s * pxPerS }}>
          {fmtTime(s).replace(/\.0$/, "")}
        </span>
      ))}
    </div>
  );
}

function TrackLabel({ children }: { children: ReactNode }) {
  return <div className="sticky left-0 z-20 flex w-24 shrink-0 items-center gap-1.5 bg-surface pr-2 text-xs font-medium text-muted">{children}</div>;
}

/* ------------------------------------------------------------------ editor */

function SaveTemplateDialog({ open, onClose, ws, project, timeline }: { open: boolean; onClose: () => void; ws: Workspace; project: VideoProject; timeline: Timeline }) {
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  useEffect(() => {
    if (open) {
      setName(`${project.name} template`);
      setDescription("");
      setError(null);
      setDone(false);
    }
  }, [open, project.name]);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api(`/workspaces/${ws.id}/video-templates`, { body: { name: name.trim(), description, preset: project.preset, timeline } });
      setDone(true);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog open={open} onClose={onClose} title="Save as template" description="Other members of this workspace can start new projects from it.">
      {done ? (
        <div className="space-y-4 pb-5">
          <Alert kind="success">Template saved. It is listed on the Video editor page.</Alert>
          <div className="flex justify-end">
            <button type="button" className="btn btn-primary" onClick={onClose}>
              Done
            </button>
          </div>
        </div>
      ) : (
        <form className="space-y-4 pb-5" onSubmit={submit}>
          <Field label="Name" htmlFor="tpl-name">
            <input id="tpl-name" className="input" required maxLength={120} value={name} onChange={(e) => setName(e.target.value)} autoFocus />
          </Field>
          <Field label="Description" htmlFor="tpl-desc">
            <textarea id="tpl-desc" className="textarea" rows={3} maxLength={2000} value={description} onChange={(e) => setDescription(e.target.value)} />
          </Field>
          {error ? <Alert kind="danger">{error}</Alert> : null}
          <div className="flex justify-end gap-2">
            <button type="button" className="btn btn-secondary" onClick={onClose}>
              Cancel
            </button>
            <button type="submit" className="btn btn-primary" disabled={busy || !name.trim()} aria-busy={busy}>
              {busy ? <span className="spinner" aria-hidden="true" /> : null}
              Save template
            </button>
          </div>
        </form>
      )}
    </Dialog>
  );
}

function Editor({ ws, initial, presets, kits }: { ws: Workspace; initial: VideoProject; presets: PresetsInfo | null; kits: BrandKit[] }) {
  const writable = canWrite(ws.role);
  const [project, setProject] = useState(initial);
  const [tl, setTlRaw] = useState<Timeline>(initial.timeline ?? emptyTimeline());
  const [name, setName] = useState(initial.name);
  const [preset, setPreset] = useState<PresetName>(initial.preset);
  const [kitId, setKitId] = useState<string | null>(initial.brand_kit_id);
  const [sel, setSel] = useState<Sel>(initial.timeline.clips[0] ? { type: "clip", id: initial.timeline.clips[0].id } : null);
  const [pick, setPick] = useState<PickFor>(null);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [conflict, setConflict] = useState(false);
  const [savedAt, setSavedAt] = useState<string | null>(null);
  const [pxPerS, setPxPerS] = useState(40);
  const [announce, setAnnounce] = useState("");
  const [focusId, setFocusId] = useState<string | null>(null);
  const [dragIndex, setDragIndex] = useState<number | null>(null);
  const [dropIndex, setDropIndex] = useState<number | null>(null);
  const [tplOpen, setTplOpen] = useState(false);
  const clipRefs = useRef(new Map<string, HTMLButtonElement>());

  const setTl = useCallback((fn: (t: Timeline) => Timeline) => setTlRaw(fn), []);

  const ids = useMemo(
    () => [...tl.clips.map((c) => c.asset_id), ...tl.audio.map((a) => a.asset_id), tl.captions?.asset_id ?? null].filter((x): x is string => !!x),
    [tl],
  );
  const assets = useAssetMap(ids);
  const durations = useMediaDurations(Object.values(assets));
  const kindOf = (id: string | null) => (id ? assets[id]?.kind : undefined);

  const lengths = tl.clips.map((c) => clipLength(c, kindOf(c.asset_id), c.asset_id ? durations[c.asset_id] : null));
  const starts: number[] = [];
  lengths.reduce((acc, d, i) => {
    const overlap = i > 0 && tl.clips[i].transition.type === "crossfade" ? Math.min(tl.clips[i].transition.duration_s, d / 2, lengths[i - 1] / 2) : 0;
    const s = Math.max(0, acc - overlap);
    starts.push(s);
    return s + d;
  }, 0);
  const total = timelineLength(lengths, tl.clips);
  const viewLength = Math.max(total, ...tl.audio.map((a) => a.start_s + 1), ...tl.overlays.map((o) => o.end_s), 10);

  const snapshot = JSON.stringify({ name, preset, kitId, tl });
  const serverSnapshot = JSON.stringify({ name: project.name, preset: project.preset, kitId: project.brand_kit_id, tl: project.timeline });
  const dirty = writable && snapshot !== serverSnapshot;

  const reset = useCallback((p: VideoProject) => {
    setProject(p);
    setTlRaw(p.timeline);
    setName(p.name);
    setPreset(p.preset);
    setKitId(p.brand_kit_id);
  }, []);

  const save = useCallback(async (): Promise<boolean> => {
    setSaving(true);
    setSaveError(null);
    try {
      const p = await api<VideoProject>(`/video-projects/${project.id}`, {
        method: "PATCH",
        body: { name: name.trim() || "Untitled video", preset, brand_kit_id: kitId, timeline: tl, revision: project.revision },
      });
      reset(p);
      setSavedAt(new Date().toISOString());
      setConflict(false);
      return true;
    } catch (e) {
      if (e instanceof ApiError && e.code === "revision_conflict") setConflict(true);
      setSaveError(errorMessage(e));
      return false;
    } finally {
      setSaving(false);
    }
  }, [project.id, project.revision, name, preset, kitId, tl, reset]);

  const reload = async () => {
    setSaveError(null);
    try {
      reset(await api<VideoProject>(`/video-projects/${project.id}`));
      setConflict(false);
    } catch (e) {
      setSaveError(errorMessage(e));
    }
  };

  // Ctrl/Cmd+S saves; leaving with unsaved changes asks the browser to warn.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
        e.preventDefault();
        if (dirty && !saving) save();
      }
    };
    const onUnload = (e: BeforeUnloadEvent) => {
      if (dirty) e.preventDefault();
    };
    document.addEventListener("keydown", onKey);
    window.addEventListener("beforeunload", onUnload);
    return () => {
      document.removeEventListener("keydown", onKey);
      window.removeEventListener("beforeunload", onUnload);
    };
  }, [dirty, saving, save]);

  useEffect(() => {
    if (!focusId) return;
    clipRefs.current.get(focusId)?.focus();
    setFocusId(null);
  }, [focusId, tl]);

  /* --- clip operations */

  const updateClip = (id: string, patch: Partial<Clip> | ((c: Clip) => Partial<Clip>)) =>
    setTl((t) => ({ ...t, clips: t.clips.map((c) => (c.id === id ? { ...c, ...(typeof patch === "function" ? patch(c) : patch) } : c)) }));

  const moveClip = (from: number, to: number) => {
    if (to < 0 || to >= tl.clips.length || from === to) return;
    const c = tl.clips[from];
    setTl((t) => {
      const clips = [...t.clips];
      const [x] = clips.splice(from, 1);
      clips.splice(to, 0, x);
      return { ...t, clips };
    });
    setAnnounce(`Clip moved to position ${to + 1} of ${tl.clips.length}.`);
    setFocusId(c.id);
  };

  const removeClip = (id: string) => {
    const i = tl.clips.findIndex((c) => c.id === id);
    setTl((t) => ({ ...t, clips: t.clips.filter((c) => c.id !== id) }));
    const next = tl.clips[i + 1] ?? tl.clips[i - 1];
    setSel(next ? { type: "clip", id: next.id } : null);
    if (next) setFocusId(next.id);
    setAnnounce("Clip removed.");
  };

  /** Bounds for a clip's in point and out point / duration, in seconds. */
  const bounds = (c: Clip) => {
    const src = c.asset_id ? durations[c.asset_id] ?? null : null;
    const outNow = c.out_s ?? src ?? c.in_s + 5;
    return { src, outNow, inMax: Math.max(0, outNow - MIN_CLIP), outMin: c.in_s + MIN_CLIP, outMax: src ?? 21600 };
  };

  const setIn = (c: Clip, v: number) => {
    const b = bounds(c);
    const n = round(clamp(v, 0, b.inMax));
    updateClip(c.id, { in_s: n });
    setAnnounce(`In point ${n.toFixed(1)} seconds.`);
  };
  const setOut = (c: Clip, v: number) => {
    if (kindOf(c.asset_id) === "image") {
      const n = round(clamp(v, MIN_CLIP, 600));
      updateClip(c.id, { duration_s: n });
      setAnnounce(`Duration ${n.toFixed(1)} seconds.`);
      return;
    }
    const b = bounds(c);
    const n = round(clamp(v, b.outMin, b.outMax));
    updateClip(c.id, { out_s: b.src !== null && Math.abs(n - b.src) < 0.01 ? null : n });
    setAnnounce(`Out point ${n.toFixed(1)} seconds.`);
  };

  const onClipKey = (e: ReactKeyboardEvent, c: Clip, i: number) => {
    const step = e.shiftKey ? 1 : 0.1;
    const image = kindOf(c.asset_id) === "image";
    if (e.altKey && (e.key === "ArrowLeft" || e.key === "ArrowRight")) {
      e.preventDefault();
      if (writable) moveClip(i, i + (e.key === "ArrowLeft" ? -1 : 1));
      return;
    }
    if (e.key === "ArrowLeft" || e.key === "ArrowRight" || e.key === "Home" || e.key === "End") {
      e.preventDefault();
      const j = e.key === "Home" ? 0 : e.key === "End" ? tl.clips.length - 1 : clamp(i + (e.key === "ArrowLeft" ? -1 : 1), 0, tl.clips.length - 1);
      const next = tl.clips[j];
      setSel({ type: "clip", id: next.id });
      clipRefs.current.get(next.id)?.focus();
      return;
    }
    if (!writable) return;
    if (e.code === "BracketLeft" || e.code === "BracketRight") {
      e.preventDefault();
      if (image) setAnnounce("Images have no in point; use , and . to change the duration.");
      else setIn(c, c.in_s + (e.code === "BracketLeft" ? -step : step));
    } else if (e.code === "Comma" || e.code === "Period") {
      e.preventDefault();
      const cur = image ? c.duration_s || 4 : bounds(c).outNow;
      setOut(c, cur + (e.code === "Comma" ? -step : step));
    } else if (e.key === "Delete" || e.key === "Backspace") {
      e.preventDefault();
      removeClip(c.id);
    }
  };

  const onPick = (a: Asset) => {
    const p = pick;
    setPick(null);
    if (!p) return;
    if (p.what === "clip") {
      const c = newClip(a);
      setTl((t) => ({ ...t, clips: [...t.clips, c] }));
      setSel({ type: "clip", id: c.id });
      setFocusId(c.id);
    } else if (p.what === "replace-clip" && p.id) {
      updateClip(p.id, (c) => ({ asset_id: a.id, placeholder: null, in_s: 0, out_s: null, duration_s: a.kind === "image" ? c.duration_s || 4 : null }));
    } else if (p.what === "audio") {
      const tr = newAudio(a, 0);
      setTl((t) => ({ ...t, audio: [...t.audio, tr] }));
      setSel({ type: "audio", id: tr.id });
    } else if (p.what === "replace-audio" && p.id) {
      setTl((t) => ({ ...t, audio: t.audio.map((x) => (x.id === p.id ? { ...x, asset_id: a.id, placeholder: null, in_s: 0, out_s: null } : x)) }));
    } else if (p.what === "captions") {
      setTl((t) => ({ ...t, captions: { asset_id: a.id, placeholder: null, label: "", mode: "burn", offset_s: 0, language: "und" } }));
      setSel({ type: "captions" });
    }
  };

  const pickKinds: AssetKind[] =
    pick?.what === "audio" || pick?.what === "replace-audio" ? ["audio", "video"] : pick?.what === "captions" ? ["document", "file"] : ["video", "image"];

  const selClipIndex = sel?.type === "clip" ? tl.clips.findIndex((c) => c.id === sel.id) : -1;
  const selAudioIndex = sel?.type === "audio" ? tl.audio.findIndex((a) => a.id === sel.id) : -1;
  const selOvIndex = sel?.type === "overlay" ? tl.overlays.findIndex((o) => o.id === sel.id) : -1;
  const presetInfo = presets?.presets.find((p) => p.key === preset);
  const width = (viewLength + 2) * pxPerS;

  return (
    <div className="scroll-thin flex-1 overflow-y-auto">
      <div className="mx-auto w-full max-w-7xl space-y-4 px-4 py-4 sm:px-6">
        {/* header */}
        <div className="flex flex-wrap items-end gap-3">
          <div className="min-w-56 flex-1">
            <label className="label" htmlFor="vp-title">
              Project name
            </label>
            <input id="vp-title" className="input text-base font-semibold" maxLength={200} value={name} disabled={!writable} onChange={(e) => setName(e.target.value)} />
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs text-muted" aria-live="polite">
              {saving ? "Saving…" : dirty ? "Unsaved changes" : savedAt ? "All changes saved" : `Saved ${relativeTime(project.updated_at)}`}
            </span>
            {writable ? (
              <>
                <button type="button" className="btn btn-secondary btn-sm" onClick={() => setTplOpen(true)} disabled={tl.clips.length === 0}>
                  Save as template
                </button>
                <button type="button" className="btn btn-primary btn-sm" onClick={save} disabled={!dirty || saving} aria-keyshortcuts="Control+S Meta+S" aria-busy={saving}>
                  {saving ? <span className="spinner" aria-hidden="true" /> : null}
                  Save
                </button>
              </>
            ) : null}
          </div>
        </div>
        {!writable ? <Alert kind="info">You are a viewer in this workspace: the project is read-only.</Alert> : null}
        {saveError ? (
          <Alert
            kind="danger"
            action={
              conflict ? (
                <button type="button" className="btn btn-secondary btn-sm" onClick={reload}>
                  Load their version
                </button>
              ) : undefined
            }
          >
            {saveError}
            {conflict ? " Loading their version discards your unsaved changes." : ""}
          </Alert>
        ) : null}
        {project.problems.length > 0 && !dirty ? (
          <Alert kind="warning" title="Before this can be rendered">
            <ul className="list-disc pl-5">
              {project.problems.map((p) => (
                <li key={p}>{p}</li>
              ))}
            </ul>
          </Alert>
        ) : null}

        {/* tracks */}
        <section className="card p-3" aria-labelledby="tracks-title">
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
            <h2 id="tracks-title" className="text-sm font-semibold">
              Timeline <span className="font-normal text-muted">· about {fmtTime(total)}{presetInfo?.max_seconds ? ` of ${presetInfo.max_seconds} s allowed` : ""}</span>
            </h2>
            <div className="flex flex-wrap items-center gap-1.5">
              {writable ? (
                <>
                  <button type="button" className="btn btn-secondary btn-sm" onClick={() => setPick({ what: "clip" })} disabled={tl.clips.length >= (presets?.limits.clips ?? 60)}>
                    <IconPlus size={14} /> Clip
                  </button>
                  <button type="button" className="btn btn-secondary btn-sm" onClick={() => setPick({ what: "audio" })} disabled={tl.audio.length >= (presets?.limits.audio ?? 8)}>
                    <IconPlus size={14} /> Audio
                  </button>
                  <button
                    type="button"
                    className="btn btn-secondary btn-sm"
                    disabled={tl.overlays.length >= (presets?.limits.overlays ?? 30)}
                    onClick={() => {
                      const o = newOverlay(selClipIndex >= 0 ? starts[selClipIndex] : 0);
                      setTl((t) => ({ ...t, overlays: [...t.overlays, o] }));
                      setSel({ type: "overlay", id: o.id });
                    }}
                  >
                    <IconPlus size={14} /> Text
                  </button>
                  <button type="button" className="btn btn-secondary btn-sm" onClick={() => (tl.captions ? setSel({ type: "captions" }) : setPick({ what: "captions" }))}>
                    {tl.captions ? "Captions" : <><IconPlus size={14} /> Captions</>}
                  </button>
                </>
              ) : null}
              <span className="ml-2 inline-flex items-center gap-1" role="group" aria-label="Zoom">
                <button type="button" className="btn btn-ghost btn-sm" onClick={() => setPxPerS((z) => Math.max(5, z / 1.5))} aria-label="Zoom out">
                  −
                </button>
                <button type="button" className="btn btn-ghost btn-sm" onClick={() => setPxPerS((z) => Math.min(200, z * 1.5))} aria-label="Zoom in">
                  +
                </button>
              </span>
            </div>
          </div>
          <p id="track-help" className="sr-only">
            Arrow keys select the previous or next clip. Alt plus arrow keys move the clip. Left and right bracket move the in point, comma and period move the
            out point or an image&apos;s duration, by a tenth of a second, or one second with Shift. Delete removes the clip.
          </p>
          <div className="sr-only" aria-live="polite">
            {announce}
          </div>
          {tl.clips.length === 0 && tl.audio.length === 0 ? (
            <EmptyState icon={<IconVideo size={22} />} title="The timeline is empty" className="py-8">
              {writable ? "Add video or image clips; they play one after another." : "Nothing has been added yet."}
            </EmptyState>
          ) : (
            <div className="scroll-thin overflow-x-auto pb-2">
              <div className="flex" style={{ minWidth: width + 96 }}>
                <div className="w-24 shrink-0" />
                <Ruler length={viewLength} pxPerS={pxPerS} />
              </div>
              {/* video track */}
              <div className="mt-1 flex items-stretch">
                <TrackLabel>
                  <IconVideo size={13} /> Video
                </TrackLabel>
                <ol className="relative flex h-16 items-stretch" style={{ width }} aria-label="Video track" aria-describedby="track-help">
                  {tl.clips.map((c, i) => {
                    const a = c.asset_id ? assets[c.asset_id] : undefined;
                    const kind = a?.kind;
                    const len = lengths[i];
                    const b = bounds(c);
                    const selected = sel?.type === "clip" && sel.id === c.id;
                    const overlap = i > 0 ? starts[i - 1] + lengths[i - 1] - starts[i] : 0;
                    return (
                      <li
                        key={c.id}
                        className={`relative shrink-0 ${dropIndex === i && dragIndex !== null && dragIndex !== i ? "border-l-2 border-accent" : ""}`}
                        style={{ width: Math.max(28, len * pxPerS), marginLeft: overlap > 0 ? -overlap * pxPerS : 0 }}
                        onDragOver={(e) => {
                          if (dragIndex === null) return;
                          e.preventDefault();
                          setDropIndex(i);
                        }}
                        onDrop={(e) => {
                          e.preventDefault();
                          if (dragIndex !== null) moveClip(dragIndex, i);
                          setDragIndex(null);
                          setDropIndex(null);
                        }}
                      >
                        <TrimHandle
                          side="left"
                          label={`Clip ${i + 1} in point`}
                          value={c.in_s}
                          min={0}
                          max={b.inMax}
                          disabled={!writable || kind === "image" || !selected}
                          onChange={(v) => setIn(c, v)}
                          onDrag={(e) => {
                            const start = c.in_s;
                            dragSeconds(e, pxPerS, (dt) => setIn(c, start + dt));
                          }}
                        />
                        <button
                          type="button"
                          ref={(el) => {
                            if (el) clipRefs.current.set(c.id, el);
                            else clipRefs.current.delete(c.id);
                          }}
                          draggable={writable}
                          onDragStart={(e) => {
                            setDragIndex(i);
                            e.dataTransfer.effectAllowed = "move";
                            e.dataTransfer.setData("text/plain", c.id);
                          }}
                          onDragEnd={() => {
                            setDragIndex(null);
                            setDropIndex(null);
                          }}
                          onClick={() => setSel({ type: "clip", id: c.id })}
                          onKeyDown={(e) => onClipKey(e, c, i)}
                          aria-pressed={selected}
                          aria-label={`Clip ${i + 1} of ${tl.clips.length}: ${c.label || a?.name || c.placeholder || (c.asset_id && a === undefined ? "loading" : "missing file")}, ${len.toFixed(1)} seconds${i > 0 && c.transition.type === "crossfade" ? ", crossfade in" : ""}`}
                          aria-describedby="track-help"
                          className={`flex h-full w-full items-center gap-1.5 overflow-hidden rounded-md border px-2 text-left text-xs ${
                            selected ? "border-accent bg-accent-soft text-accent-soft-fg ring-2 ring-accent" : "border-border bg-surface-2 hover:bg-surface-3"
                          } ${!c.asset_id || a === null ? "border-dashed border-warning" : ""} ${dragIndex === i ? "opacity-50" : ""}`}
                        >
                          {len * pxPerS > 70 ? <AssetThumb asset={a} className="h-10 w-12" /> : null}
                          <span className="min-w-0">
                            <span className="block truncate font-medium">{c.label || a?.name || (c.placeholder ? `{${c.placeholder}}` : "missing")}</span>
                            <span className="block text-[0.65rem] text-muted">
                              {i > 0 && c.transition.type === "crossfade" ? "✕fade · " : ""}
                              {len.toFixed(1)} s
                            </span>
                          </span>
                        </button>
                        <TrimHandle
                          side="right"
                          label={kind === "image" ? `Clip ${i + 1} duration` : `Clip ${i + 1} out point`}
                          value={kind === "image" ? c.duration_s || 4 : b.outNow}
                          min={kind === "image" ? MIN_CLIP : b.outMin}
                          max={kind === "image" ? 600 : b.outMax}
                          disabled={!writable || !selected}
                          onChange={(v) => setOut(c, v)}
                          onDrag={(e) => {
                            const start = kind === "image" ? c.duration_s || 4 : b.outNow;
                            dragSeconds(e, pxPerS, (dt) => setOut(c, start + dt));
                          }}
                        />
                      </li>
                    );
                  })}
                </ol>
              </div>
              {/* audio tracks */}
              {tl.audio.map((tr, i) => {
                const a = tr.asset_id ? assets[tr.asset_id] : undefined;
                const src = tr.asset_id ? durations[tr.asset_id] ?? null : null;
                const len = tr.loop ? Math.max(1, total - tr.start_s) : Math.max(0.5, (tr.out_s ?? src ?? tr.in_s + 5) - tr.in_s);
                const selected = sel?.type === "audio" && sel.id === tr.id;
                return (
                  <div key={tr.id} className="mt-1 flex items-stretch">
                    <TrackLabel>
                      <IconMusic size={13} /> {tr.role === "voiceover" ? "Voice" : tr.role === "music" ? "Music" : "SFX"}
                    </TrackLabel>
                    <div className="relative h-9" style={{ width }}>
                      <button
                        type="button"
                        className={`absolute inset-y-0 flex items-center overflow-hidden rounded-md border px-2 text-left text-xs ${
                          selected ? "border-accent bg-accent-soft text-accent-soft-fg ring-2 ring-accent" : "border-border bg-surface-2 hover:bg-surface-3"
                        } ${!tr.asset_id ? "border-dashed border-warning" : ""} ${writable ? "cursor-grab" : ""}`}
                        style={{ left: tr.start_s * pxPerS, width: Math.max(28, len * pxPerS) }}
                        aria-pressed={selected}
                        aria-label={`Audio ${i + 1}: ${tr.label || a?.name || tr.placeholder || (tr.asset_id && a === undefined ? "loading" : "missing file")}, starts at ${tr.start_s.toFixed(1)} seconds. Alt plus arrow keys move it.`}
                        onClick={() => setSel({ type: "audio", id: tr.id })}
                        onPointerDown={(e) => {
                          if (!writable) return;
                          setSel({ type: "audio", id: tr.id });
                          const start = tr.start_s;
                          dragSeconds(e, pxPerS, (dt) =>
                            setTl((t) => ({ ...t, audio: t.audio.map((x) => (x.id === tr.id ? { ...x, start_s: round(clamp(start + dt, 0, 21600), 0.1) } : x)) })),
                          );
                        }}
                        onKeyDown={(e) => {
                          if (!writable || !e.altKey || (e.key !== "ArrowLeft" && e.key !== "ArrowRight")) return;
                          e.preventDefault();
                          const d = (e.shiftKey ? 1 : 0.1) * (e.key === "ArrowLeft" ? -1 : 1);
                          const n = round(clamp(tr.start_s + d, 0, 21600), 0.1);
                          setTl((t) => ({ ...t, audio: t.audio.map((x) => (x.id === tr.id ? { ...x, start_s: n } : x)) }));
                          setAnnounce(`Starts at ${n.toFixed(1)} seconds.`);
                        }}
                      >
                        <span className="truncate">
                          {tr.label || a?.name || (tr.placeholder ? `{${tr.placeholder}}` : "missing")}
                          {tr.loop ? " ↻" : ""}
                        </span>
                      </button>
                    </div>
                  </div>
                );
              })}
              {/* overlays */}
              {tl.overlays.length > 0 ? (
                <div className="mt-1 flex items-stretch">
                  <TrackLabel>Text</TrackLabel>
                  <div className="relative" style={{ width, height: `${Math.min(4, tl.overlays.length) * 1.6 + 0.2}rem` }}>
                    {tl.overlays.map((o, i) => {
                      const selected = sel?.type === "overlay" && sel.id === o.id;
                      return (
                        <button
                          key={o.id}
                          type="button"
                          className={`absolute flex h-6 items-center overflow-hidden rounded border px-1.5 text-left text-[0.7rem] ${
                            selected ? "border-accent bg-accent-soft text-accent-soft-fg ring-2 ring-accent" : "border-border bg-surface-2 hover:bg-surface-3"
                          }`}
                          style={{ left: o.start_s * pxPerS, width: Math.max(24, (o.end_s - o.start_s) * pxPerS), top: `${(i % 4) * 1.6}rem` }}
                          aria-pressed={selected}
                          aria-label={`Text ${i + 1}: ${o.text}, ${o.start_s.toFixed(1)} to ${o.end_s.toFixed(1)} seconds`}
                          onClick={() => setSel({ type: "overlay", id: o.id })}
                        >
                          <span className="truncate">{o.text}</span>
                        </button>
                      );
                    })}
                  </div>
                </div>
              ) : null}
              {tl.captions ? (
                <div className="mt-1 flex items-stretch">
                  <TrackLabel>Captions</TrackLabel>
                  <div className="relative h-7" style={{ width }}>
                    <button
                      type="button"
                      className={`absolute inset-y-0 left-0 flex items-center gap-1.5 rounded border px-2 text-xs ${
                        sel?.type === "captions" ? "border-accent bg-accent-soft text-accent-soft-fg ring-2 ring-accent" : "border-border bg-surface-2 hover:bg-surface-3"
                      }`}
                      style={{ width: Math.max(80, total * pxPerS) }}
                      aria-pressed={sel?.type === "captions"}
                      onClick={() => setSel({ type: "captions" })}
                    >
                      <IconFile size={12} />
                      <span className="truncate">
                        {(tl.captions.asset_id && assets[tl.captions.asset_id]?.name) || (tl.captions.placeholder ? `{${tl.captions.placeholder}}` : "Captions")} ·{" "}
                        {tl.captions.mode === "burn" ? "burned in" : "subtitle track"}
                      </span>
                    </button>
                  </div>
                </div>
              ) : null}
            </div>
          )}
        </section>

        {/* inspector + settings + render */}
        <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_22rem]">
          <section className="card p-4" aria-label="Selected item">
            {selClipIndex >= 0 ? (
              <ClipInspector
                clip={tl.clips[selClipIndex]}
                index={selClipIndex}
                count={tl.clips.length}
                asset={tl.clips[selClipIndex].asset_id ? assets[tl.clips[selClipIndex].asset_id!] : undefined}
                sourceS={tl.clips[selClipIndex].asset_id ? durations[tl.clips[selClipIndex].asset_id!] : null}
                writable={writable}
                onChange={(p) => updateClip(tl.clips[selClipIndex].id, p)}
                onRemove={() => removeClip(tl.clips[selClipIndex].id)}
                onMove={(d) => moveClip(selClipIndex, selClipIndex + d)}
                onReplace={() => setPick({ what: "replace-clip", id: tl.clips[selClipIndex].id })}
              />
            ) : selAudioIndex >= 0 ? (
              <AudioInspector
                track={tl.audio[selAudioIndex]}
                index={selAudioIndex}
                asset={tl.audio[selAudioIndex].asset_id ? assets[tl.audio[selAudioIndex].asset_id!] : undefined}
                sourceS={tl.audio[selAudioIndex].asset_id ? durations[tl.audio[selAudioIndex].asset_id!] : null}
                writable={writable}
                onChange={(p) => setTl((t) => ({ ...t, audio: t.audio.map((x, k) => (k === selAudioIndex ? { ...x, ...p } : x)) }))}
                onRemove={() => {
                  setTl((t) => ({ ...t, audio: t.audio.filter((_, k) => k !== selAudioIndex) }));
                  setSel(null);
                }}
                onReplace={() => setPick({ what: "replace-audio", id: tl.audio[selAudioIndex].id })}
              />
            ) : selOvIndex >= 0 ? (
              <OverlayInspector
                ov={tl.overlays[selOvIndex]}
                index={selOvIndex}
                writable={writable}
                onChange={(p) => setTl((t) => ({ ...t, overlays: t.overlays.map((x, k) => (k === selOvIndex ? { ...x, ...p } : x)) }))}
                onRemove={() => {
                  setTl((t) => ({ ...t, overlays: t.overlays.filter((_, k) => k !== selOvIndex) }));
                  setSel(null);
                }}
              />
            ) : sel?.type === "captions" && tl.captions ? (
              <CaptionsInspector tl={tl} wsId={ws.id} writable={writable} setTl={setTl} />
            ) : (
              <p className="py-8 text-center text-sm text-muted">Select a clip, audio track, text or the captions on the timeline to edit it here.</p>
            )}
          </section>

          <div className="space-y-4">
            <section className="card space-y-3 p-4" aria-labelledby="settings-title">
              <h2 id="settings-title" className="text-base font-semibold">
                Project
              </h2>
              <SelectInput id="vp-preset" label="Format" value={preset} disabled={!writable} onChange={setPreset} options={(presets?.presets ?? []).map((p) => ({ value: p.key, label: p.label }))} />
              <div>
                <label className="label" htmlFor="vp-kit">
                  Brand kit
                </label>
                <select id="vp-kit" className="select" value={kitId ?? ""} disabled={!writable} onChange={(e) => setKitId(e.target.value || null)}>
                  <option value="">No brand</option>
                  {kits.map((k) => (
                    <option key={k.id} value={k.id}>
                      {k.name}
                      {k.is_default ? " (default)" : ""}
                    </option>
                  ))}
                </select>
                <p className="hint">
                  <Link href={`/w/${ws.id}/settings/brand`}>Manage brand kits</Link>
                </p>
              </div>
              {kitId ? (
                <fieldset className="grid grid-cols-2 gap-1.5">
                  <legend className="mb-1 text-sm font-medium">Apply from the kit</legend>
                  {(["watermark", "intro", "outro", "caption_style", "fonts"] as const).map((k) => (
                    <Toggle key={k} checked={tl.brand[k]} disabled={!writable} onChange={(v) => setTl((t) => ({ ...t, brand: { ...t.brand, [k]: v } }))} label={label(k)} />
                  ))}
                </fieldset>
              ) : null}
              <SelectInput id="vp-fit" label="Fit pictures to the frame" value={tl.fit} disabled={!writable} onChange={(v) => setTl((t) => ({ ...t, fit: v }))} options={FIT_OPTIONS} />
              <div className="grid grid-cols-2 gap-3">
                <SelectInput
                  id="vp-fps"
                  label="Frame rate"
                  value={String(tl.fps) as "24" | "25" | "30"}
                  disabled={!writable}
                  onChange={(v) => setTl((t) => ({ ...t, fps: Number(v) as 24 | 25 | 30 }))}
                  options={[
                    { value: "24", label: "24 fps" },
                    { value: "25", label: "25 fps" },
                    { value: "30", label: "30 fps" },
                  ]}
                />
                <ColorInput id="vp-bg" label="Bars colour" value={tl.background} disabled={!writable} onChange={(v) => v && setTl((t) => ({ ...t, background: v }))} />
              </div>
            </section>
            <RenderPanel project={project} presets={presets} writable={writable} dirty={dirty} saveFirst={save} estLength={total} />
          </div>
        </div>
      </div>
      <AssetPicker
        open={pick !== null}
        onClose={() => setPick(null)}
        wsId={ws.id}
        kinds={pickKinds}
        writable={writable}
        title={pick?.what === "captions" ? "Choose a subtitle file" : pick?.what?.includes("audio") ? "Choose audio" : "Choose a video or image"}
        onPick={onPick}
      />
      <SaveTemplateDialog open={tplOpen} onClose={() => setTplOpen(false)} ws={ws} project={project} timeline={tl} />
    </div>
  );
}

function EditorLoader({ ws, projectId }: { ws: Workspace; projectId: string }) {
  const [project, setProject] = useState<VideoProject | null>(null);
  const [presets, setPresets] = useState<PresetsInfo | null>(null);
  const [kits, setKits] = useState<BrandKit[]>([]);
  const [error, setError] = useState<{ status: number; message: string } | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const [p, pr, k] = await Promise.all([
        api<VideoProject>(`/video-projects/${projectId}`),
        api<PresetsInfo>("/creative/presets"),
        api<BrandKit[]>(`/workspaces/${ws.id}/brand-kits`),
      ]);
      if (p.workspace_id !== ws.id) throw new ApiError("Video project not found", 404);
      setProject(p);
      setPresets(pr);
      setKits(k);
    } catch (e) {
      setError({ status: e instanceof ApiError ? e.status : 0, message: errorMessage(e) });
    }
  }, [projectId, ws.id]);

  useEffect(() => {
    load();
  }, [load]);

  if (error?.status === 404) {
    return (
      <EmptyState
        className="flex-1"
        icon={<IconVideo size={22} />}
        title="Project not found"
        action={
          <Link href={`/w/${ws.id}/studio/video`} className="btn btn-primary">
            All video projects
          </Link>
        }
      >
        It may have been deleted.
      </EmptyState>
    );
  }
  if (error) return <ErrorState className="flex-1" message={error.message} onRetry={load} />;
  if (!project) return <LoadingState className="flex-1" label="Loading project…" />;
  return <Editor ws={ws} initial={project} presets={presets} kits={kits} />;
}

export function VideoEditorPage({ workspaceId, projectId }: { workspaceId: string; projectId: string }) {
  const ws = useRouteWorkspace(workspaceId);
  return (
    <>
      <TopBar title={ws ? `${ws.name} · Video editor` : "Video editor"}>
        <Link href={`/w/${workspaceId}/studio/video`} className="btn btn-ghost btn-sm">
          <IconArrowLeft size={15} /> <span className="hidden sm:inline">All projects</span>
        </Link>
      </TopBar>
      {ws ? (
        <EditorLoader key={`${ws.id}:${projectId}`} ws={ws} projectId={projectId} />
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

