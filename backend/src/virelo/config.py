# SPDX-License-Identifier: AGPL-3.0-or-later
"""Runtime configuration, read from environment variables prefixed VIRELO_."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="VIRELO_", extra="ignore")

    public_url: str = "http://localhost:8080"
    database_url: str = "postgresql+psycopg://virelo_app:virelo@localhost:5432/virelo"
    database_owner_url: str = "postgresql+psycopg://virelo:virelo@localhost:5432/virelo"
    db_app_password: str = ""
    valkey_url: str = "redis://localhost:6379/0"
    temporal_address: str = "localhost:7233"
    temporal_namespace: str = "virelo"
    temporal_task_queue: str = "virelo-main"

    llm_base_url: str = "http://llm:8000/v1"
    llm_model: str = "virelo-chat"
    llm_api_key: str = "local"

    secrets_dir: Path = Path("/run/virelo-secrets")
    models_dir: Path = Path("/models")
    s3_endpoint: str = "http://seaweedfs:8333"

    signup_mode: Literal["approval", "open", "invite"] = "approval"
    session_days: int = 14
    session_secret: str = ""
    initial_admin_email: str = ""
    gpu_count: int = 0

    # Agent limits (enforced in code, not prompts)
    agent_max_tool_calls: int = 12
    agent_max_output_tokens: int = 4096
    agent_request_limit: int = 16

    log_level: str = "INFO"

    @property
    def secure_cookies(self) -> bool:
        return self.public_url.startswith("https://")

    def secret(self, name: str) -> str | None:
        try:
            value = (self.secrets_dir / name).read_text().strip()
        except OSError:
            return None
        return value or None


@lru_cache
def get_settings() -> Settings:
    return Settings()
