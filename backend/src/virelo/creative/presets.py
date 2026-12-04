# SPDX-License-Identifier: AGPL-3.0-or-later
"""Export presets: frame size, aspect ratio and the longest video each platform accepts.

The maximum durations follow the platforms' published limits for ordinary accounts at the time of writing;
they are conservative so an export is accepted without re-encoding. A render longer than its preset's limit
fails with a clear message unless `trim_to_max` is set, in which case it is cut at the limit.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Literal

Aspect = Literal["16:9", "9:16", "1:1", "4:5"]


@dataclass(frozen=True)
class Preset:
    key: str
    label: str
    aspect: Aspect
    width: int
    height: int
    max_seconds: float | None  # None: only the installation-wide limit applies

    def public(self) -> dict:
        return asdict(self)


PRESETS: dict[str, Preset] = {
    p.key: p
    for p in (
        Preset("landscape", "Landscape 16:9 (1080p)", "16:9", 1920, 1080, None),
        Preset("vertical", "Vertical 9:16 (1080p)", "9:16", 1080, 1920, None),
        Preset("square", "Square 1:1", "1:1", 1080, 1080, None),
        Preset("portrait", "Portrait 4:5", "4:5", 1080, 1350, None),
        Preset("youtube", "YouTube", "16:9", 1920, 1080, None),
        Preset("youtube_shorts", "YouTube Shorts", "9:16", 1080, 1920, 180),
        Preset("tiktok", "TikTok", "9:16", 1080, 1920, 600),
        Preset("instagram_reels", "Instagram Reels", "9:16", 1080, 1920, 180),
        Preset("instagram_feed", "Instagram feed (4:5)", "4:5", 1080, 1350, 60),
        Preset("instagram_square", "Instagram feed (1:1)", "1:1", 1080, 1080, 60),
        Preset("linkedin", "LinkedIn", "16:9", 1920, 1080, 600),
        Preset("x", "X (Twitter)", "16:9", 1280, 720, 140),
        Preset("draft", "Draft 16:9 (360p, quick check)", "16:9", 640, 360, None),
    )
}

PresetName = Literal[
    "landscape",
    "vertical",
    "square",
    "portrait",
    "youtube",
    "youtube_shorts",
    "tiktok",
    "instagram_reels",
    "instagram_feed",
    "instagram_square",
    "linkedin",
    "x",
    "draft",
]

# Encoder settings: x264 preset and constant rate factor.
QUALITY: dict[str, tuple[str, int]] = {
    "draft": ("veryfast", 28),
    "standard": ("medium", 21),
    "high": ("slow", 18),
}
Quality = Literal["draft", "standard", "high"]
