# SPDX-License-Identifier: AGPL-3.0-or-later
"""Creative pipeline: timeline rendering with FFmpeg, subtitles, platform presets, brand kits and templates.

- `timeline`: the editable timeline (clips, audio tracks, text overlays, captions) and its validation;
- `presets`: platform export presets (frame size, aspect ratio, maximum duration);
- `templates`: built-in timeline templates with placeholders, and filling them in;
- `subtitles`: SRT/WebVTT parsing, sanitising and shifting;
- `brand`: brand kits applied to prompts, captions, overlays and images (Pillow), font validation (fontTools);
- `ffmpeg`: probing inputs and building the FFmpeg argument list (pure, no shell), and running it with limits;
- `render`: the `video.render` job body (inputs from the same workspace only, output stored as an asset);
- `tools`: the `create_video_edit` agent tool.
"""
