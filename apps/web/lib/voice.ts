// SPDX-License-Identifier: AGPL-3.0-or-later
// Voices: TTS engines (Kokoro, Qwen3-TTS) and voice profiles with recorded consent.

import { api, toApiError } from "./api";

export type QwenSpeaker = { id: string; name: string; description: string; native_lang: string };

export type Engines = {
  kokoro: { available: boolean; model: string; voices: number };
  qwen3: {
    available: boolean;
    modes: { preset: boolean; design: boolean; clone: boolean };
    size: string;
    speakers: QwenSpeaker[];
    default_speaker: string;
    languages: string[];
    preset_style: boolean;
    max_text_chars: number;
    clone_ref_seconds: [number, number];
  };
  /** Speech recognition: Whisper always, Qwen3-ASR when installed (older servers omit this). */
  asr?: {
    default: "whisper" | "qwen3";
    whisper: boolean;
    qwen3: boolean;
    qwen3_languages: string[];
    fallback: boolean;
  };
};

export type ConsentTemplates = {
  version: number;
  statements: { self: string; permission: string };
  spoken_phrase: string;
  require_spoken: boolean;
  min_similarity: number;
};

export type ConsentBasis = "self" | "permission";

export type VoiceProfile = {
  id: string;
  workspace_id: string;
  name: string;
  description: string;
  speaker_name: string;
  consent: { basis: ConsentBasis; statement: string; version: number; at: string | null; by: string | null };
  reference: { asset_id: string | null; url: string | null; text: string };
  spoken_consent: { asset_id: string | null; url: string | null; phrase: string } | null;
  language: string;
  status: "pending" | "ready" | "failed";
  usable: boolean;
  verification: {
    reason?: string;
    reference_duration_s?: number;
    reference_language?: string;
    reference_transcribed?: boolean;
    spoken_consent?: { transcript: string; similarity: number; required: number; passed: boolean };
    checked_at?: string;
  };
  created_at: string | null;
  last_used_at: string | null;
  prepare_job_id?: string;
};

export const LANGUAGE_NAMES: Record<string, string> = {
  auto: "Detect from the text",
  en: "English",
  zh: "Chinese",
  ja: "Japanese",
  ko: "Korean",
  de: "German",
  fr: "French",
  ru: "Russian",
  pt: "Portuguese",
  es: "Spanish",
  it: "Italian",
};

export const fillTemplate = (template: string, speaker: string) => template.split("{speaker}").join(speaker.trim() || "…");

export const getEngines = () => api<Engines>("/voice/engines");
export const getConsent = () => api<ConsentTemplates>("/voice/consent");
export const listProfiles = (wsId: string) => api<VoiceProfile[]>(`/workspaces/${wsId}/voice-profiles`);
export const deleteProfile = (id: string) => api<void>(`/voice-profiles/${id}`, { method: "DELETE" });

export type NewProfile = {
  name: string;
  speakerName: string;
  basis: ConsentBasis;
  affirmed: boolean;
  version: number;
  reference: File;
  referenceText: string;
  language: string;
  description: string;
  spokenConsent: File | null;
};

/** Create a voice profile (multipart: the recordings travel with the consent). */
export async function createProfile(wsId: string, p: NewProfile): Promise<VoiceProfile> {
  const form = new FormData();
  form.append("name", p.name);
  form.append("speaker_name", p.speakerName);
  form.append("consent_basis", p.basis);
  form.append("consent_affirmed", p.affirmed ? "true" : "false");
  form.append("consent_version", String(p.version));
  form.append("reference", p.reference, p.reference.name || "reference.webm");
  form.append("reference_text", p.referenceText);
  form.append("language", p.language === "auto" ? "" : p.language);
  form.append("description", p.description);
  if (p.spokenConsent) form.append("spoken_consent", p.spokenConsent, p.spokenConsent.name || "consent.webm");
  let res: Response;
  try {
    res = await fetch(`/api/workspaces/${wsId}/voice-profiles`, {
      method: "POST",
      body: form,
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    });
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
  return data as VoiceProfile;
}
