# SPDX-License-Identifier: AGPL-3.0-or-later
"""Creative pipeline settings, read from environment variables prefixed VIRELO_CREATIVE_."""

from __future__ import annotations

import shutil
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# Bold sans-serif fonts used for text overlays and captions when a brand kit has none. The first that exists
# wins; the backend image installs DejaVu (fonts-dejavu-core).
_FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/Library/Fonts/Arial Bold.ttf",
)


class CreativeSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="VIRELO_CREATIVE_", extra="ignore")

    ffmpeg: str = "ffmpeg"
    ffprobe: str = "ffprobe"
    # Scratch space for one render (inputs, generated overlays, output). Removed when the job ends.
    work_dir: Path | None = None
    # Encoder threads per render; the cpu-media queue runs two renders at a time.
    threads: int = 4
    # Hard limits for one render.
    max_output_seconds: float = 900.0
    max_input_bytes: int = 2 * 1024**3
    max_total_input_bytes: int = 6 * 1024**3
    max_output_bytes: int = 3 * 1024**3
    # Wall-clock limit for one FFmpeg run, and for ffprobe on one input.
    render_timeout_s: float = 3000.0
    probe_timeout_s: float = 30.0
    # Data-size (heap) limit for the FFmpeg process (bytes, 0 = no limit). The container memory limit applies
    # too. RLIMIT_AS is not used: encoder threads reserve far more address space than they use.
    max_memory_bytes: int = 2 * 1024**3
    default_font: Path | None = None

    @property
    def font(self) -> Path | None:
        if self.default_font and self.default_font.is_file():
            return self.default_font
        for c in _FONT_CANDIDATES:
            if Path(c).is_file():
                return Path(c)
        return None

    def ffmpeg_path(self) -> str | None:
        return shutil.which(self.ffmpeg)

    def ffprobe_path(self) -> str | None:
        return shutil.which(self.ffprobe)


@lru_cache
def get_creative_settings() -> CreativeSettings:
    return CreativeSettings()
