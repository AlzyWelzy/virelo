# SPDX-License-Identifier: AGPL-3.0-or-later
"""Prometheus metrics published by the worker (ops monitor results, job durations) and the Temporal SDK
runtime metrics. Both listen on the internal backend network only; no host port is published."""

from __future__ import annotations

import logging
from functools import lru_cache

from prometheus_client import Counter, Gauge, Histogram, start_http_server

from virelo.ops.checks import RANK, Observation
from virelo.ops.settings import ops_settings

log = logging.getLogger("virelo.ops")

COMPONENT = Gauge(
    "virelo_ops_component_status",
    "Component status: -1 unknown, 0 ok, 1 warning, 2 critical",
    ["component", "category"],
)
INCIDENTS = Gauge("virelo_ops_incidents_open", "Open incidents", ["severity"])
DISK = Gauge("virelo_ops_disk_used_percent", "Used space on the data disk (/srv/virelo), percent")
PAUSED = Gauge("virelo_ops_jobs_admission_paused", "1 while admission of new jobs is paused")
LAST_CYCLE = Gauge("virelo_ops_last_cycle_timestamp_seconds", "Unix time of the last completed ops cycle")
RESTARTS = Counter("virelo_ops_restarts", "Restart requests to the recovery service", ["service", "result"])
JOB_SECONDS = Histogram(
    "virelo_job_duration_seconds",
    "Background job run time (start to finish)",
    ["kind", "status"],
    buckets=(1, 5, 15, 30, 60, 120, 300, 600, 1200, 1800, 3600, 7200),
)

_seen_components: set[tuple[str, str]] = set()


def publish(
    observations: list[Observation],
    open_by_severity: dict[str, int],
    disk_pct: float | None,
    paused: bool,
    now: float,
) -> None:
    current = set()
    for o in observations:
        COMPONENT.labels(o.component, o.category).set(RANK.get(o.status, -1))
        current.add((o.component, o.category))
    for gone in _seen_components - current:
        try:
            COMPONENT.remove(*gone)
        except KeyError:
            pass
    _seen_components.clear()
    _seen_components.update(current)
    for sev in ("warning", "critical"):
        INCIDENTS.labels(sev).set(open_by_severity.get(sev, 0))
    if disk_pct is not None:
        DISK.set(disk_pct)
    PAUSED.set(1 if paused else 0)
    LAST_CYCLE.set(now)


_job_seen: dict[str, float] = {}


def observe_jobs(durations: list[tuple[str, str, str, float]] | list[list], now: float) -> None:
    """Feed finished jobs into the histogram once each (the monitor sees each job in two cycles)."""
    for job_id, kind, status, seconds in durations:
        if job_id in _job_seen:
            continue
        _job_seen[str(job_id)] = now
        JOB_SECONDS.labels(str(kind), str(status)).observe(float(seconds))
    for k, t in list(_job_seen.items()):
        if now - t > 900:
            _job_seen.pop(k, None)


def start_metrics_server() -> None:
    port = ops_settings().ops_metrics_port
    if port:
        start_http_server(port, addr="0.0.0.0")
        log.info("ops metrics on :%d", port)


@lru_cache
def temporal_runtime():
    """A Temporal runtime exporting SDK metrics (activity/workflow latency, failures) for Prometheus, if
    VIRELO_TEMPORAL_METRICS_BIND is set (worker only)."""
    bind = ops_settings().temporal_metrics_bind
    if not bind:
        return None
    from temporalio.runtime import PrometheusConfig, Runtime, TelemetryConfig

    return Runtime(
        telemetry=TelemetryConfig(metrics=PrometheusConfig(bind_address=bind, durations_as_seconds=True))
    )
