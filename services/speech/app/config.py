# SPDX-License-Identifier: AGPL-3.0-or-later
"""Speech service settings, read from environment variables prefixed SPEECH_."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _env(name: str, default: str) -> str:
    return os.environ.get(f"SPEECH_{name}", default)


@dataclass(frozen=True)
class Config:
    device: str = _env("DEVICE", "cuda")
    kokoro_dir: Path = Path(_env("KOKORO_DIR", "/models/hexgrad/Kokoro-82M"))
    whisper_dir: Path = Path(_env("WHISPER_DIR", "/models/mobiuslabsgmbh/faster-whisper-large-v3-turbo"))
    # float16 keeps Whisper accuracy; int8_float16 saves about 0.7 GB of VRAM.
    asr_compute_type: str = _env("ASR_COMPUTE_TYPE", "float16")
    asr_beam_size: int = int(_env("ASR_BEAM_SIZE", "5"))
    # Input bounds: requests over these limits are refused with 413, never truncated silently.
    max_text_chars: int = int(_env("MAX_TEXT_CHARS", "5000"))
    max_audio_seconds: float = float(_env("MAX_AUDIO_SECONDS", "1800"))
    max_upload_bytes: int = int(float(_env("MAX_UPLOAD_MB", "100")) * 1024 * 1024)
    # English pipelines are built at start-up; the others on first use.
    preload_langs: tuple[str, ...] = tuple(x for x in _env("PRELOAD_LANGS", "a,b").split(",") if x)


config = Config()
