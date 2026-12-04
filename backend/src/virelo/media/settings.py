# SPDX-License-Identifier: AGPL-3.0-or-later
"""Media service settings, read from environment variables prefixed VIRELO_ (like virelo.config)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# In a source checkout the templates live in services/comfyui/workflows (backend/src/virelo/media -> repo).
_REPO_WORKFLOWS = Path(__file__).resolve().parents[4] / "services" / "comfyui" / "workflows"


class MediaSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="VIRELO_", extra="ignore")

    comfyui_url: str = "http://comfyui:8188"
    speech_url: str = "http://speech:8000"
    # Directory with the API-format workflow templates and their .params.json sidecars. In containers,
    # mount services/comfyui/workflows here; unset, the source checkout's copy is used.
    comfyui_workflows_dir: Path | None = None
    # Longest a single ComfyUI job may take, queue time included (video on an L4 takes minutes).
    comfyui_job_timeout: float = 1800.0
    comfyui_poll_interval: float = 1.0
    speech_timeout: float = 600.0
    # Qwen3-TTS is loaded on demand next to ComfyUI on the media GPU. When the speech service reports too
    # little free GPU memory, a speech job waits and retries for up to this long (heartbeating) before it
    # fails with a retryable error.
    speech_qwen_wait_s: float = 300.0
    # ... and, if ComfyUI is idle, first asks it to unload its cached models (they reload on its next job).
    speech_qwen_free_comfyui: bool = True
    # Voice profiles: require a spoken consent recording (checked with Whisper) for every new profile, and
    # how closely its transcript must match the consent phrase (0..1, word-level).
    voice_require_spoken_consent: bool = False
    voice_consent_min_similarity: float = 0.8

    @property
    def workflows_dir(self) -> Path:
        return self.comfyui_workflows_dir or _REPO_WORKFLOWS


@lru_cache
def get_media_settings() -> MediaSettings:
    return MediaSettings()
