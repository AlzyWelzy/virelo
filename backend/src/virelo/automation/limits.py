# SPDX-License-Identifier: AGPL-3.0-or-later
"""Hard limits of the automation engine. Enforced in code; an administrator can tune them with environment
variables prefixed VIRELO_AUTOMATION_ (for example VIRELO_AUTOMATION_MAX_NODES=80)."""

from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class AutomationLimits(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="VIRELO_AUTOMATION_", extra="ignore")

    max_nodes: int = 60
    max_edges: int = 150
    # Nodes of one run executing at the same time (parallel branches beyond this wait their turn).
    max_parallel: int = 8
    # `for_each`: items processed by one node, and node executions in a whole run.
    max_loop_items: int = 25
    max_step_executions: int = 300
    # Wall-clock limit of one run, including time spent waiting for approvals and delays.
    max_run_seconds: int = 7 * 24 * 3600
    max_node_timeout_s: int = 3600
    max_retries: int = 5
    max_delay_seconds: int = 7 * 24 * 3600
    max_approval_seconds: int = 7 * 24 * 3600
    # Data sizes
    max_trigger_payload_bytes: int = 64 * 1024
    max_step_output_chars: int = 200_000
    max_template_chars: int = 20_000
    max_render_chars: int = 200_000
    # Admission
    max_active_runs_per_automation: int = 5
    max_active_runs_per_workspace: int = 20
    max_automations_per_workspace: int = 200
    max_emails_per_run: int = 20
    # Webhooks: requests per minute per automation and per client address.
    webhook_per_minute: int = 30
    webhook_per_ip_per_minute: int = 120
    # Schedules may not fire more often than this.
    min_schedule_interval_minutes: int = 5


@lru_cache
def limits() -> AutomationLimits:
    return AutomationLimits()


limits()  # read the environment once at import, outside any workflow sandbox
