// SPDX-License-Identifier: AGPL-3.0-or-later
// Types for the creative pipeline API (backend/src/virelo/api/routers/creative.py). Kept here, not in lib/types.ts,
// so the feature stays in its own module.

export type PresetName =
  | "landscape"
  | "vertical"
  | "square"
  | "portrait"
  | "youtube"
  | "youtube_shorts"
  | "tiktok"
  | "instagram_reels"
  | "instagram_feed"
  | "instagram_square"
  | "linkedin"
  | "x"
  | "draft";

export type Quality = "draft" | "standard" | "high";

export type Preset = {
  key: PresetName;
  label: string;
  aspect: string;
  width: number;
  height: number;
  max_seconds: number | null;
};

export type PresetsInfo = {
  presets: Preset[];
  quality: Quality[];
  limits: { clips: number; audio: number; overlays: number };
};

export type Fit = "crop" | "pad" | "smart";
export type Position = "top" | "center" | "bottom" | "top-left" | "top-right" | "bottom-left" | "bottom-right";
export type Corner = "top-left" | "top-right" | "bottom-left" | "bottom-right";

export type Transition = { type: "cut" | "crossfade"; duration_s: number };

type Source = { asset_id: string | null; placeholder: string | null; label: string };

export type Clip = Source & {
  id: string;
  in_s: number;
  out_s: number | null;
  duration_s: number | null;
  transition: Transition;
  fit: Fit | null;
  focus_x: number;
  focus_y: number;
  volume: number;
  mute: boolean;
};

export type AudioRole = "voiceover" | "music" | "sfx";

export type AudioTrack = Source & {
  id: string;
  role: AudioRole;
  start_s: number;
  in_s: number;
  out_s: number | null;
  volume: number;
  fade_in_s: number;
  fade_out_s: number;
  loop: boolean;
  duck: boolean;
};

export type TextOverlay = {
  id: string;
  text: string;
  start_s: number;
  end_s: number;
  position: Position;
  size: "s" | "m" | "l" | "xl";
  color: string | null;
  background: boolean;
  background_color: string | null;
  font: "heading" | "body";
};

export type Captions = Source & { mode: "burn" | "soft"; offset_s: number; language: string };

export type BrandUse = { watermark: boolean; intro: boolean; outro: boolean; caption_style: boolean; fonts: boolean };

export type Timeline = {
  version: 1;
  clips: Clip[];
  audio: AudioTrack[];
  overlays: TextOverlay[];
  captions: Captions | null;
  fps: 24 | 25 | 30;
  fit: Fit;
  background: string;
  brand: BrandUse;
};

export type VideoProject = {
  id: string;
  workspace_id: string;
  name: string;
  preset: PresetName;
  brand_kit_id: string | null;
  template_ref: string | null;
  timeline: Timeline;
  problems: string[];
  revision: number;
  created_by: string | null;
  created_at: string | null;
  updated_at: string | null;
};

export type VideoTemplate = {
  id: string;
  builtin: boolean;
  workspace_id: string | null;
  name: string;
  description: string;
  preset: PresetName;
  timeline: Timeline;
  /** Unfilled placeholder name -> what it expects ("video or image", "audio", "subtitles (.srt or .vtt)"). */
  placeholders: Record<string, string>;
  variables: string[];
  tags: string[];
  created_at: string | null;
  updated_at: string | null;
};

export type PaletteRole = "primary" | "secondary" | "accent" | "text" | "background" | "other";
export type PaletteColor = { name: string; hex: string; role: PaletteRole };
export type FontRole = "heading" | "body" | "caption";
export type FontRef = { asset_id: string; family: string; role: FontRole; format: "ttf" | "otf" };

export type CaptionStyle = {
  font: FontRole;
  size: "s" | "m" | "l";
  text_color: string;
  outline_color: string;
  background: boolean;
  background_color: string;
  position: "bottom" | "top";
};

export type Watermark = {
  enabled: boolean;
  position: Corner;
  opacity: number;
  scale: number;
  variant: "auto" | "light" | "dark";
};

export type BrandStyle = {
  palette: PaletteColor[];
  tone_of_voice: string;
  visual_style: string;
  guidelines: string;
  caption_style: CaptionStyle;
  watermark: Watermark;
};

export type BrandKit = {
  id: string;
  workspace_id: string;
  name: string;
  is_default: boolean;
  style: BrandStyle;
  fonts: FontRef[];
  logo_light_asset_id: string | null;
  logo_dark_asset_id: string | null;
  intro_asset_id: string | null;
  outro_asset_id: string | null;
  created_by: string | null;
  created_at: string | null;
  updated_at: string | null;
};

/** Output of a finished `video.render` job. */
export type RenderOutput = {
  asset_ids?: string[];
  preset?: PresetName;
  width?: number;
  height?: number;
  duration_s?: number;
  notes?: string[];
  note?: string;
};
