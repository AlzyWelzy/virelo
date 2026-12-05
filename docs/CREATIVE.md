# Creative pipeline: video editing, subtitles, brand kits and templates

Virelo edits existing files (clips, images, voice-overs, music, subtitle files) into finished MP4 videos on
your own server, applies your brand, and exports variants for different platforms. Rendering uses
[FFmpeg](https://ffmpeg.org) inside the worker; nothing is sent to an outside service.

This page is for operators (first part) and API users (second part).

## What it does

- **Timeline editor** (Studio → Video editor, `/w/<workspace>/studio/video`): one video track of video and
  image clips with in/out points, durations and cut or crossfade transitions; audio tracks (voice-over,
  music that loops and *ducks* under the voice, sound effects) with start, trim, volume and fades; text
  overlays; captions from an `.srt` or `.vtt` file. Clips are reordered by dragging or with the keyboard
  (Alt+←/→ on a focused clip; ←/→ select the previous or next clip), trimmed with the handles on the
  selected clip (drag them, or focus them and use the arrow keys) or the keyboard (`[`/`]` move the in point,
  `,`/`.` the out point or an image's duration, by 0.1 s, or 1 s with Shift; Delete removes the clip), and
  previewed one at a time. Ctrl+S (⌘S) saves; saving is refused with a clear message if someone else saved
  the project in the meantime.
- **Rendering** (`video.render` job on the `cpu-media` queue): H.264 video (yuv420p, `+faststart`) and AAC
  stereo audio at 48 kHz in an MP4 file, stored as a workspace file whose provenance lists every input file
  and its role (clip, voice-over, music, captions, watermark, font, intro, outro), the full timeline, the
  preset, the FFmpeg version and encoder settings. Its `parent_id` is the first clip.
- **Subtitles**: *burned in* (drawn into the picture with libass, styled by the brand kit) or *soft* (an
  MP4 `mov_text` track viewers can switch on). Subtitle files from `speech.transcribe` work as they are.
- **Platform presets**: frame size, aspect ratio and the platform's maximum length. One render request can
  export up to four presets at once (one job each).

  | Preset | Size | Max |
  | --- | --- | --- |
  | `landscape`, `youtube` | 1920×1080 (16:9) | installation limit |
  | `vertical` | 1080×1920 (9:16) | installation limit |
  | `square` | 1080×1080 (1:1) | installation limit |
  | `portrait` | 1080×1350 (4:5) | installation limit |
  | `youtube_shorts` | 1080×1920 | 180 s |
  | `tiktok` | 1080×1920 | 600 s |
  | `instagram_reels` | 1080×1920 | 180 s |
  | `instagram_feed` | 1080×1350 | 60 s |
  | `instagram_square` | 1080×1080 | 60 s |
  | `linkedin` | 1920×1080 | 600 s |
  | `x` | 1280×720 | 140 s |
  | `draft` | 640×360 | installation limit (quick checks) |

  A render longer than its preset allows fails with a clear message, unless *trim to the limit* is on.
  Pictures that do not match the frame are fitted per clip or per timeline: **crop** (fill the frame; a
  focus point chooses which part stays), **pad** (letterbox in the background colour) or **smart** (crop
  when the shapes are close, otherwise the picture over a blurred, darkened copy of itself, the usual way
  to put landscape video into a vertical frame).
- **Brand kits** (Workspace settings → Brand kits): name; light and dark logos; colour palette with roles
  (primary, secondary, accent, text, background); fonts (TTF, OTF or WOFF2 uploads, checked with fontTools;
  WOFF2 is converted to TTF; a font file belongs to its kit and is deleted when it is removed from the kit,
  when the kit is deleted, or when a Hub import replaces the kit's fonts; deleting the font file itself
  removes it from the kit); tone of voice, visual style and guidelines (claims, restrictions, audience);
  caption style (font, size, colours, box, position); watermark (corner, size, opacity, which logo); default
  intro and outro clips. One kit per workspace can be the default. Renders apply the kit's watermark,
  fonts, caption style, intro and outro (each can be switched off per project). `image.generate` accepts a
  `brand_kit_id`: the kit's visual style and palette are added to the prompt and its logo is put on each
  image (the dark logo on light backgrounds and the light logo on dark ones, chosen from the pixels under
  it). `image.brand` puts the logo on an existing image. Image sizes are rounded down to a multiple of 16
  pixels, and `image.upscale` accepts images of at most 4 megapixels (2048 × 2048).
- **Templates**: timelines with *placeholders* for files and `{{variables}}` in text. Built in: *Product
  promo (15 s)*, *Talking head with captions*, *Image slideshow*. Any project can be saved as a workspace
  template. Creating a project from a template fills the placeholders.
- **Agent tool** `create_video_edit(spec)` (in `virelo/creative/tools.py`): builds a project from existing
  file ids and starts rendering it, acting as the user (viewers are refused). With no brand kit named it
  uses the workspace's default kit, so an agent never applies another workspace's brand.

## Operator notes

### Installation

The backend image installs Debian's `ffmpeg` and `fonts-dejavu-core` packages (the image grows by roughly
650 MB). Nothing else is needed: the `cpu-media` worker queue (two renders at a time) already exists.
Migration `creative_01` adds the tables `brand_kits`, `video_templates` and `video_projects`.

### Licences

Debian's FFmpeg build is licensed under the **GPL** (version 2 or later; it is built with GPL components
such as libx264), and parts are LGPL-2.1-or-later. Virelo runs it as a separate program (a subprocess with
an argument list) and does not link to it. DejaVu fonts use a free licence (Bitstream Vera/Arev licence and
public domain changes). fontTools (MIT) and Brotli (MIT) are new Python dependencies; Pillow (MIT-CMU) was
already present through python-pptx and is now pinned directly.

### Limits and safety

All limits are environment variables of the worker (`VIRELO_CREATIVE_*`):

| Variable | Default | Meaning |
| --- | --- | --- |
| `VIRELO_CREATIVE_MAX_OUTPUT_SECONDS` | 900 | Longest video one render may produce |
| `VIRELO_CREATIVE_MAX_INPUT_BYTES` | 2 GiB | Largest single input file |
| `VIRELO_CREATIVE_MAX_TOTAL_INPUT_BYTES` | 6 GiB | All inputs of one render together |
| `VIRELO_CREATIVE_MAX_OUTPUT_BYTES` | 3 GiB | Largest output file (enforced with `RLIMIT_FSIZE`) |
| `VIRELO_CREATIVE_RENDER_TIMEOUT_S` | 3000 | Wall-clock limit of one FFmpeg run |
| `VIRELO_CREATIVE_PROBE_TIMEOUT_S` | 30 | Limit for reading one input with ffprobe |
| `VIRELO_CREATIVE_THREADS` | 4 | Encoder and filter-graph threads per render (decoders get at most 2 each); FFmpeg would otherwise size its thread pools by the host CPU count |
| `VIRELO_CREATIVE_MAX_MEMORY_BYTES` | 2 GiB | Heap limit of the FFmpeg process (`RLIMIT_DATA`; 0 = none) |
| `VIRELO_CREATIVE_WORK_DIR` | system temp | Scratch directory (inputs and output of one render) |
| `VIRELO_CREATIVE_DEFAULT_FONT` | DejaVu Sans Bold | Font for overlays and captions without a brand font |

How a render is kept safe:

- **Same workspace only.** The job loads every file, the brand kit, its logos and fonts with an explicit
  workspace check; the API checks them with the user's row-level security before saving a project; and a
  database trigger refuses any brand kit, template or project row that names a file (any key ending in
  `asset_id`, including inside the timeline JSON) or a brand kit of another workspace.
- **No shell, no user paths.** FFmpeg runs from an argument list in a private scratch directory; inputs are
  copied there under generated names (`in03.mp4`) and only those names appear in the command.
- **No playlists or network.** Every input is opened with `-protocol_whitelist file` and a fixed list of
  demuxers (MP4/MOV, Matroska/WebM, AVI, PNG/JPEG/WebP/GIF, WAV/MP3/Ogg/FLAC/AAC, SRT), so a file that is
  really an HLS playlist or a concat script is refused instead of reading other files or URLs.
- **No user text in the filter graph.** Text overlays and the watermark are drawn by Pillow into
  transparent PNGs; subtitle files are parsed and written out again without markup (`{\...}` overrides and
  tags are removed); caption styles are built from validated values only.
- **Resource limits.** CPU time, output size and heap size limits, a wall-clock timeout, lower priority,
  a minimal environment (no credentials), and the whole process group is killed if the job is cancelled.

Renders are recorded in `usage_events` as `render_seconds` (for capacity planning; never billing). They count
against the per-user limit on concurrent jobs; there is no separate daily render allowance yet.

### Troubleshooting

- *"FFmpeg is not installed on this worker"*: the worker image predates this feature; rebuild it.
- *"This FFmpeg build cannot burn in subtitles"*: the FFmpeg in use has no libass; use soft subtitles or
  the Debian package.
- *"A file could not be read as audio, video or an image"*: ffprobe refused the file (unsupported or
  disguised format).
- A render's notes (job output `notes`) explain automatic adjustments, such as a crossfade shortened to fit
  a short clip or an audio track that starts after the video ends.

## API

All endpoints are under `/api`, need a session or API key, return 404 for workspaces you are not a member
of, and 403 to viewers for changes.

| Method and path | Purpose |
| --- | --- |
| `GET /creative/presets` | Export presets (`key`, `label`, `aspect`, `width`, `height`, `max_seconds`), quality levels and timeline limits |
| `GET /workspaces/{ws}/brand-kits` | Brand kits, default first |
| `POST /workspaces/{ws}/brand-kits` | Create: `name`, `is_default`, `style`, `logo_light_asset_id`, `logo_dark_asset_id`, `intro_asset_id`, `outro_asset_id`. The first kit becomes the default |
| `GET /brand-kits/{id}`, `PATCH /brand-kits/{id}`, `DELETE /brand-kits/{id}` | Read, change (fields you send; `null` clears a file), delete |
| `POST /brand-kits/{id}/fonts` | Multipart `file` (TTF, OTF or WOFF2, at most 10 MB) and `role` (`heading`, `body`, `caption`); returns the kit and the stored font file |
| `DELETE /brand-kits/{id}/fonts/{asset_id}` | Remove a font from the kit (the file stays in Files) |
| `GET /workspaces/{ws}/video-templates` | Built-in templates (`id` `builtin:<key>`) and the workspace's own, with their `placeholders` and `variables` |
| `POST /workspaces/{ws}/video-templates` | Save a template: `name`, `description`, `preset`, `timeline` |
| `GET /video-templates/{id}`, `PATCH`, `DELETE` | Read (also `builtin:<key>`), change, delete a workspace template |
| `GET /workspaces/{ws}/video-projects` | Projects, most recently changed first |
| `POST /workspaces/{ws}/video-projects` | Create: `name`, `preset`, `brand_kit_id` (an id, `null`, or `"default"`, the default), and either `timeline` or `template_id` with `fills` (`{placeholder: asset_id}`) and `texts` (`{variable: text}`) |
| `GET /video-projects/{id}` | The project, with `problems` (what stops it from rendering) and `revision` |
| `PATCH /video-projects/{id}` | Change `name`, `preset`, `brand_kit_id`, `timeline`; send the `revision` you edited and get 409 `revision_conflict` if someone saved in between |
| `DELETE /video-projects/{id}` | Delete the project (rendered videos stay in Files) |
| `POST /video-projects/{id}/render` | `presets` (up to 4; empty: the project's), `quality` (`draft`, `standard`, `high`), `trim_to_max`; returns `{jobs: [...]}`. Follow them with `GET /jobs/{id}` or `GET /jobs/{id}/events` |
| `GET /video-projects/{id}/renders` | Render jobs of the project |

Jobs can also be submitted directly with `POST /workspaces/{ws}/jobs`:

- `video.render` (`cpu-media`): `{timeline, preset, quality, brand_kit_id, project_id, name, trim_to_max}`.
  Output: `asset_ids`, `preset`, `width`, `height`, `duration_s`, `notes`.
- `image.brand` (`cpu-media`): `{image_asset_id, brand_kit_id, position?}`; output `asset_ids`.
- `image.generate` gains `brand_kit_id` and `brand_logo` (default `true`).

### The timeline

```json
{
  "version": 1,
  "fps": 30,
  "fit": "smart",
  "background": "#000000",
  "clips": [
    {"id": "c1", "asset_id": "…", "in_s": 0.5, "out_s": 4.0},
    {"id": "c2", "asset_id": "…", "transition": {"type": "crossfade", "duration_s": 0.5}, "fit": "crop", "focus_x": 0.3},
    {"id": "c3", "asset_id": "…", "duration_s": 3}
  ],
  "audio": [
    {"id": "vo", "asset_id": "…", "role": "voiceover", "start_s": 0.2},
    {"id": "m", "asset_id": "…", "role": "music", "loop": true, "volume": 0.5, "duck": true, "fade_out_s": 2}
  ],
  "overlays": [{"id": "t1", "text": "Now available", "start_s": 0, "end_s": 3, "position": "top", "size": "l", "background": true}],
  "captions": {"asset_id": "…", "mode": "burn", "offset_s": 0, "language": "eng"},
  "brand": {"watermark": true, "intro": true, "outro": true, "caption_style": true, "fonts": true}
}
```

Images are shown for `duration_s` (default 4 s); for video `duration_s` caps the clip. Audio, overlay and
caption times are relative to the start of the main content (after the brand intro). In a template, a clip,
audio track or captions entry may name a `placeholder` (`[a-z][a-z0-9_]*`) instead of an `asset_id`.
Limits: 60 clips, 8 audio tracks, 30 overlays. Unknown fields are refused.

Audit events: `brand_kit.create`, `brand_kit.update`, `brand_kit.delete`, `brand_kit.font_add`,
`brand_kit.font_remove`, `video_template.create`, `video_template.update`, `video_template.delete`,
`video_project.delete`.

Database isolation test: `tests/sql/rls_creative.sql`. End-to-end test: `backend/tests/e2e/test_creative.py`.
