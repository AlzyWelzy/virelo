// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useCallback, useEffect, useId, useRef, useState, type FormEvent } from "react";
import { api, errorMessage } from "@/lib/api";
import type { Job, Workspace } from "@/lib/types";
import {
  LANGUAGE_NAMES,
  createProfile,
  deleteProfile,
  fillTemplate,
  getConsent,
  getEngines,
  listProfiles,
  type ConsentBasis,
  type ConsentTemplates,
  type Engines,
  type VoiceProfile,
} from "@/lib/voice";
import { IconMusic, IconPlus, IconStop, IconTrash, IconUpload } from "../icons";
import { Alert, ConfirmDialog, Dialog, EmptyState, ErrorState, Field, LoadingState, SubmitButton } from "../ui";

/* ------------------------------------------------------------------ data */

export function useEngines(enabled: boolean) {
  const [engines, setEngines] = useState<Engines | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!enabled || engines) return;
    getEngines()
      .then(setEngines)
      .catch((e) => setError(errorMessage(e)));
  }, [enabled, engines]);
  return { engines, error };
}

export function useVoiceProfiles(wsId: string, enabled: boolean) {
  const [profiles, setProfiles] = useState<VoiceProfile[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const reload = useCallback(async () => {
    try {
      setProfiles(await listProfiles(wsId));
      setError(null);
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [wsId]);
  useEffect(() => {
    if (enabled) reload();
  }, [enabled, reload]);
  // A new profile is "pending" while its consent check runs (usually a few seconds).
  const pending = profiles?.some((p) => p.status === "pending") ?? false;
  useEffect(() => {
    if (!enabled || !pending) return;
    const t = window.setInterval(reload, 3000);
    return () => window.clearInterval(t);
  }, [enabled, pending, reload]);
  return { profiles, error, reload };
}

/* ------------------------------------------------------------------ speech options */

export type SpeechEngine = "kokoro" | "qwen3";
export type QwenSource = "preset" | "design" | "profile";
export type SpeechOptions = {
  engine: SpeechEngine;
  source: QwenSource;
  speaker: string;
  style: string;
  description: string;
  profileId: string;
  language: string;
  seed: string;
};

export const DEFAULT_SPEECH: SpeechOptions = {
  engine: "kokoro",
  source: "preset",
  speaker: "aiden",
  style: "",
  description: "",
  profileId: "",
  language: "auto",
  seed: "",
};

const DESIGN_EXAMPLES = [
  { label: "Calm narrator", text: "A calm, warm female narrator in her forties with a clear, slightly low voice." },
  { label: "Sports commentator", text: "An energetic young male sports commentator, fast and excited." },
  { label: "Elderly storyteller", text: "An elderly storyteller with a deep, gravelly voice who speaks slowly." },
];

/** The speech.tts input for the Qwen3-TTS options (Kokoro's fields are added by the caller). */
export function qwenInput(o: SpeechOptions): Record<string, unknown> {
  const seed = Number.parseInt(o.seed, 10);
  return {
    engine: "qwen3",
    ...(o.language && o.language !== "auto" ? { lang: o.language } : {}),
    ...(Number.isFinite(seed) && seed >= 0 ? { seed } : {}),
    ...(o.source === "preset" ? { speaker: o.speaker, ...(o.style.trim() ? { style: o.style.trim() } : {}) } : {}),
    ...(o.source === "design" ? { voice_description: o.description.trim() } : {}),
    ...(o.source === "profile" ? { voice_profile_id: o.profileId } : {}),
  };
}

export function qwenReady(o: SpeechOptions): boolean {
  if (o.engine !== "qwen3") return true;
  if (o.source === "design") return o.description.trim().length > 0;
  if (o.source === "profile") return o.profileId !== "";
  return true;
}

export function QwenFields({ value, onChange, engines, enginesError, profiles }: {
  value: SpeechOptions;
  onChange: (v: SpeechOptions) => void;
  engines: Engines | null;
  enginesError: string | null;
  profiles: VoiceProfile[] | null;
}) {
  const set = (patch: Partial<SpeechOptions>) => onChange({ ...value, ...patch });
  if (enginesError) return <Alert kind="warning">{enginesError}</Alert>;
  if (!engines) return <LoadingState label="Loading voices…" className="py-2" />;
  const q = engines.qwen3;
  if (!q.available) {
    return (
      <Alert kind="info">
        Qwen3-TTS is not installed on this server. An administrator can download its models; see the Voice guide in the documentation.
      </Alert>
    );
  }
  const usable = (profiles ?? []).filter((p) => p.usable);
  const sources: { value: QwenSource; label: string; on: boolean }[] = [
    { value: "preset", label: "Preset speaker", on: q.modes.preset },
    { value: "design", label: "Design a voice", on: q.modes.design },
    { value: "profile", label: "Voice profile", on: q.modes.clone },
  ];
  const speaker = q.speakers.find((s) => s.id === value.speaker);
  return (
    <div className="space-y-4">
      <fieldset>
        <legend className="mb-1.5 text-sm font-medium">Voice</legend>
        <div className="flex flex-wrap gap-1.5">
          {sources.map((s) => (
            <button
              key={s.value}
              type="button"
              aria-pressed={value.source === s.value}
              disabled={!s.on}
              title={s.on ? undefined : "This model is not installed on the server"}
              className={`btn btn-sm ${value.source === s.value ? "btn-primary" : "btn-secondary"}`}
              onClick={() => set({ source: s.value })}
            >
              {s.label}
            </button>
          ))}
        </div>
      </fieldset>

      {value.source === "preset" ? (
        <>
          <Field label="Speaker" htmlFor="qwen-speaker" hint={speaker ? `${speaker.description}. Speaks every language; best in ${LANGUAGE_NAMES[speaker.native_lang] ?? speaker.native_lang}.` : undefined}>
            <select id="qwen-speaker" className="input" value={value.speaker} onChange={(e) => set({ speaker: e.target.value })}>
              {q.speakers.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.name.replace("_", " ")} · {LANGUAGE_NAMES[s.native_lang] ?? s.native_lang}
                </option>
              ))}
            </select>
          </Field>
          {q.preset_style ? (
            <Field label="Style (optional)" htmlFor="qwen-style" hint="How to speak, for example “cheerful and a little faster” or “whispering”.">
              <input id="qwen-style" className="input" value={value.style} maxLength={500} onChange={(e) => set({ style: e.target.value })} />
            </Field>
          ) : null}
        </>
      ) : null}

      {value.source === "design" ? (
        <Field label="Describe the voice" htmlFor="qwen-design" hint="Age, gender, pitch, accent, mood and pace. A new voice is created from the description each time.">
          <textarea
            id="qwen-design"
            className="textarea min-h-24"
            value={value.description}
            maxLength={1000}
            onChange={(e) => set({ description: e.target.value })}
            placeholder={DESIGN_EXAMPLES[0].text}
            required
          />
          <div className="mt-2 flex flex-wrap gap-1.5">
            {DESIGN_EXAMPLES.map((ex) => (
              <button key={ex.label} type="button" className="btn btn-ghost btn-sm text-left" title={ex.text} onClick={() => set({ description: ex.text })}>
                Example: {ex.label}
              </button>
            ))}
          </div>
        </Field>
      ) : null}

      {value.source === "profile" ? (
        <Field label="Voice profile" htmlFor="qwen-profile" hint="Only profiles with recorded consent that passed their check can be used.">
          {profiles === null ? (
            <LoadingState label="Loading voice profiles…" className="py-2" />
          ) : usable.length === 0 ? (
            <Alert kind="info">No usable voice profiles yet. Create one below, with the speaker&apos;s consent.</Alert>
          ) : (
            <select id="qwen-profile" className="input" value={value.profileId} onChange={(e) => set({ profileId: e.target.value })} required>
              <option value="">Choose a voice profile…</option>
              {usable.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name} ({p.speaker_name})
                </option>
              ))}
            </select>
          )}
        </Field>
      ) : null}

      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Language" htmlFor="qwen-lang">
          <select id="qwen-lang" className="input" value={value.language} onChange={(e) => set({ language: e.target.value })}>
            {q.languages.map((l) => (
              <option key={l} value={l}>
                {LANGUAGE_NAMES[l] ?? l}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Seed (optional)" htmlFor="qwen-seed" hint="Repeats a take.">
          <input id="qwen-seed" className="input" inputMode="numeric" value={value.seed} onChange={(e) => set({ seed: e.target.value.replace(/\D/g, "") })} />
        </Field>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ recording */

function RecordingInput({ id, label, hint, file, onFile, required = false }: {
  id: string;
  label: string;
  hint?: string;
  file: File | null;
  onFile: (f: File | null) => void;
  required?: boolean;
}) {
  const [recording, setRecording] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [url, setUrl] = useState<string | null>(null);
  const rec = useRef<MediaRecorder | null>(null);
  const canRecord = typeof window !== "undefined" && !!navigator.mediaDevices?.getUserMedia && typeof MediaRecorder !== "undefined";

  useEffect(() => {
    if (!file) {
      setUrl(null);
      return;
    }
    const u = URL.createObjectURL(file);
    setUrl(u);
    return () => URL.revokeObjectURL(u);
  }, [file]);

  const start = async () => {
    setError(null);
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const chunks: Blob[] = [];
      const r = new MediaRecorder(stream);
      r.ondataavailable = (e) => e.data.size && chunks.push(e.data);
      r.onstop = () => {
        stream.getTracks().forEach((t) => t.stop());
        const type = r.mimeType || "audio/webm";
        onFile(new File(chunks, `${id}.${type.includes("ogg") ? "ogg" : type.includes("mp4") ? "m4a" : "webm"}`, { type }));
        setRecording(false);
      };
      rec.current = r;
      r.start();
      setRecording(true);
    } catch (e) {
      setError(e instanceof Error && e.name === "NotAllowedError" ? "Microphone access was refused." : "Recording is not available in this browser; upload a file instead.");
    }
  };

  return (
    <Field label={label} htmlFor={id} hint={hint}>
      <div className="flex flex-wrap items-center gap-2">
        <label className="btn btn-secondary btn-sm cursor-pointer">
          <IconUpload size={14} /> {file ? "Replace file" : "Upload"}
          <input
            id={id}
            type="file"
            accept="audio/*,video/webm"
            className="sr-only"
            required={required && !file}
            onChange={(e) => onFile(e.target.files?.[0] ?? null)}
          />
        </label>
        {canRecord ? (
          recording ? (
            <button type="button" className="btn btn-danger btn-sm" onClick={() => rec.current?.stop()}>
              <IconStop size={14} /> Stop recording
            </button>
          ) : (
            <button type="button" className="btn btn-secondary btn-sm" onClick={start}>
              <IconMusic size={14} /> Record
            </button>
          )
        ) : null}
        {file ? <span className="truncate text-xs text-muted">{file.name}</span> : null}
      </div>
      {recording ? <p className="mt-1 text-xs text-danger" role="status">Recording…</p> : null}
      {url ? <audio controls src={url} className="mt-2 w-full" /> : null}
      {error ? <Alert kind="warning" className="mt-2">{error}</Alert> : null}
    </Field>
  );
}

/* ------------------------------------------------------------------ create dialog */

function CreateProfileDialog({ ws, open, onClose, onCreated, engines }: {
  ws: Workspace;
  open: boolean;
  onClose: () => void;
  onCreated: (p: VoiceProfile) => void;
  engines: Engines | null;
}) {
  const [consent, setConsent] = useState<ConsentTemplates | null>(null);
  const [consentError, setConsentError] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [speaker, setSpeaker] = useState("");
  const [basis, setBasis] = useState<ConsentBasis>("self");
  const [affirmed, setAffirmed] = useState(false);
  const [reference, setReference] = useState<File | null>(null);
  const [referenceText, setReferenceText] = useState("");
  const [language, setLanguage] = useState("auto");
  const [spoken, setSpoken] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const statementId = useId();

  useEffect(() => {
    if (!open) return;
    setName("");
    setSpeaker("");
    setBasis("self");
    setAffirmed(false);
    setReference(null);
    setReferenceText("");
    setLanguage("auto");
    setSpoken(null);
    setError(null);
    if (!consent)
      getConsent()
        .then(setConsent)
        .catch((e) => setConsentError(errorMessage(e)));
  }, [open, consent]);

  // Changing whose voice it is, or the basis, changes the statement: it must be read and confirmed again.
  useEffect(() => setAffirmed(false), [speaker, basis]);

  const [minS, maxS] = engines?.qwen3.clone_ref_seconds ?? [3, 60];
  const needSpoken = consent?.require_spoken ?? false;
  const ready = !!consent && name.trim() && speaker.trim() && affirmed && reference && (!needSpoken || spoken);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!ready || !consent || !reference) return;
    setBusy(true);
    setError(null);
    try {
      const p = await createProfile(ws.id, {
        name: name.trim(),
        speakerName: speaker.trim(),
        basis,
        affirmed,
        version: consent.version,
        reference,
        referenceText,
        language,
        description: "",
        spokenConsent: spoken,
      });
      onCreated(p);
      onClose();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog
      open={open}
      onClose={onClose}
      wide
      title="New voice profile"
      description="A voice profile lets Qwen3-TTS speak in a real person's voice. It needs that person's consent."
    >
      {consentError ? <ErrorState message={consentError} /> : !consent ? <LoadingState /> : (
        <form onSubmit={submit} className="space-y-4" aria-label="New voice profile">
          {error ? <Alert kind="danger">{error}</Alert> : null}
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Profile name" htmlFor="vp-name">
              <input id="vp-name" className="input" value={name} maxLength={120} onChange={(e) => setName(e.target.value)} required placeholder="Podcast host" />
            </Field>
            <Field label="Whose voice is it?" htmlFor="vp-speaker" hint="The full name of the person speaking in the recording.">
              <input id="vp-speaker" className="input" value={speaker} maxLength={200} onChange={(e) => setSpeaker(e.target.value)} required />
            </Field>
          </div>

          <fieldset>
            <legend className="mb-1.5 text-sm font-medium">Consent</legend>
            <div className="flex flex-wrap gap-4 text-sm">
              <label className="flex items-center gap-2">
                <input type="radio" name="vp-basis" checked={basis === "self"} onChange={() => setBasis("self")} /> It is my own voice
              </label>
              <label className="flex items-center gap-2">
                <input type="radio" name="vp-basis" checked={basis === "permission"} onChange={() => setBasis("permission")} /> I have the speaker&apos;s permission
              </label>
            </div>
          </fieldset>

          <div className="rounded-lg border border-border bg-surface-2 p-3 text-sm" id={statementId}>
            {fillTemplate(consent.statements[basis], speaker)}
          </div>
          <label className="flex items-start gap-2 text-sm">
            <input type="checkbox" className="mt-1" checked={affirmed} onChange={(e) => setAffirmed(e.target.checked)} aria-describedby={statementId} disabled={!speaker.trim()} required />
            <span>I have read the statement above and confirm it is true. My confirmation is recorded with my name and the time.</span>
          </label>

          <RecordingInput
            id="vp-reference"
            label="Reference recording"
            hint={`${minS} to ${maxS} seconds of ${speaker.trim() || "the speaker"} talking naturally, alone, without music or noise. 10 to 20 seconds works best.`}
            file={reference}
            onFile={setReference}
            required
          />
          <div className="grid gap-4 sm:grid-cols-[minmax(0,1fr)_12rem]">
            <Field label="What the recording says (optional)" htmlFor="vp-reftext" hint="Improves the clone. Left empty, it is transcribed automatically.">
              <textarea id="vp-reftext" className="textarea min-h-16" value={referenceText} maxLength={2000} onChange={(e) => setReferenceText(e.target.value)} />
            </Field>
            <Field label="Language" htmlFor="vp-lang">
              <select id="vp-lang" className="input" value={language} onChange={(e) => setLanguage(e.target.value)}>
                {Object.entries(LANGUAGE_NAMES).map(([k, v]) => (
                  <option key={k} value={k}>
                    {v}
                  </option>
                ))}
              </select>
            </Field>
          </div>

          <div className="space-y-2 rounded-lg border border-border p-3">
            <p className="text-sm font-medium">Spoken consent {needSpoken ? "(required on this server)" : "(optional, recommended)"}</p>
            <p className="text-sm text-muted">
              {speaker.trim() || "The speaker"} reads this sentence aloud. It is transcribed and must match before the profile can be used:
            </p>
            <blockquote className="rounded bg-surface-2 p-2 text-sm italic">“{fillTemplate(consent.spoken_phrase, speaker)}”</blockquote>
            <RecordingInput id="vp-spoken" label="Consent recording" file={spoken} onFile={setSpoken} required={needSpoken} />
          </div>

          <div className="flex justify-end gap-2">
            <button type="button" className="btn btn-secondary" onClick={onClose}>
              Cancel
            </button>
            <SubmitButton busy={busy} disabled={!ready} busyLabel="Saving…">
              Create voice profile
            </SubmitButton>
          </div>
        </form>
      )}
    </Dialog>
  );
}

/* ------------------------------------------------------------------ profiles list */

const STATUS: Record<VoiceProfile["status"], { label: string; cls: string }> = {
  pending: { label: "Checking", cls: "" },
  ready: { label: "Ready", cls: "badge-success" },
  failed: { label: "Check failed", cls: "badge-danger" },
};

export function VoiceProfilesSection({ ws, writable, profiles, error, reload, engines, onSubmitted }: {
  ws: Workspace;
  writable: boolean;
  profiles: VoiceProfile[] | null;
  error: string | null;
  reload: () => Promise<void>;
  engines: Engines | null;
  onSubmitted: (job: Job) => void;
}) {
  const [creating, setCreating] = useState(false);
  const [deleting, setDeleting] = useState<VoiceProfile | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [previewing, setPreviewing] = useState<string | null>(null);
  const cloneOn = engines?.qwen3.modes.clone ?? false;

  const preview = async (p: VoiceProfile) => {
    setPreviewing(p.id);
    setPreviewError(null);
    try {
      const job = await api<Job>(`/workspaces/${ws.id}/jobs`, {
        body: {
          kind: "speech.tts",
          input: {
            engine: "qwen3",
            voice_profile_id: p.id,
            text: `Hello! This is a short preview of the ${p.name} voice profile.`,
            name: `preview-${p.name}`,
          },
        },
      });
      onSubmitted(job);
    } catch (e) {
      setPreviewError(errorMessage(e));
    } finally {
      setPreviewing(null);
    }
  };

  return (
    <section className="card space-y-3 p-4" aria-labelledby="voice-profiles-title">
      <div className="flex items-center justify-between gap-2">
        <h2 id="voice-profiles-title" className="text-base font-semibold">
          Voice profiles
        </h2>
        {writable && cloneOn ? (
          <button type="button" className="btn btn-secondary btn-sm" onClick={() => setCreating(true)}>
            <IconPlus size={14} /> New
          </button>
        ) : null}
      </div>
      <p className="text-sm text-muted">Clone a real voice for Qwen3-TTS. Each profile keeps the speaker&apos;s recorded consent; deleting it stops all use.</p>
      {engines && !cloneOn ? <Alert kind="info">Voice cloning (the Qwen3-TTS Base model) is not installed on this server.</Alert> : null}
      {error ? <ErrorState message={error} onRetry={reload} /> : null}
      {previewError ? <Alert kind="danger">{previewError}</Alert> : null}
      {profiles === null && !error ? <LoadingState className="py-2" /> : null}
      {profiles && profiles.length === 0 ? (
        <EmptyState icon={<IconMusic size={20} />} title="No voice profiles">
          {writable ? "Create one with a short recording and the speaker's consent." : "Members of this workspace can create them."}
        </EmptyState>
      ) : null}
      {profiles && profiles.length > 0 ? (
        <ul className="space-y-3">
          {profiles.map((p) => (
            <li key={p.id} className="space-y-2 rounded-lg border border-border p-3">
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0">
                  <p className="truncate text-sm font-medium">{p.name}</p>
                  <p className="text-xs text-muted">
                    Voice of {p.speaker_name} · {p.consent.basis === "self" ? "own voice" : "with permission"} · consent{" "}
                    {p.consent.at ? new Date(p.consent.at).toLocaleDateString() : ""}
                  </p>
                </div>
                <span className={`badge ${STATUS[p.status].cls}`}>{STATUS[p.status].label}</span>
              </div>
              {p.status === "failed" && p.verification.reason ? <Alert kind="danger">{p.verification.reason}</Alert> : null}
              {!p.reference.asset_id ? <Alert kind="warning">The reference recording was deleted; this profile can no longer be used.</Alert> : null}
              {p.reference.url ? <audio controls preload="none" src={p.reference.url} className="w-full" aria-label={`Reference recording of ${p.speaker_name}`} /> : null}
              {p.verification.spoken_consent ? (
                <p className="text-xs text-muted">
                  Spoken consent {p.verification.spoken_consent.passed ? "matched" : "did not match"} (similarity {p.verification.spoken_consent.similarity.toFixed(2)})
                </p>
              ) : null}
              <details className="text-xs text-muted">
                <summary className="cursor-pointer">Consent statement</summary>
                <p className="mt-1 whitespace-pre-wrap">{p.consent.statement}</p>
              </details>
              {writable ? (
                <div className="flex flex-wrap gap-2">
                  <button type="button" className="btn btn-secondary btn-sm" disabled={!p.usable || previewing === p.id} onClick={() => preview(p)}>
                    <IconMusic size={14} /> {previewing === p.id ? "Starting…" : "Preview"}
                  </button>
                  <button type="button" className="btn btn-ghost btn-sm" onClick={() => setDeleting(p)} aria-label={`Delete voice profile ${p.name}`}>
                    <IconTrash size={14} /> Delete
                  </button>
                </div>
              ) : null}
            </li>
          ))}
        </ul>
      ) : null}
      <CreateProfileDialog ws={ws} open={creating} onClose={() => setCreating(false)} onCreated={() => reload()} engines={engines} />
      <ConfirmDialog
        open={deleting !== null}
        onClose={() => setDeleting(null)}
        danger
        confirmLabel="Delete voice profile"
        title={`Delete “${deleting?.name ?? ""}”?`}
        onConfirm={async () => {
          if (!deleting) return;
          await deleteProfile(deleting.id);
          setDeleting(null);
          await reload();
        }}
      >
        The profile and its recordings are deleted, and nobody can generate speech with this voice any more. Audio already created stays in Files.
      </ConfirmDialog>
    </section>
  );
}
