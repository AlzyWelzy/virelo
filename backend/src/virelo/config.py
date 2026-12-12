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
    s3_access_key: str = ""
    s3_secret_key: str = ""
    s3_bucket: str = "virelo"
    max_upload_bytes: int = 5 * 1024**3  # per file
    upload_part_bytes: int = 32 * 1024**2  # stays well under the 100 MB per-request proxy limit

    embed_base_url: str = "http://embed:80"
    rerank_base_url: str = "http://rerank:80"
    # Fill-in-the-middle autocomplete model server (vLLM, GPU 0 beside the chat model); empty: not installed.
    coder_base_url: str = "http://coder:8000/v1"
    # Model gateway (docs/MODEL_GATEWAY.md): concurrent requests per upstream, and per user per upstream.
    gateway_slots_llm: int = 24
    gateway_slots_coder: int = 16
    gateway_slots_embed: int = 8
    gateway_slots_rerank: int = 8
    gateway_slots_per_user: int = 6
    gateway_max_body_mb: int = 32
    # Wrong API keys one address may send per minute before the gateway answers 429.
    gateway_bad_key_limit: int = 30
    # Keep the request log (metadata only) this many days.
    gateway_log_days: int = 30
    comfyui_base_url: str = "http://comfyui:8188"
    speech_base_url: str = "http://speech:8000"
    searxng_base_url: str = "http://searxng:8080"
    browser_base_url: str = "http://browser:8000"
    # Coding platform (docs/CODING.md). sandboxd is the only component that creates sandboxes.
    sandboxd_url: str = "http://sandboxd:8000"
    # May projects give their sandbox internet access? Off by default; each project must also opt in.
    coding_allow_network: bool = False
    # Coding sessions with no activity for this many days are archived (worktree removed, branch and checkpoints
    # kept) by the nightly maintenance; 0 keeps them (docs/CODING_SESSIONS.md#cleanup).
    coding_session_idle_days: int = 30
    # GitHub integration (personal access tokens, push, pull requests). Optional and off by default.
    github_enabled: bool = False
    github_api_url: str = "https://api.github.com"
    # The egress proxy (docs/security.md#egress-proxy) that every SSRF-guarded outbound connection goes through,
    # as host:port. Empty = connect directly (development and tests). Set in compose.yaml.
    egress_proxy: str = ""
    # Comma-separated resource queues this worker serves; empty = all.
    worker_queues: str = ""

    # Community Hub (docs/COMMUNITY_HUB.md). No index is configured by default: there is no central service.
    hub_default_index_url: str = ""
    hub_publisher_name: str = (
        ""  # name shown on packages this installation signs (default "Virelo at <host>")
    )
    hub_max_package_bytes: int = 50 * 1024**2
    hub_max_index_bytes: int = 5 * 1024**2
    hub_refresh_hours: int = 6  # how often enabled Hub indexes are re-fetched; 0 = only on request

    # Where the visitor's address (rate limits, audit log) comes from (docs/cloudflare-tunnel.md#client-ip):
    # "cloudflare": CF-Connecting-IP (only safe when every request arrives through a Cloudflare tunnel);
    # "x-forwarded-for": the right-most X-Forwarded-For address that is not a trusted proxy;
    # "direct": the address Traefik itself saw.
    client_ip_source: Literal["cloudflare", "x-forwarded-for", "direct"] = "cloudflare"
    # Proxies whose X-Forwarded-For entries are skipped ("x-forwarded-for" mode): the host's own reverse proxy
    # (loopback) and Docker's networks, where Traefik sees connections to the published port coming from.
    trusted_proxies: str = "127.0.0.0/8,::1/128,172.16.0.0/12"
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
