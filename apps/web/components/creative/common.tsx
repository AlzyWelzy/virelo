// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { api, errorMessage } from "@/lib/api";
import { formatBytes } from "@/lib/format";
import { isAbort, uploadFile } from "@/lib/uploads";
import type { Asset, AssetKind } from "@/lib/types";
import { IconFile, IconImage, IconMusic, IconSearch, IconUpload, IconVideo, IconX } from "../icons";
import { Alert, Dialog, EmptyState, ErrorState, LoadingState, ProgressBar } from "../ui";
import type { AudioTrack, Clip, TextOverlay, Timeline } from "./types";

/* ------------------------------------------------------------------ time and ids */

export const IMAGE_DEFAULT_S = 4;

export function newId(): string {
  const a = new Uint8Array(5);
  crypto.getRandomValues(a);
  return Array.from(a, (b) => b.toString(16).padStart(2, "0")).join("");
}

/** 75.4 -> "1:15.4" */
export function fmtTime(s: number | null | undefined): string {
  if (s === null || s === undefined || !Number.isFinite(s)) return "–";
  const m = Math.floor(s / 60);
  const rest = s - m * 60;
  return `${m}:${rest.toFixed(1).padStart(4, "0")}`;
}

export const round = (n: number, step = 0.01) => Math.round(n / step) * step;

export function emptyTimeline(): Timeline {
  return {
    version: 1,
    clips: [],
    audio: [],
    overlays: [],
    captions: null,
    fps: 30,
    fit: "smart",
    background: "#000000",
    brand: { watermark: true, intro: true, outro: true, caption_style: true, fonts: true },
  };
}

export function newClip(asset: Asset): Clip {
  return {
    id: newId(),
    asset_id: asset.id,
    placeholder: null,
    label: "",
    in_s: 0,
    out_s: null,
    duration_s: asset.kind === "image" ? IMAGE_DEFAULT_S : null,
    transition: { type: "cut", duration_s: 0.5 },
    fit: null,
    focus_x: 0.5,
    focus_y: 0.5,
    volume: 1,
    mute: false,
  };
}

export function newAudio(asset: Asset, start: number): AudioTrack {
  return {
    id: newId(),
    asset_id: asset.id,
    placeholder: null,
    label: "",
    role: "voiceover",
    start_s: round(start, 0.1),
    in_s: 0,
    out_s: null,
    volume: 1,
    fade_in_s: 0,
    fade_out_s: 0,
    loop: false,
    duck: true,
  };
}

export function newOverlay(start: number): TextOverlay {
  return {
    id: newId(),
    text: "Your text",
    start_s: round(start, 0.1),
    end_s: round(start + 3, 0.1),
    position: "bottom",
    size: "m",
    color: null,
    background: false,
    background_color: null,
    font: "heading",
  };
}

/**
 * How long a clip plays, as the renderer computes it (backend creative/render.py `_segment`). Video clips need the
 * source length; until it is known (null), the in/out points or a 5 s guess stand in.
 */
export function clipLength(c: Clip, kind: AssetKind | undefined, sourceS: number | null | undefined): number {
  if (kind === "image") return c.duration_s || IMAGE_DEFAULT_S;
  const end = Math.min(c.out_s ?? sourceS ?? c.in_s + 5, sourceS ?? Infinity);
  let d = Math.max(0, end - c.in_s);
  if (c.duration_s) d = Math.min(d, c.duration_s);
  return d;
}

/** Length of the main content: clips minus crossfade overlaps (each overlap is at most half the shorter clip). */
export function timelineLength(lengths: number[], clips: Clip[]): number {
  let total = 0;
  lengths.forEach((d, i) => {
    total += d;
    if (i > 0 && clips[i].transition.type === "crossfade") {
      total -= Math.min(clips[i].transition.duration_s, d / 2, lengths[i - 1] / 2);
    }
  });
  return Math.max(0, total);
}

/* ------------------------------------------------------------------ assets */

/** Assets by id, fetched on demand. Missing or other-workspace ids map to null. */
export function useAssetMap(ids: string[]): Record<string, Asset | null> {
  const [map, setMap] = useState<Record<string, Asset | null>>({});
  const asked = useRef(new Set<string>());
  const key = Array.from(new Set(ids.filter(Boolean))).sort().join(",");
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  useEffect(() => {
    const missing = key ? key.split(",").filter((id) => !asked.current.has(id)) : [];
    if (missing.length === 0) return;
    missing.forEach((id) => asked.current.add(id));
    // Keep every answer even if the list changed meanwhile: a later run skips ids already asked for, so dropping
    // an answer here would leave that file unloaded ("missing file") until the list changed again.
    Promise.all(missing.map((id) => api<Asset>(`/assets/${id}`).then((a) => [id, a] as const, () => [id, null] as const))).then((rows) => {
      if (mounted.current) setMap((m) => ({ ...m, ...Object.fromEntries(rows) }));
    });
  }, [key]);
  return map;
}

/** Media lengths (seconds) of video and audio assets, read by the browser from the file's metadata. */
export function useMediaDurations(assets: (Asset | null | undefined)[]): Record<string, number | null> {
  const [d, setD] = useState<Record<string, number | null>>({});
  const started = useRef(new Set<string>());
  // Elements still reading metadata. They are released only on unmount: releasing them when the list changes
  // would lose the length of a file that had not loaded yet (it is never asked for again).
  const pending = useRef(new Map<string, HTMLMediaElement>());
  const list = assets.filter((a): a is Asset => !!a && (a.kind === "video" || a.kind === "audio"));
  const key = list.map((a) => a.id).sort().join(",");
  useEffect(
    () => () => {
      for (const [id, el] of pending.current) {
        started.current.delete(id); // asked again if this component mounts again (React's development mode)
        el.onloadedmetadata = null;
        el.onerror = null;
        el.removeAttribute("src");
        el.load();
      }
      pending.current.clear();
    },
    [],
  );
  useEffect(() => {
    for (const a of list) {
      if (started.current.has(a.id)) continue;
      started.current.add(a.id);
      const fromMeta = Number((a.meta as { duration_s?: unknown } | null)?.duration_s);
      if (Number.isFinite(fromMeta) && fromMeta > 0) {
        setD((m) => ({ ...m, [a.id]: fromMeta }));
        continue;
      }
      const el = document.createElement(a.kind === "audio" ? "audio" : "video");
      el.preload = "metadata";
      el.muted = true;
      const done = (v: number | null) => {
        pending.current.delete(a.id);
        setD((m) => ({ ...m, [a.id]: v }));
      };
      el.onloadedmetadata = () => done(Number.isFinite(el.duration) ? el.duration : null);
      el.onerror = () => done(null);
      el.src = a.url;
      pending.current.set(a.id, el);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
  return d;
}

export function KindIcon({ kind, size = 16 }: { kind: AssetKind | undefined; size?: number }) {
  if (kind === "video") return <IconVideo size={size} />;
  if (kind === "image") return <IconImage size={size} />;
  if (kind === "audio") return <IconMusic size={size} />;
  return <IconFile size={size} />;
}

const ACCEPT: Record<AssetKind, string> = {
  video: "video/*",
  image: "image/*",
  audio: "audio/*",
  document: ".srt,.vtt,text/plain,text/vtt",
  file: ".srt,.vtt",
};

/** Dialog that lists workspace files of the given kinds (newest first, searchable) and can upload a new one. */
export function AssetPicker({ open, onClose, wsId, kinds, title, onPick, writable = true }: {
  open: boolean;
  onClose: () => void;
  wsId: string;
  kinds: AssetKind[];
  title: ReactNode;
  onPick: (a: Asset) => void;
  writable?: boolean;
}) {
  const [q, setQ] = useState("");
  const [assets, setAssets] = useState<Asset[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [upload, setUpload] = useState<{ name: string; size: number; loaded: number } | null>(null);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const abort = useRef<AbortController | null>(null);
  const kindKey = kinds.join(",");

  const load = useCallback(async () => {
    setError(null);
    try {
      const qs = q.trim() ? `&q=${encodeURIComponent(q.trim())}` : "";
      const lists = await Promise.all(kindKey.split(",").map((k) => api<Asset[]>(`/workspaces/${wsId}/assets?kind=${k}&limit=100${qs}`)));
      setAssets(lists.flat().sort((a, b) => (b.created_at ?? "").localeCompare(a.created_at ?? "")));
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [wsId, kindKey, q]);

  useEffect(() => {
    if (!open) return;
    const t = setTimeout(load, q ? 250 : 0);
    return () => clearTimeout(t);
  }, [open, load, q]);

  useEffect(() => {
    if (!open) {
      abort.current?.abort();
      setQ("");
      setUpload(null);
      setUploadError(null);
    }
  }, [open]);

  const onFile = async (file: File | undefined) => {
    if (!file) return;
    setUploadError(null);
    const ctrl = new AbortController();
    abort.current = ctrl;
    setUpload({ name: file.name, size: file.size, loaded: 0 });
    try {
      const a = await uploadFile(wsId, file, { signal: ctrl.signal, onProgress: (loaded) => setUpload((u) => (u ? { ...u, loaded } : u)) });
      setUpload(null);
      if (!kinds.includes(a.kind)) {
        setUploadError(`"${a.name}" was saved to Files, but it is a ${a.kind} file and can't be used here.`);
        load();
        return;
      }
      onPick(a);
    } catch (e) {
      setUpload(null);
      if (!isAbort(e)) setUploadError(errorMessage(e));
    }
  };

  const accept = Array.from(new Set(kinds.map((k) => ACCEPT[k]))).join(",");

  return (
    <Dialog open={open} onClose={onClose} title={title} wide>
      <div className="space-y-3">
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative min-w-48 flex-1">
            <IconSearch size={15} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-muted" />
            <input
              className="input pl-9"
              type="search"
              placeholder="Search by name"
              aria-label="Search files by name"
              value={q}
              onChange={(e) => setQ(e.target.value)}
              autoFocus
            />
          </div>
          {writable ? (
            <label className="btn btn-secondary cursor-pointer">
              <IconUpload size={15} /> Upload
              <input type="file" className="sr-only" accept={accept} onChange={(e) => onFile(e.target.files?.[0])} disabled={!!upload} />
            </label>
          ) : null}
        </div>
        {upload ? (
          <div className="flex items-center gap-3">
            <ProgressBar value={upload.size ? upload.loaded / upload.size : null} label={`Uploading ${upload.name}`} className="flex-1" />
            <span className="text-xs text-muted">{formatBytes(upload.loaded)} / {formatBytes(upload.size)}</span>
            <button type="button" className="icon-btn" aria-label="Cancel upload" onClick={() => abort.current?.abort()}>
              <IconX size={15} />
            </button>
          </div>
        ) : null}
        {uploadError ? <Alert kind="danger">{uploadError}</Alert> : null}
        <div className="scroll-thin max-h-[55vh] overflow-y-auto">
          {error ? <ErrorState message={error} onRetry={load} /> : null}
          {!error && assets === null ? <LoadingState label="Loading files…" /> : null}
          {assets && assets.length === 0 ? (
            <EmptyState icon={<KindIcon kind={kinds[0]} size={22} />} title={q ? "No matching files" : "No suitable files yet"}>
              {writable ? "Upload one with the button above, or create one in Studio." : "Nothing here yet."}
            </EmptyState>
          ) : null}
          {assets && assets.length > 0 ? (
            <ul className="grid gap-2 pb-4 sm:grid-cols-2">
              {assets.map((a) => (
                <li key={a.id}>
                  <button
                    type="button"
                    className="flex w-full items-center gap-3 rounded-lg border border-border p-2 text-left hover:bg-surface-2 focus-visible:bg-surface-2"
                    onClick={() => onPick(a)}
                  >
                    <AssetThumb asset={a} />
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-sm font-medium" title={a.name}>
                        {a.name}
                      </span>
                      <span className="block text-xs text-muted">
                        {a.kind} · {formatBytes(a.size_bytes)}
                      </span>
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      </div>
    </Dialog>
  );
}

export function AssetThumb({ asset, className = "h-12 w-16" }: { asset: Asset | null | undefined; className?: string }) {
  if (asset?.kind === "image") {
    return <img src={asset.url} alt="" loading="lazy" className={`${className} shrink-0 rounded-md border border-border bg-surface-2 object-cover`} />;
  }
  if (asset?.kind === "video") {
    return <video src={`${asset.url}#t=0.5`} preload="metadata" muted className={`${className} shrink-0 rounded-md bg-black object-cover`} aria-hidden="true" />;
  }
  return (
    <span className={`${className} flex shrink-0 items-center justify-center rounded-md bg-surface-3 text-muted`}>
      <KindIcon kind={asset?.kind} />
    </span>
  );
}

/** A chosen file (or none) with Choose / Remove buttons and its own picker. */
export function AssetField({ id, label, wsId, kinds, value, onChange, writable, hint }: {
  id: string;
  label: string;
  wsId: string;
  kinds: AssetKind[];
  value: string | null;
  onChange: (asset: Asset | null) => void;
  writable: boolean;
  hint?: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const map = useAssetMap(value ? [value] : []);
  const asset = value ? map[value] : null;
  const missing = value !== null && map[value] === null;
  return (
    <div role="group" aria-labelledby={`${id}-label`}>
      <div id={`${id}-label`} className="label">
        {label}
      </div>
      <div className="flex items-center gap-3 rounded-lg border border-border p-2">
        <AssetThumb asset={asset} />
        <span className="min-w-0 flex-1 truncate text-sm">
          {value === null ? <span className="text-muted">None</span> : missing ? <span className="text-danger">File not found</span> : asset?.name ?? "Loading…"}
        </span>
        {writable ? (
          <span className="flex shrink-0 gap-1">
            <button type="button" className="btn btn-secondary btn-sm" onClick={() => setOpen(true)}>
              {value ? "Change" : "Choose"}
            </button>
            {value ? (
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => onChange(null)} aria-label={`Remove ${label.toLowerCase()}`}>
                <IconX size={14} />
              </button>
            ) : null}
          </span>
        ) : null}
      </div>
      {hint ? <p className="hint">{hint}</p> : null}
      <AssetPicker
        open={open}
        onClose={() => setOpen(false)}
        wsId={wsId}
        kinds={kinds}
        title={`Choose: ${label}`}
        writable={writable}
        onPick={(a) => {
          setOpen(false);
          onChange(a);
        }}
      />
    </div>
  );
}

/* ------------------------------------------------------------------ small inputs */

export function NumberInput({ id, label, value, onChange, min, max, step = 0.1, disabled, suffix, placeholder }: {
  id: string;
  label: string;
  value: number | null;
  onChange: (n: number | null) => void;
  min?: number;
  max?: number;
  step?: number;
  disabled?: boolean;
  suffix?: string;
  placeholder?: string;
}) {
  const [text, setText] = useState(value === null ? "" : String(value));
  useEffect(() => {
    setText((t) => (t !== "" && Number(t) === value ? t : value === null ? "" : String(value)));
  }, [value]);
  return (
    <div>
      <label className="label" htmlFor={id}>
        {label}
        {suffix ? <span className="font-normal text-muted"> ({suffix})</span> : null}
      </label>
      <input
        id={id}
        type="number"
        inputMode="decimal"
        className="input"
        value={text}
        min={min}
        max={max}
        step={step}
        disabled={disabled}
        placeholder={placeholder}
        onChange={(e) => {
          setText(e.target.value);
          if (e.target.value === "") return onChange(null);
          const n = e.target.valueAsNumber;
          if (Number.isFinite(n)) onChange(Math.min(max ?? Infinity, Math.max(min ?? -Infinity, n)));
        }}
      />
    </div>
  );
}

export function ColorInput({ id, label, value, onChange, disabled, allowEmpty = false }: {
  id: string;
  label: string;
  value: string | null;
  onChange: (v: string | null) => void;
  disabled?: boolean;
  allowEmpty?: boolean;
}) {
  const [text, setText] = useState(value ?? "");
  useEffect(() => setText(value ?? ""), [value]);
  return (
    <div>
      <label className="label" htmlFor={id}>
        {label}
      </label>
      <div className="flex items-center gap-2">
        <input
          type="color"
          aria-label={`${label}: colour picker`}
          className="h-9 w-10 shrink-0 cursor-pointer rounded-md border border-border bg-transparent p-0.5"
          value={/^#[0-9a-fA-F]{6}$/.test(value ?? "") ? (value as string) : "#ffffff"}
          disabled={disabled}
          onChange={(e) => onChange(e.target.value.toUpperCase())}
        />
        <input
          id={id}
          className="input font-mono"
          value={text}
          maxLength={7}
          placeholder={allowEmpty ? "Automatic" : "#RRGGBB"}
          disabled={disabled}
          onChange={(e) => {
            const v = e.target.value.trim();
            setText(v);
            if (v === "" && allowEmpty) onChange(null);
            else if (/^#[0-9a-fA-F]{6}$/.test(v)) onChange(v.toUpperCase());
          }}
        />
      </div>
    </div>
  );
}

export function Toggle({ label, checked, onChange, disabled, hint }: {
  label: ReactNode;
  checked: boolean;
  onChange: (v: boolean) => void;
  disabled?: boolean;
  hint?: ReactNode;
}) {
  return (
    <label className={`flex items-start gap-2 text-sm ${disabled ? "opacity-60" : "cursor-pointer"}`}>
      <input type="checkbox" className="mt-0.5 h-4 w-4 shrink-0 accent-[var(--accent)]" checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
      <span>
        {label}
        {hint ? <span className="block text-xs text-muted">{hint}</span> : null}
      </span>
    </label>
  );
}

export function SelectInput<T extends string>({ id, label, value, options, onChange, disabled }: {
  id: string;
  label: string;
  value: T;
  options: { value: T; label: string }[];
  onChange: (v: T) => void;
  disabled?: boolean;
}) {
  return (
    <div>
      <label className="label" htmlFor={id}>
        {label}
      </label>
      <select id={id} className="select" value={value} disabled={disabled} onChange={(e) => onChange(e.target.value as T)}>
        {options.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
          </option>
        ))}
      </select>
    </div>
  );
}
