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

    # Qwen3-TTS (second engine). It runs in a separate worker process that is started on the first request
    # and stopped after `qwen_idle_seconds` without one, which returns all of its GPU memory.
    qwen_enabled: bool = _env("QWEN_ENABLED", "true").lower() in ("1", "true", "yes", "on")
    qwen_dir: Path = Path(_env("QWEN_DIR", "/models/Qwen"))
    qwen_python: str = _env("QWEN_PYTHON", "/opt/qwen/bin/python")
    # Model size for preset speakers and voice cloning ("0.6b" or "1.7b"). Voice design exists only as 1.7B.
    qwen_size: str = _env("QWEN_SIZE", "1.7b").lower()
    qwen_idle_seconds: float = float(_env("QWEN_IDLE_SECONDS", "300"))
    # Extra free GPU memory required on top of a variant's estimated need before it is loaded.
    qwen_vram_margin_mb: int = int(_env("QWEN_VRAM_MARGIN_MB", "512"))
    # Per-variant overrides of the estimated need, e.g. "1.7b-design=7000,0.6b-clone=4000".
    qwen_vram_mb: str = _env("QWEN_VRAM_MB", "")
    qwen_max_text_chars: int = int(_env("QWEN_MAX_TEXT_CHARS", "2000"))
    # Codec frames at 12.5 per second: 4096 is about 5.5 minutes of audio.
    qwen_max_new_tokens: int = int(_env("QWEN_MAX_NEW_TOKENS", "4096"))
    qwen_timeout: float = float(_env("QWEN_TIMEOUT", "600"))
    # How long a request waits for the engine while another Qwen3-TTS request runs.
    qwen_queue_timeout: float = float(_env("QWEN_QUEUE_TIMEOUT", "300"))
    clone_ref_min_seconds: float = float(_env("CLONE_REF_MIN_SECONDS", "3"))
    clone_ref_max_seconds: float = float(_env("CLONE_REF_MAX_SECONDS", "60"))

    # Speech to text: "whisper" (default, resident) or "qwen3" (Qwen3-ASR-1.7B in the Qwen worker process, on
    # demand; more accurate, above all in Hindi). A request may also ask for an engine. When Qwen3-ASR cannot
    # take a request (not installed, not enough free GPU memory, busy, a language it does not know), Whisper
    # transcribes it instead unless asr_fallback is off.
    asr_engine: str = _env("ASR_ENGINE", "whisper").lower()
    asr_fallback: bool = _env("ASR_FALLBACK", "true").lower() in ("1", "true", "yes", "on")
    qwen_asr_enabled: bool = _env("QWEN_ASR_ENABLED", "true").lower() in ("1", "true", "yes", "on")
    # Longest segment (subtitle cue) handed to Qwen3-ASR; voice activity detection cuts at pauses first.
    qwen_asr_segment_seconds: float = float(_env("QWEN_ASR_SEGMENT_SECONDS", "20"))
    # Silence added before and after each segment. Cut tightly at the speech, Qwen3-ASR writes worse (numbers
    # spelt out, more errors); with 1 s it matched or beat whole clips in all four languages measured.
    qwen_asr_pad_seconds: float = float(_env("QWEN_ASR_PAD_SECONDS", "1.0"))
    qwen_asr_batch: int = int(_env("QWEN_ASR_BATCH", "8"))
    qwen_asr_max_new_tokens: int = int(_env("QWEN_ASR_MAX_NEW_TOKENS", "1024"))
    # How long a transcription waits for the Qwen worker (busy with speech synthesis) before using Whisper.
    qwen_asr_queue_timeout: float = float(_env("QWEN_ASR_QUEUE_TIMEOUT", "30"))


config = Config()
