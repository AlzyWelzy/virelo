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

    @property
    def workflows_dir(self) -> Path:
        return self.comfyui_workflows_dir or _REPO_WORKFLOWS


@lru_cache
def get_media_settings() -> MediaSettings:
    return MediaSettings()
