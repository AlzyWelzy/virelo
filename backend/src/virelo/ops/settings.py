# SPDX-License-Identifier: AGPL-3.0-or-later
"""Operations settings, read from VIRELO_* environment variables (kept apart from the core Settings)."""

from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class OpsSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="VIRELO_", extra="ignore")

    # Monitor
    ops_enabled: bool = True
    ops_interval_s: int = 60
    ops_http_timeout_s: float = 5.0
    prometheus_url: str = "http://prometheus:9090"
    loki_url: str = "http://loki:3100"
    tempo_url: str = "http://tempo:3200"
    grafana_url: str = "http://grafana:3000"
    api_internal_url: str = "http://api:8000"

    # Recovery controller (separate service with its own restart-only Docker socket proxy)
    recovery_url: str = "http://recovery:8000"
    recovery_token: str = ""
    ops_auto_restart: bool = True
    # A critical service is restarted after this many consecutive failed checks (one check per minute).
    ops_restart_after_failures: int = 2
    # The monitor's own cap per incident, below the recovery service's per-hour limit.
    ops_max_restarts_per_incident: int = 3
    # After a restart of a service, no further automatic restart of it for this long (any incident).
    ops_restart_cooldown_s: int = 300
    # An incident resolves itself after this many consecutive healthy checks.
    ops_resolve_after_ok: int = 2

    # Disk (decision D-11): pause admission of new jobs at 90 %, resume below 85 %.
    ops_disk_warn_pct: float = 80.0
    ops_disk_pause_pct: float = 90.0
    ops_disk_resume_pct: float = 85.0
    # Fallback when the recovery service cannot report the data disk: a path on the same filesystem.
    ops_disk_path: str = "/models"

    # GPUs (DCGM via Prometheus)
    ops_gpu_temp_warn_c: float = 83.0
    ops_gpu_temp_crit_c: float = 90.0
    ops_gpu_mem_warn_pct: float = 98.0

    # Queues and jobs
    ops_queue_backlog_warn: int = 50
    ops_queue_age_warn_s: int = 1800
    ops_job_stuck_min: int = 60
    ops_job_failure_min_count: int = 5
    ops_job_failure_rate_warn: float = 0.5

    # Backups (backup.sh touches /srv/virelo/backups/last-success)
    ops_backup_warn_h: float = 36.0
    ops_backup_crit_h: float = 72.0

    # Alerts to superadmins
    ops_alert_email: bool = True
    ops_alert_email_warnings: bool = False
    ops_alert_reminder_h: float = 6.0
    ops_alert_max_per_hour: int = 12

    # Ops agent (local model only)
    ops_agent_enabled: bool = True

    # Metrics exposed by the worker for Prometheus (internal network only). 0 disables.
    ops_metrics_port: int = 0
    temporal_metrics_bind: str = ""

    # Tracing: OTLP/HTTP to the local Grafana Tempo only. Off unless enabled.
    otel_enabled: bool = False
    otel_endpoint: str = "http://tempo:4318"
    otel_sample_ratio: float = 0.2


@lru_cache
def ops_settings() -> OpsSettings:
    return OpsSettings()
