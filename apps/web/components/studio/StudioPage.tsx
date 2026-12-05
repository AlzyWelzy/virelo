// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState, type FormEvent, type ReactNode } from "react";
import { api, errorMessage } from "@/lib/api";
import { useRouteWorkspace } from "@/lib/app-context";
import { useJobStream } from "@/lib/jobs";
import { canWrite, isActiveJob, type Asset, type AssetKind, type Job, type Workspace } from "@/lib/types";
import { TopBar } from "../AppShell";
import { downloadUrl } from "../files/FilesPage";
import { IconDownload, IconImage, IconMusic, IconRefresh, IconSparkle, IconVideo } from "../icons";
import { Alert, EmptyState, ErrorState, Field, LoadingState, PageHeader, ProgressBar, SubmitButton, Tabs } from "../ui";
import type { Engines, VoiceProfile } from "@/lib/voice";
import {
  DEFAULT_SPEECH,
  QwenFields,
  VoiceProfilesSection,
  qwenInput,
  qwenReady,
  useEngines,
  useVoiceProfiles,
  type SpeechOptions,
} from "./VoicePanel";

/* ------------------------------------------------------------------ types */

type Mode = "image" | "edit" | "upscale" | "video" | "speech" | "transcribe";

const MODES: { value: Mode; label: string; kind: string }[] = [
  { value: "image", label: "Image", kind: "image.generate" },
  { value: "edit", label: "Edit image", kind: "image.edit" },
  { value: "upscale", label: "Upscale", kind: "image.upscale" },
  { value: "video", label: "Video", kind: "video.generate" },
  { value: "speech", label: "Voice-over", kind: "speech.tts" },
  { value: "transcribe", label: "Transcribe", kind: "speech.transcribe" },
];

const KIND_LABELS: Record<string, string> = {
  "image.generate": "Image",
  "image.edit": "Image edit",
  "image.upscale": "Upscale",
  "video.generate": "Video",
  "speech.tts": "Voice-over",
  "speech.transcribe": "Transcript",
};

type KindInfo = { kind: string; available: boolean };
type Voice = { id: string; lang: string; lang_code: string; gender: string };

/* ------------------------------------------------------------------ small pieces */

function useAssets(wsId: string, kinds: AssetKind[], refreshKey: number): { assets: Asset[] | null; error: string | null } {
  const [assets, setAssets] = useState<Asset[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const key = kinds.join(",");
  useEffect(() => {
    let cancelled = false;
    setError(null);
    Promise.all(key.split(",").map((k) => api<Asset[]>(`/workspaces/${wsId}/assets?kind=${k}&limit=100`)))
      .then((lists) => {
        if (cancelled) return;
        const all = lists.flat().sort((a, b) => (b.created_at ?? "").localeCompare(a.created_at ?? ""));
        setAssets(all);
      })
      .catch((e) => !cancelled && setError(errorMessage(e)));
    return () => {
      cancelled = true;
    };
  }, [wsId, key, refreshKey]);
  return { assets, error };
}

function AssetSelect({ id, wsId, kinds, value, onChange, refreshKey, emptyHint }: {
  id: string;
  wsId: string;
  kinds: AssetKind[];
  value: string;
  onChange: (v: string) => void;
  refreshKey: number;
  emptyHint: ReactNode;
}) {
  const { assets, error } = useAssets(wsId, kinds, refreshKey);
  if (error) return <Alert kind="danger">{error}</Alert>;
  if (assets === null) return <LoadingState label="Loading files…" className="py-2" />;
  if (assets.length === 0) return <Alert kind="info">{emptyHint}</Alert>;
  const selected = assets.find((a) => a.id === value);
  return (
    <div className="space-y-2">
      <select id={id} className="input" value={value} onChange={(e) => onChange(e.target.value)} required>
        <option value="">Choose a file…</option>
        {assets.map((a) => (
          <option key={a.id} value={a.id}>
            {a.name}
          </option>
        ))}
      </select>
      {selected?.kind === "image" ? (
        <img src={selected.url} alt={selected.name} className="max-h-40 rounded-lg border border-border bg-surface-2 object-contain" />
      ) : null}
    </div>
  );
}

function NumberField({ id, label, value, onChange, min, max, step = 1, hint }: {
  id: string;
  label: string;
  value: number;
  onChange: (n: number) => void;
  min: number;
  max: number;
  step?: number;
  hint?: string;
}) {
  return (
    <Field label={label} htmlFor={id} hint={hint}>
      <input
        id={id}
        type="number"
        className="input"
        value={Number.isFinite(value) ? value : ""}
        min={min}
        max={max}
        step={step}
        onChange={(e) => onChange(e.target.valueAsNumber)}
      />
    </Field>
  );
}

function Segmented<T extends string>({ label, value, options, onChange }: {
  label: string;
  value: T;
  options: { value: T; label: string }[];
  onChange: (v: T) => void;
}) {
  return (
    <fieldset>
      <legend className="mb-1.5 text-sm font-medium">{label}</legend>
      <div className="flex flex-wrap gap-1.5">
        {options.map((o) => (
          <button
            key={o.value}
            type="button"
            aria-pressed={value === o.value}
            className={`btn btn-sm ${value === o.value ? "btn-primary" : "btn-secondary"}`}
            onClick={() => onChange(o.value)}
          >
            {o.label}
          </button>
        ))}
      </div>
    </fieldset>
  );
}

const SIZES = {
  square: { label: "Square", w: 1024, h: 1024 },
  landscape: { label: "Landscape", w: 1344, h: 768 },
  portrait: { label: "Portrait", w: 768, h: 1344 },
} as const;
type SizeKey = keyof typeof SIZES;

const optionalSeed = (s: string): number | undefined => {
  const n = Number.parseInt(s, 10);
  return Number.isFinite(n) && n >= 0 ? n : undefined;
};

/* ------------------------------------------------------------------ forms */

function StudioForm({ ws, mode, onSubmitted, refreshKey, engines, enginesError, profiles }: {
  ws: Workspace;
  mode: Mode;
  onSubmitted: (job: Job) => void;
  refreshKey: number;
  engines: Engines | null;
  enginesError: string | null;
  profiles: VoiceProfile[] | null;
}) {
  const [prompt, setPrompt] = useState("");
  const [negative, setNegative] = useState("");
  const [quality, setQuality] = useState<"fast" | "quality">("fast");
  const [size, setSize] = useState<SizeKey>("square");
  const [count, setCount] = useState(1);
  const [seed, setSeed] = useState("");
  const [source, setSource] = useState("");
  const [factor, setFactor] = useState<"2" | "4">("2");
  const [seconds, setSeconds] = useState(3);
  const [orientation, setOrientation] = useState<"landscape" | "portrait" | "square">("landscape");
  const [text, setText] = useState("");
  const [voice, setVoice] = useState("af_heart");
  const [speed, setSpeed] = useState(1);
  const [voices, setVoices] = useState<Voice[] | null>(null);
  const [voicesError, setVoicesError] = useState<string | null>(null);
  const [speech, setSpeech] = useState<SpeechOptions>(DEFAULT_SPEECH);
  const [asrEngine, setAsrEngine] = useState<"default" | "whisper" | "qwen3">("default");
  const asr = engines?.asr;
  const qwen = speech.engine === "qwen3";
  const textLimit = qwen ? (engines?.qwen3.max_text_chars ?? 2000) : 5000;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setError(null);
    setSource("");
  }, [mode]);

  useEffect(() => {
    if (mode !== "speech" || voices !== null) return;
    api<{ voices: Voice[] }>("/media/voices")
      .then((r) => setVoices(r.voices))
      .catch((e) => setVoicesError(errorMessage(e)));
  }, [mode, voices]);

  const build = (): { kind: string; input: Record<string, unknown> } | null => {
    const s = optionalSeed(seed);
    switch (mode) {
      case "image":
        return {
          kind: "image.generate",
          input: {
            prompt: prompt.trim(),
            model: quality,
            width: SIZES[size].w,
            height: SIZES[size].h,
            count,
            ...(quality === "quality" && negative.trim() ? { negative: negative.trim() } : {}),
            ...(s !== undefined ? { seed: s } : {}),
          },
        };
      case "edit":
        return { kind: "image.edit", input: { image_asset_id: source, prompt: prompt.trim(), ...(s !== undefined ? { seed: s } : {}) } };
      case "upscale":
        return { kind: "image.upscale", input: { image_asset_id: source, factor: Number(factor) } };
      case "video":
        return {
          kind: "video.generate",
          input: {
            prompt: prompt.trim(),
            seconds,
            orientation,
            ...(negative.trim() ? { negative: negative.trim() } : {}),
            ...(source ? { image_asset_id: source } : {}),
            ...(s !== undefined ? { seed: s } : {}),
          },
        };
      case "speech":
        return {
          kind: "speech.tts",
          input: qwen ? { text: text.trim(), ...qwenInput(speech) } : { text: text.trim(), voice, speed },
        };
      case "transcribe":
        return {
          kind: "speech.transcribe",
          input: { audio_asset_id: source, ...(asrEngine !== "default" && asr?.qwen3 ? { engine: asrEngine } : {}) },
        };
    }
  };

  const needsPrompt = mode === "image" || mode === "edit" || mode === "video";
  const needsSource = mode === "edit" || mode === "upscale" || mode === "transcribe";
  const ready = (!needsPrompt || prompt.trim().length > 0) && (!needsSource || source !== "") && (mode !== "speech" || (text.trim().length > 0 && text.length <= textLimit && qwenReady(speech)));

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const body = build();
    if (!body || !ready) return;
    setBusy(true);
    setError(null);
    try {
      const job = await api<Job>(`/workspaces/${ws.id}/jobs`, { body: { kind: body.kind, input: body.input } });
      onSubmitted(job);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <form onSubmit={submit} className="card flex flex-col gap-4 p-4" aria-label="Create">
      {error ? <Alert kind="danger">{error}</Alert> : null}

      {needsSource ? (
        <Field label={mode === "transcribe" ? "Audio or video file" : "Image"} htmlFor="studio-source">
          <AssetSelect
            id="studio-source"
            wsId={ws.id}
            kinds={mode === "transcribe" ? ["audio", "video"] : ["image"]}
            value={source}
            onChange={setSource}
            refreshKey={refreshKey}
            emptyHint={
              <>
                No {mode === "transcribe" ? "audio or video" : "images"} in this workspace yet. Upload one in{" "}
                <Link href={`/w/${ws.id}/files`}>Files</Link>
                {mode === "transcribe" ? "." : ", or create one on the Image tab."}
              </>
            }
          />
        </Field>
      ) : null}

      {mode === "transcribe" && asr?.qwen3 ? (
        <div>
          <Segmented
            label="Speech recognition"
            value={asrEngine}
            onChange={setAsrEngine}
            options={[
              { value: "default", label: `Default (${asr.default === "qwen3" ? "Qwen3-ASR" : "Whisper"})` },
              { value: "whisper", label: "Whisper" },
              { value: "qwen3", label: "Qwen3-ASR" },
            ]}
          />
          <p className="mt-1.5 text-xs text-muted">
            Qwen3-ASR is more accurate for many languages, Hindi and Chinese in particular, and a little slower.
            {asr.fallback ? " For a language it does not support, Whisper is used instead." : ""}
          </p>
        </div>
      ) : null}

      {needsPrompt ? (
        <Field
          label={mode === "edit" ? "What to change" : "Describe it"}
          htmlFor="studio-prompt"
          hint={
            mode === "edit"
              ? "For example: “make it a snowy winter evening” or “replace the cup with a glass of orange juice”."
              : "Subject, setting, style, lighting and composition. Put text that must appear in quotes."
          }
        >
          <textarea
            id="studio-prompt"
            className="textarea min-h-28"
            value={prompt}
            maxLength={4000}
            onChange={(e) => setPrompt(e.target.value)}
            placeholder={mode === "video" ? "A paper boat drifting down a rainy street, slow dolly shot, cinematic" : "A cozy reading nook by a rainy window, warm lamp light, watercolor"}
            required
          />
        </Field>
      ) : null}

      {mode === "image" ? (
        <>
          <Segmented
            label="Model"
            value={quality}
            onChange={setQuality}
            options={[
              { value: "fast", label: "Fast (FLUX.1 schnell)" },
              { value: "quality", label: "Quality + text (Qwen-Image)" },
            ]}
          />
          <Segmented label="Shape" value={size} onChange={setSize} options={(Object.keys(SIZES) as SizeKey[]).map((k) => ({ value: k, label: SIZES[k].label }))} />
          <div className="grid gap-4 sm:grid-cols-2">
            <NumberField id="studio-count" label="Variations" value={count} min={1} max={4} onChange={(n) => setCount(Math.max(1, Math.min(4, n || 1)))} />
            <Field label="Seed (optional)" htmlFor="studio-seed" hint="The same seed and prompt give the same picture.">
              <input id="studio-seed" className="input" inputMode="numeric" value={seed} onChange={(e) => setSeed(e.target.value.replace(/\D/g, ""))} />
            </Field>
          </div>
          {quality === "quality" ? (
            <Field label="Avoid (optional)" htmlFor="studio-negative">
              <input id="studio-negative" className="input" value={negative} maxLength={2000} onChange={(e) => setNegative(e.target.value)} placeholder="blurry, watermark" />
            </Field>
          ) : null}
        </>
      ) : null}

      {mode === "upscale" ? (
        <Segmented label="Factor" value={factor} onChange={setFactor} options={[{ value: "2", label: "2×" }, { value: "4", label: "4×" }]} />
      ) : null}

      {mode === "video" ? (
        <>
          <Field label="Start from an image (optional)" htmlFor="studio-video-image" hint="Animates the image instead of starting from nothing.">
            <AssetSelect
              id="studio-video-image"
              wsId={ws.id}
              kinds={["image"]}
              value={source}
              onChange={setSource}
              refreshKey={refreshKey}
              emptyHint="No images yet; the clip will be generated from the description alone."
            />
          </Field>
          <Segmented
            label="Shape"
            value={orientation}
            onChange={setOrientation}
            options={[
              { value: "landscape", label: "Landscape" },
              { value: "portrait", label: "Portrait" },
              { value: "square", label: "Square" },
            ]}
          />
          <NumberField id="studio-seconds" label="Length (seconds)" value={seconds} min={0.5} max={5} step={0.5} onChange={(n) => setSeconds(Math.max(0.5, Math.min(5, n || 3)))} hint="Rendering takes a few minutes; a 2-second clip takes about 3 minutes." />
        </>
      ) : null}

      {mode === "speech" ? (
        <>
          <Segmented
            label="Engine"
            value={speech.engine}
            onChange={(engine) => setSpeech({ ...speech, engine })}
            options={[
              { value: "kokoro", label: "Kokoro (fast)" },
              { value: "qwen3", label: "Qwen3-TTS (expressive)" },
            ]}
          />
          <Field label="Text" htmlFor="studio-text" hint={`${text.length} / ${textLimit} characters`} error={text.length > textLimit ? `Qwen3-TTS takes at most ${textLimit} characters.` : undefined}>
            <textarea id="studio-text" className="textarea min-h-36" value={text} maxLength={5000} onChange={(e) => setText(e.target.value)} required />
          </Field>
          {qwen ? (
            <QwenFields value={speech} onChange={setSpeech} engines={engines} enginesError={enginesError} profiles={profiles} />
          ) : (
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Voice" htmlFor="studio-voice">
              {voicesError ? (
                <Alert kind="warning">{voicesError}</Alert>
              ) : (
                <select id="studio-voice" className="input" value={voice} onChange={(e) => setVoice(e.target.value)} disabled={voices === null}>
                  {(voices ?? [{ id: "af_heart", lang: "English (US)", lang_code: "a", gender: "female" }]).map((v) => (
                    <option key={v.id} value={v.id}>
                      {v.id.split("_")[1]?.replace(/^\w/, (c) => c.toUpperCase()) ?? v.id} · {v.lang} · {v.gender}
                    </option>
                  ))}
                </select>
              )}
            </Field>
            <NumberField id="studio-speed" label="Speed" value={speed} min={0.5} max={2} step={0.1} onChange={(n) => setSpeed(Math.max(0.5, Math.min(2, n || 1)))} />
          </div>
          )}
        </>
      ) : null}

      {mode === "video" || mode === "edit" ? (
        <Field label="Seed (optional)" htmlFor="studio-seed2">
          <input id="studio-seed2" className="input" inputMode="numeric" value={seed} onChange={(e) => setSeed(e.target.value.replace(/\D/g, ""))} />
        </Field>
      ) : null}

      <div className="flex justify-end">
        <SubmitButton busy={busy} disabled={!ready} busyLabel="Starting…">
          {mode === "transcribe" ? "Transcribe" : mode === "upscale" ? "Upscale" : "Create"}
        </SubmitButton>
      </div>
    </form>
  );
}

/* ------------------------------------------------------------------ results */

function OutputPreview({ asset }: { asset: Asset }) {
  return (
    <figure className="space-y-1.5">
      {asset.kind === "image" ? (
        <a href={asset.url} target="_blank" rel="noreferrer">
          <img src={asset.url} alt={asset.name} loading="lazy" className="max-h-72 w-full rounded-lg border border-border bg-surface-2 object-contain" />
        </a>
      ) : asset.kind === "video" ? (
        <video controls preload="metadata" src={asset.url} className="max-h-72 w-full rounded-lg bg-black" />
      ) : asset.kind === "audio" ? (
        <audio controls preload="metadata" src={asset.url} className="w-full" />
      ) : null}
      <figcaption className="flex items-center justify-between gap-2 text-xs text-muted">
        <span className="truncate" title={asset.name}>
          {asset.name}
        </span>
        <a className="btn btn-ghost btn-sm shrink-0" href={downloadUrl(asset)} download={asset.name} aria-label={`Download ${asset.name}`}>
          <IconDownload size={14} />
        </a>
      </figcaption>
    </figure>
  );
}

function TranscriptText({ asset }: { asset: Asset }) {
  const [text, setText] = useState<string | null>(null);
  useEffect(() => {
    let cancelled = false;
    fetch(asset.url, { credentials: "same-origin" })
      .then((r) => (r.ok ? r.text() : Promise.reject(new Error(String(r.status)))))
      .then((t) => !cancelled && setText(t))
      .catch(() => !cancelled && setText(null));
    return () => {
      cancelled = true;
    };
  }, [asset.url]);
  if (text === null) return null;
  return <p className="max-h-48 overflow-auto whitespace-pre-wrap rounded-lg bg-surface-2 p-3 text-sm">{text}</p>;
}

function JobCard({ initial, onDone }: { initial: Job; onDone: () => void }) {
  const live = useJobStream(isActiveJob(initial.status) ? initial.id : null, onDone);
  const job = live ?? initial;
  const [assets, setAssets] = useState<Asset[] | null>(null);
  const ids = useMemo(() => ((job.output?.asset_ids as string[] | undefined) ?? []).join(","), [job.output]);

  useEffect(() => {
    if (job.status !== "succeeded" || !ids) return;
    let cancelled = false;
    Promise.all(ids.split(",").map((id) => api<Asset>(`/assets/${id}`).catch(() => null)))
      .then((list) => !cancelled && setAssets(list.filter((a): a is Asset => a !== null)))
      .catch(() => !cancelled && setAssets([]));
    return () => {
      cancelled = true;
    };
  }, [job.status, ids]);

  const input = job.input ?? {};
  const title = String(input.prompt ?? input.text ?? "") || KIND_LABELS[job.kind] || job.kind;
  const Icon = job.kind.startsWith("video") ? IconVideo : job.kind.startsWith("speech") ? IconMusic : IconImage;
  const transcript = assets?.find((a) => a.name.endsWith(".txt"));

  return (
    <li className="card space-y-3 p-4">
      <div className="flex items-start gap-2">
        <span className="mt-0.5 text-muted">
          <Icon size={16} />
        </span>
        <div className="min-w-0 flex-1">
          <p className="line-clamp-2 text-sm font-medium" title={title}>
            {title}
          </p>
          <p className="text-xs text-muted">
            {KIND_LABELS[job.kind] ?? job.kind} · {job.created_at ? new Date(job.created_at).toLocaleString() : ""}
          </p>
        </div>
        <span className={`badge ${job.status === "failed" ? "badge-danger" : job.status === "succeeded" ? "badge-success" : ""}`}>{job.status}</span>
      </div>
      {isActiveJob(job.status) ? (
        <ProgressBar value={job.status === "queued" ? null : job.progress} label={job.output?.note || (job.status === "queued" ? "Waiting for the GPU…" : "Working…")} />
      ) : null}
      {job.status === "failed" ? <Alert kind="danger">{job.error || "The job failed."}</Alert> : null}
      {job.status === "succeeded" && assets === null ? <LoadingState label="Loading results…" className="py-2" /> : null}
      {transcript ? <TranscriptText asset={transcript} /> : null}
      {assets && assets.length > 0 ? (
        <div className={`grid gap-3 ${assets.filter((a) => a.kind === "image").length > 1 ? "sm:grid-cols-2" : ""}`}>
          {assets.filter((a) => a.kind !== "document" && a.kind !== "file").map((a) => (
            <OutputPreview key={a.id} asset={a} />
          ))}
          {assets
            .filter((a) => a.kind === "document" || a.kind === "file")
            .map((a) => (
              <a key={a.id} className="btn btn-secondary btn-sm justify-self-start" href={downloadUrl(a)} download={a.name}>
                <IconDownload size={14} /> {a.name}
              </a>
            ))}
        </div>
      ) : null}
    </li>
  );
}

/* ------------------------------------------------------------------ page */

function StudioView({ ws }: { ws: Workspace }) {
  const writable = canWrite(ws.role);
  const [mode, setMode] = useState<Mode>("image");
  const [kinds, setKinds] = useState<KindInfo[] | null>(null);
  const [kindsError, setKindsError] = useState<string | null>(null);
  const [jobs, setJobs] = useState<Job[] | null>(null);
  const [jobsError, setJobsError] = useState<string | null>(null);
  const [refreshKey, setRefreshKey] = useState(0);

  useEffect(() => {
    api<KindInfo[]>("/jobs/kinds")
      .then(setKinds)
      .catch((e) => setKindsError(errorMessage(e)));
  }, []);

  const loadJobs = useCallback(async () => {
    setJobsError(null);
    try {
      const lists = await Promise.all(["image.", "video.", "speech."].map((k) => api<Job[]>(`/workspaces/${ws.id}/jobs?kind=${k}&limit=30`)));
      setJobs(lists.flat().sort((a, b) => (b.created_at ?? "").localeCompare(a.created_at ?? "")).slice(0, 40));
    } catch (e) {
      setJobsError(errorMessage(e));
    }
  }, [ws.id]);

  useEffect(() => {
    loadJobs();
  }, [loadJobs]);

  const available = kinds?.find((k) => k.kind === "image.generate")?.available ?? false;
  const speechMode = mode === "speech" && available;
  const { engines, error: enginesError } = useEngines((speechMode || mode === "transcribe") && available);
  const voiceProfiles = useVoiceProfiles(ws.id, speechMode);
  const addJob = useCallback((job: Job) => setJobs((list) => [job, ...(list ?? [])]), []);
  const onDone = useCallback(() => setRefreshKey((n) => n + 1), []);

  if (kindsError) return <ErrorState className="flex-1" message={kindsError} onRetry={() => window.location.reload()} />;
  if (kinds === null) return <LoadingState className="flex-1" />;
  if (!available) {
    return (
      <EmptyState className="flex-1" icon={<IconSparkle size={22} />} title="Studio needs a GPU">
        This installation runs in CPU mode, so image, video and speech generation are not available. See the GPU setup guide
        in the documentation.
      </EmptyState>
    );
  }

  return (
    <div className="mx-auto w-full max-w-6xl flex-1 overflow-y-auto px-4 py-6 sm:px-6">
      <PageHeader
        title="Studio"
        description="Create images, short videos and voice-overs, or transcribe recordings. Everything runs on this server and is saved to Files."
      />
      {!writable ? (
        <Alert kind="info" className="mb-4">
          You are a viewer in this workspace, so you can see creations but not make new ones.
        </Alert>
      ) : null}
      <div className="grid gap-6 lg:grid-cols-[minmax(0,26rem)_minmax(0,1fr)]">
        <div className="space-y-3">
          <Tabs tabs={MODES.map((m) => ({ value: m.value, label: m.label }))} value={mode} onChange={setMode} label="What to create" idBase="studio-mode" className="flex-wrap" />
          <div id="studio-mode-panel" role="tabpanel" aria-labelledby={`studio-mode-tab-${mode}`}>
            {writable ? (
              <StudioForm
                ws={ws}
                mode={mode}
                refreshKey={refreshKey}
                onSubmitted={addJob}
                engines={engines}
                enginesError={enginesError}
                profiles={voiceProfiles.profiles}
              />
            ) : null}
          </div>
          {mode === "speech" ? (
            <VoiceProfilesSection
              ws={ws}
              writable={writable}
              profiles={voiceProfiles.profiles}
              error={voiceProfiles.error}
              reload={voiceProfiles.reload}
              engines={engines}
              onSubmitted={addJob}
            />
          ) : null}
        </div>
        <section aria-labelledby="studio-recent">
          <div className="mb-3 flex items-center justify-between">
            <h2 id="studio-recent" className="text-base font-semibold">
              Recent
            </h2>
            <button type="button" className="btn btn-ghost btn-sm" onClick={loadJobs}>
              <IconRefresh size={14} /> Refresh
            </button>
          </div>
          {jobsError ? <ErrorState message={jobsError} onRetry={loadJobs} /> : null}
          {jobs === null && !jobsError ? <LoadingState /> : null}
          {jobs && jobs.length === 0 ? (
            <EmptyState icon={<IconSparkle size={22} />} title="Nothing created yet">
              Describe an image on the left to get started. Results also appear in Files.
            </EmptyState>
          ) : null}
          {jobs && jobs.length > 0 ? (
            <ul className="space-y-3">
              {jobs.map((j) => (
                <JobCard key={j.id} initial={j} onDone={onDone} />
              ))}
            </ul>
          ) : null}
        </section>
      </div>
    </div>
  );
}

export function StudioPage({ workspaceId }: { workspaceId: string }) {
  const ws = useRouteWorkspace(workspaceId);
  return (
    <>
      <TopBar title={ws ? `${ws.name} · Studio` : "Studio"} />
      {ws ? (
        <StudioView key={ws.id} ws={ws} />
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
