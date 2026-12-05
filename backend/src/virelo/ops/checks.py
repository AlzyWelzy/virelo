# SPDX-License-Identifier: AGPL-3.0-or-later
"""Health checks. Each check turns raw facts into Observations; the evaluators are pure functions so the
thresholds are unit-tested without a running stack. `collect()` gathers the facts.

Statuses: ok, warning, critical, and unknown (could not tell, e.g. a service still starting or a data
source down). Unknown never opens or resolves an incident.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from virelo.ops.settings import OpsSettings, ops_settings

log = logging.getLogger("virelo.ops")

RANK = {"unknown": -1, "ok": 0, "warning": 1, "critical": 2}

# Services that must always have a container (independent of the gpu/cpu profile).
CORE_SERVICES = ("postgres", "valkey", "seaweedfs", "temporal", "api", "worker", "web", "admin", "traefik")
# One-shot jobs: exiting with code 0 is their healthy end state.
ONE_SHOT = frozenset({"migrate", "temporal-schema", "temporal-namespace"})
STARTING_TOO_LONG_S = 30 * 60


@dataclass
class Observation:
    component: str
    category: str  # service | endpoint | resource | gpu | queue | jobs | email | backup | alert | ops
    status: str  # ok | warning | critical | unknown
    summary: str
    title: str = ""
    value: float | None = None
    service: str = ""  # compose service a restart would address ("" = restarting would not help)
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Observation:
        return cls(**d)


def worst(statuses: list[str]) -> str:
    return max(statuses, key=lambda s: RANK.get(s, -1)) if statuses else "unknown"


# ---------------------------------------------------------------------------- containers

_UP = re.compile(
    r"^Up\s+(?P<n>an?|About an?|\d+)\s*(?P<unit>second|minute|hour|day|week|month)", re.IGNORECASE
)
_EXIT = re.compile(r"Exited \((?P<code>-?\d+)\)")
_SECS = {"second": 1, "minute": 60, "hour": 3600, "day": 86400, "week": 604800, "month": 2592000}


def uptime_seconds(status: str) -> float | None:
    """Docker's human status ("Up 5 minutes (healthy)", "Up About an hour") to seconds, roughly."""
    m = _UP.match(status.strip())
    if not m:
        return None
    n = m.group("n").lower()
    count = 1 if not n.isdigit() else int(n)
    return float(count * _SECS[m.group("unit").lower()])


def eval_container(service: str, c: dict[str, Any]) -> Observation:
    state, health, status = c.get("state", ""), c.get("health", ""), c.get("status", "")
    comp, title = f"service:{service}", f"Service {service}"
    details = {"container": c.get("name", ""), "state": state, "health": health, "status": status}
    if service in ONE_SHOT:
        m = _EXIT.search(status)
        if state == "exited" and m and m.group("code") == "0":
            return Observation(comp, "service", "ok", "completed", title, details=details)
        if state == "running":
            return Observation(comp, "service", "unknown", "running", title, details=details)
        return Observation(
            comp, "service", "warning", f"one-shot job ended badly: {status}", title, details=details
        )
    if state == "running":
        if health == "unhealthy":
            return Observation(
                comp,
                "service",
                "critical",
                "running but failing its health check",
                title,
                service=service,
                details=details,
            )
        if health == "starting":
            up = uptime_seconds(status)
            if up is not None and up > STARTING_TOO_LONG_S:
                return Observation(
                    comp,
                    "service",
                    "warning",
                    f"still starting after {int(up // 60)} minutes",
                    title,
                    details=details,
                )
            return Observation(comp, "service", "unknown", "starting", title, details=details)
        return Observation(
            comp, "service", "ok", "healthy" if health == "healthy" else "running", title, details=details
        )
    if state == "restarting":
        # Docker is already restarting it in a loop; another restart would not help. Needs a human.
        return Observation(
            comp, "service", "critical", "crash loop: the container keeps restarting", title, details=details
        )
    if state in ("exited", "dead", "created"):
        m = _EXIT.search(status)
        code = f" (exit code {m.group('code')})" if m else ""
        return Observation(
            comp, "service", "critical", f"stopped{code}", title, service=service, details=details
        )
    if state == "paused":
        return Observation(comp, "service", "warning", "paused", title, details=details)
    return Observation(comp, "service", "unknown", f"state {state or '?'}", title, details=details)


def eval_containers(containers: list[dict[str, Any]]) -> list[Observation]:
    by_service: dict[str, list[dict[str, Any]]] = {}
    for c in containers:
        if c.get("oneshot") or not c.get("service"):
            continue
        by_service.setdefault(c["service"], []).append(c)
    out: list[Observation] = []
    for service, cs in sorted(by_service.items()):
        obs = [eval_container(service, c) for c in cs]
        out.append(max(obs, key=lambda o: RANK.get(o.status, -1)))
    for service in CORE_SERVICES:
        if service not in by_service:
            out.append(
                Observation(
                    f"service:{service}",
                    "service",
                    "critical",
                    "no container: the service is not running",
                    f"Service {service}",
                )
            )
    return out


def starting_services(containers: list[dict[str, Any]]) -> set[str]:
    return {
        c["service"] for c in containers if c.get("health") == "starting" or c.get("state") == "restarting"
    }


# ---------------------------------------------------------------------------- endpoints


@dataclass(frozen=True)
class Endpoint:
    name: str
    url: str
    services: tuple[str, ...]  # candidate compose services behind it (profile variants)
    core: bool = False  # probe even when the container list is unavailable
    # Optional on CPU-only installs (VIRELO_GPU_COUNT=0): a failure there is a warning, never a restart.
    gpu_optional: bool = False


def endpoints(s: OpsSettings, core: Any = None) -> list[Endpoint]:
    from virelo.config import get_settings

    c = core or get_settings()
    llm = re.sub(r"/v1/?$", "", c.llm_base_url.rstrip("/"))
    eps = [
        Endpoint("api", f"{s.api_internal_url}/api/health/ready", ("api",), True),
        Endpoint("llm", f"{llm}/health", ("llm", "llm-cpu"), True),
        Endpoint(
            "embed", f"{c.embed_base_url.rstrip('/')}/health", ("embed", "embed-cpu"), gpu_optional=True
        ),
        Endpoint(
            "rerank", f"{c.rerank_base_url.rstrip('/')}/health", ("rerank", "rerank-cpu"), gpu_optional=True
        ),
        Endpoint("searxng", f"{c.searxng_base_url.rstrip('/')}/healthz", ("searxng",)),
        Endpoint("browser", f"{c.browser_base_url.rstrip('/')}/health", ("browser",)),
        Endpoint("egress", f"http://{c.egress_proxy}/health", ("egress",)) if c.egress_proxy else None,
        Endpoint(
            "comfyui", f"{c.comfyui_base_url.rstrip('/')}/system_stats", ("comfyui",), gpu_optional=True
        ),
        Endpoint("speech", f"{c.speech_base_url.rstrip('/')}/health", ("speech",), gpu_optional=True),
        Endpoint("prometheus", f"{s.prometheus_url}/-/ready", ("prometheus",), True),
        Endpoint("loki", f"{s.loki_url}/ready", ("loki",)),
        Endpoint("grafana", f"{s.grafana_url}/api/health", ("grafana",)),
        Endpoint("tempo", f"{s.tempo_url}/ready", ("tempo",)),
    ]
    return [e for e in eps if e is not None]


def pick_service(ep: Endpoint, present: set[str] | None) -> str | None:
    """The deployed compose service behind an endpoint; None = not deployed here, so do not probe."""
    if present is None:
        return ep.services[0] if ep.core else None
    for svc in ep.services:
        if svc in present:
            return svc
    return None


def eval_endpoint(
    ep: Endpoint,
    service: str,
    *,
    ok: bool,
    detail: str,
    latency_ms: float | None,
    starting: set[str],
    optional: bool = False,
) -> Observation:
    """`optional`: the service is optional here (CPU-only install), so a failure is a warning and is never
    answered with an automatic restart."""
    comp, title = f"endpoint:{ep.name}", f"{ep.name} health endpoint"
    details = {"url": ep.url, "latency_ms": latency_ms, "detail": detail[:300]}
    if ok:
        return Observation(
            comp,
            "endpoint",
            "ok",
            f"responding ({latency_ms:.0f} ms)" if latency_ms else "responding",
            title,
            latency_ms,
            service,
            details,
        )
    if service in starting:
        return Observation(
            comp,
            "endpoint",
            "unknown",
            f"not ready yet (service starting): {detail}",
            title,
            service=service,
            details=details,
        )
    if optional:
        return Observation(
            comp,
            "endpoint",
            "warning",
            f"not responding: {detail} (optional on this CPU-only installation)",
            title,
            details=details,
        )
    return Observation(
        comp, "endpoint", "critical", f"not responding: {detail}", title, service=service, details=details
    )


# ---------------------------------------------------------------------------- disk, GPU, backups


def disk_pct(disk: dict[str, Any]) -> float:
    used, free = float(disk["used_bytes"]), float(disk["free_bytes"])
    return 100.0 * used / (used + free) if used + free > 0 else 0.0


def eval_disk(disk: dict[str, Any] | None, s: OpsSettings) -> Observation:
    title = "Data disk (/srv/virelo)"
    if not disk:
        return Observation("disk:data", "resource", "unknown", "disk usage unavailable", title)
    pct = disk_pct(disk)
    free_gb = float(disk["free_bytes"]) / 1024**3
    summary = f"{pct:.1f}% used, {free_gb:.1f} GB free"
    status = "ok"
    if pct >= s.ops_disk_pause_pct:
        status, summary = "critical", summary + f"; new jobs are paused at {s.ops_disk_pause_pct:g}%"
    elif pct >= s.ops_disk_warn_pct:
        status = "warning"
    return Observation("disk:data", "resource", status, summary, title, round(pct, 2), details=dict(disk))


def admission_decision(pct: float | None, currently_paused_by_disk: bool, s: OpsSettings) -> bool | None:
    """Hysteresis for D-11. True = pause, False = resume, None = leave as is."""
    if pct is None:
        return None
    if pct >= s.ops_disk_pause_pct and not currently_paused_by_disk:
        return True
    if pct < s.ops_disk_resume_pct and currently_paused_by_disk:
        return False
    return None


def eval_gpus(gpus: dict[str, dict[str, float]], s: OpsSettings, gpu_count: int) -> list[Observation]:
    if not gpus:
        if gpu_count > 0:
            return [
                Observation(
                    "gpu:metrics", "gpu", "warning", "no GPU metrics from the DCGM exporter", "GPU metrics"
                )
            ]
        return []
    out = []
    for idx in sorted(gpus):
        g = gpus[idx]
        comp, title = f"gpu:{idx}", f"GPU {idx}"
        problems: list[tuple[str, str]] = []
        temp = g.get("temp_c")
        if temp is not None and temp >= s.ops_gpu_temp_crit_c:
            problems.append(("critical", f"temperature {temp:.0f} °C"))
        elif temp is not None and temp >= s.ops_gpu_temp_warn_c:
            problems.append(("warning", f"temperature {temp:.0f} °C"))
        used, free = g.get("mem_used_mib"), g.get("mem_free_mib")
        mem_pct = None
        if used is not None and free is not None and used + free > 0:
            mem_pct = 100.0 * used / (used + free)
            if mem_pct >= s.ops_gpu_mem_warn_pct:
                problems.append(("warning", f"memory {mem_pct:.0f}% used"))
        if g.get("xid"):
            problems.append(("critical", f"XID error {int(g['xid'])} reported by the driver"))
        facts = []
        if temp is not None:
            facts.append(f"{temp:.0f} °C")
        if mem_pct is not None:
            facts.append(f"memory {mem_pct:.0f}%")
        if g.get("util") is not None:
            facts.append(f"util {g['util']:.0f}%")
        if problems:
            status = worst([p[0] for p in problems])
            summary = "; ".join(p[1] for p in problems)
        else:
            status, summary = "ok", ", ".join(facts) or "ok"
        out.append(Observation(comp, "gpu", status, summary, title, mem_pct, details=dict(g)))
    return out


def eval_backup(
    last_success: float | None, now: float, s: OpsSettings, available: bool = True
) -> Observation:
    title = "Backups"
    if not available:
        return Observation("backup", "backup", "unknown", "backup status unavailable", title)
    if last_success is None:
        return Observation(
            "backup", "backup", "warning", "no successful backup yet (sudo ./backup.sh)", title
        )
    age_h = max(0.0, (now - last_success) / 3600)
    summary = f"last successful backup {age_h:.0f} h ago"
    status = "ok"
    if age_h >= s.ops_backup_crit_h:
        status = "critical"
    elif age_h >= s.ops_backup_warn_h:
        status = "warning"
    return Observation("backup", "backup", status, summary, title, round(age_h, 1))


# ---------------------------------------------------------------------------- queues, jobs, email


def eval_queue(
    name: str, *, pollers: int, backlog: int, age_s: float, main: bool, s: OpsSettings
) -> Observation:
    comp, title = f"queue:{name}", f"Task queue {name}"
    details = {"pollers": pollers, "backlog": backlog, "backlog_age_s": round(age_s, 1)}
    if pollers == 0 and (backlog > 0 or main):
        return Observation(
            comp,
            "queue",
            "critical",
            f"no worker is serving this queue ({backlog} tasks waiting)",
            title,
            backlog,
            "worker",
            details,
        )
    if backlog >= s.ops_queue_backlog_warn or (backlog > 0 and age_s >= s.ops_queue_age_warn_s):
        return Observation(
            comp,
            "queue",
            "warning",
            f"{backlog} tasks waiting, oldest {int(age_s // 60)} min",
            title,
            backlog,
            details=details,
        )
    summary = f"{backlog} waiting" if backlog else "idle" if pollers else "no worker (nothing queued)"
    return Observation(comp, "queue", "ok", summary, title, backlog, details=details)


def eval_failures(
    component: str, title: str, counts: dict[str, int], stuck: int, s: OpsSettings
) -> Observation:
    done = counts.get("succeeded", 0) + counts.get("failed", 0)
    failed = counts.get("failed", 0)
    rate = failed / done if done else 0.0
    details = {"last_hour": counts, "stuck": stuck, "failure_rate": round(rate, 3)}
    if failed >= s.ops_job_failure_min_count and rate >= s.ops_job_failure_rate_warn:
        return Observation(
            component,
            "jobs",
            "warning",
            f"{failed} of {done} failed in the last hour",
            title,
            round(rate, 3),
            details=details,
        )
    if stuck:
        return Observation(
            component,
            "jobs",
            "warning",
            f"{stuck} queued for more than {s.ops_job_stuck_min} minutes",
            title,
            round(rate, 3),
            details=details,
        )
    return Observation(
        component,
        "jobs",
        "ok",
        f"{done} finished in the last hour, {failed} failed",
        title,
        round(rate, 3),
        details=details,
    )


def eval_email(failed_24h: int, queued_old: int) -> Observation:
    title = "Email delivery"
    details = {"failed_24h": failed_24h, "queued_over_1h": queued_old}
    if failed_24h or queued_old:
        parts = []
        if failed_24h:
            parts.append(f"{failed_24h} failed in the last 24 h")
        if queued_old:
            parts.append(f"{queued_old} stuck in the outbox")
        return Observation("email", "email", "warning", ", ".join(parts), title, failed_24h, details=details)
    return Observation("email", "email", "ok", "no delivery failures", title, 0, details=details)


def eval_prom_alerts(alerts: list[dict[str, Any]]) -> list[Observation]:
    """Firing Prometheus alerts (GET /api/v1/alerts) that opt in to incidents (label ops_ingest="true").

    The summary comes from the rule's annotations (the ALERTS series carries labels only)."""
    out = []
    for a in alerts:
        m = a.get("labels") or {}
        if m.get("ops_ingest") != "true" or a.get("state") != "firing":
            continue
        name = m.get("alertname", "alert")
        inst = m.get("gpu") or m.get("instance") or m.get("route") or m.get("task_queue") or ""
        comp = f"alert:{name}" + (f":{inst}" if inst else "")
        sev = "critical" if m.get("severity") == "critical" else "warning"
        summary = str((a.get("annotations") or {}).get("summary") or name)[:500]
        out.append(
            Observation(
                comp[:120],
                "alert",
                sev,
                summary,
                f"Prometheus alert {name}",
                service=m.get("restart_service", ""),
                details={"labels": m, "active_at": a.get("activeAt"), "value": a.get("value")},
            )
        )
    return out


# ---------------------------------------------------------------------------- collection (I/O)


async def _get_json(c: httpx.AsyncClient, url: str, **kw: Any) -> Any:
    r = await c.get(url, **kw)
    r.raise_for_status()
    return r.json()


async def recovery_status(c: httpx.AsyncClient, s: OpsSettings) -> dict[str, Any]:
    return await _get_json(
        c, f"{s.recovery_url}/v1/status", headers={"Authorization": f"Bearer {s.recovery_token}"}, timeout=10
    )


async def probe(c: httpx.AsyncClient, url: str, timeout: float) -> tuple[bool, str, float | None]:
    start = time.perf_counter()
    try:
        r = await c.get(url, timeout=timeout)
    except Exception as e:
        return False, f"{type(e).__name__}", None
    ms = (time.perf_counter() - start) * 1000
    if r.status_code >= 400:
        return False, f"HTTP {r.status_code}", ms
    return True, "ok", ms


async def prom_query(c: httpx.AsyncClient, s: OpsSettings, query: str) -> list[dict[str, Any]]:
    data = await _get_json(c, f"{s.prometheus_url}/api/v1/query", params={"query": query}, timeout=8)
    return data["data"]["result"]


GPU_METRICS = {
    "util": "DCGM_FI_DEV_GPU_UTIL",
    "mem_used_mib": "DCGM_FI_DEV_FB_USED",
    "mem_free_mib": "DCGM_FI_DEV_FB_FREE",
    "temp_c": "DCGM_FI_DEV_GPU_TEMP",
    "xid": "DCGM_FI_DEV_XID_ERRORS",
}


async def gpu_facts(c: httpx.AsyncClient, s: OpsSettings) -> dict[str, dict[str, float]]:
    results = await asyncio.gather(*[prom_query(c, s, q) for q in GPU_METRICS.values()])
    gpus: dict[str, dict[str, float]] = {}
    for key, series in zip(GPU_METRICS, results, strict=True):
        for sample in series:
            idx = sample["metric"].get("gpu", "?")
            gpus.setdefault(idx, {})[key] = float(sample["value"][1])
    return gpus


async def temporal_queues() -> list[tuple[str, int, int, float, bool]]:
    """(queue, pollers, backlog, backlog age s, is main queue) for the main and every resource queue."""
    from temporalio.api.enums.v1 import TaskQueueKind, TaskQueueType
    from temporalio.api.taskqueue.v1 import TaskQueue
    from temporalio.api.workflowservice.v1 import DescribeTaskQueueRequest

    from virelo.config import get_settings
    from virelo.jobs.base import QUEUES
    from virelo.temporal_client import get_client

    cs = get_settings()
    client = await get_client()
    wanted = [(cs.temporal_task_queue, TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW, True)]
    wanted += [(q, TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY, False) for q in QUEUES]
    out = []
    for name, ttype, main in wanted:
        resp = await client.workflow_service.describe_task_queue(
            DescribeTaskQueueRequest(
                namespace=cs.temporal_namespace,
                task_queue=TaskQueue(name=name, kind=TaskQueueKind.TASK_QUEUE_KIND_NORMAL),
                task_queue_type=ttype,
                report_stats=True,
            ),
            timeout=timedelta(seconds=5),
        )
        st = resp.stats
        age = (
            st.approximate_backlog_age.ToTimedelta().total_seconds()
            if st.HasField("approximate_backlog_age")
            else 0
        )
        out.append((name, len(resp.pollers), int(st.approximate_backlog_count), float(age), main))
    return out


async def db_facts(s: OpsSettings) -> dict[str, Any]:
    from sqlalchemy import func, select

    from virelo.db import db_session
    from virelo.db.models import EmailOutbox, Job, Run, RunStatus

    now = datetime.now(UTC)
    hour = now - timedelta(hours=1)
    async with db_session(is_admin=True) as sess:
        jobs = dict(
            (
                await sess.execute(
                    select(Job.status, func.count()).where(Job.finished_at > hour).group_by(Job.status)
                )
            ).all()
        )
        stuck_jobs = await sess.scalar(
            select(func.count())
            .select_from(Job)
            .where(
                Job.status == RunStatus.queued, Job.created_at < now - timedelta(minutes=s.ops_job_stuck_min)
            )
        )
        runs = dict(
            (
                await sess.execute(
                    select(Run.status, func.count()).where(Run.finished_at > hour).group_by(Run.status)
                )
            ).all()
        )
        stuck_runs = await sess.scalar(
            select(func.count())
            .select_from(Run)
            .where(
                Run.status.in_([RunStatus.queued, RunStatus.running]),
                Run.created_at < now - timedelta(minutes=s.ops_job_stuck_min),
            )
        )
        email_failed = await sess.scalar(
            select(func.count())
            .select_from(EmailOutbox)
            .where(EmailOutbox.status == "failed", EmailOutbox.created_at > now - timedelta(days=1))
        )
        email_stuck = await sess.scalar(
            select(func.count())
            .select_from(EmailOutbox)
            .where(EmailOutbox.status == "queued", EmailOutbox.created_at < now - timedelta(hours=1))
        )
        durations = (
            await sess.execute(
                select(
                    Job.id, Job.kind, Job.status, func.extract("epoch", Job.finished_at - Job.started_at)
                ).where(
                    Job.finished_at > now - timedelta(seconds=max(120, s.ops_interval_s * 2)),
                    Job.started_at.is_not(None),
                )
            )
        ).all()
    return {
        "jobs": {k.value: v for k, v in jobs.items()},
        "stuck_jobs": int(stuck_jobs or 0),
        "runs": {k.value: v for k, v in runs.items()},
        "stuck_runs": int(stuck_runs or 0),
        "email_failed": int(email_failed or 0),
        "email_stuck": int(email_stuck or 0),
        "job_durations": [(str(i), k, st.value, float(d or 0)) for i, k, st, d in durations],
    }


def local_disk(path: str) -> dict[str, Any] | None:
    import os

    try:
        st = os.statvfs(path)
    except OSError:
        return None
    total = st.f_blocks * st.f_frsize
    return {
        "path": path,
        "total_bytes": total,
        "used_bytes": total - st.f_bfree * st.f_frsize,
        "free_bytes": st.f_bavail * st.f_frsize,
    }


@dataclass
class Collected:
    observations: list[Observation]
    disk_pct: float | None
    job_durations: list[tuple[str, str, str, float]] = field(default_factory=list)


async def collect(
    s: OpsSettings | None = None, transport: httpx.AsyncBaseTransport | None = None
) -> Collected:
    """Run every check. A failing check yields an `unknown` observation, never an exception."""
    from virelo.config import get_settings

    s = s or ops_settings()
    core = get_settings()
    obs: list[Observation] = []
    now = time.time()
    # Every check talks to internal services (recovery, health endpoints, Prometheus): never through a proxy.
    async with httpx.AsyncClient(transport=transport, follow_redirects=False, trust_env=False) as c:
        # Containers, data disk and backups, through the recovery service.
        rec: dict[str, Any] | None = None
        try:
            rec = await recovery_status(c, s)
            obs.append(
                Observation("recovery", "ops", "ok", "recovery controller reachable", "Recovery controller")
            )
        except Exception as e:
            obs.append(
                Observation(
                    "recovery",
                    "ops",
                    "warning",
                    f"recovery controller unreachable ({type(e).__name__}); container states and "
                    "automatic restarts are unavailable",
                    "Recovery controller",
                )
            )
        containers: list[dict[str, Any]] = []
        present: set[str] | None = None
        if rec is not None and not rec.get("docker_error"):
            containers = rec.get("containers") or []
            present = {x["service"] for x in containers if x.get("service")}
            obs.extend(eval_containers(containers))
        elif rec is not None:
            obs.append(
                Observation(
                    "recovery", "ops", "warning", f"Docker API: {rec['docker_error']}", "Recovery controller"
                )
            )
        starting = starting_services(containers)

        disk = (rec or {}).get("disk") or local_disk(s.ops_disk_path)
        disk_obs = eval_disk(disk, s)
        obs.append(disk_obs)
        if rec is not None:
            obs.append(eval_backup((rec.get("backup") or {}).get("last_success"), now, s))
        else:
            obs.append(eval_backup(None, now, s, available=False))

        # HTTP health endpoints.
        eps = [(ep, pick_service(ep, present)) for ep in endpoints(s, core)]
        eps = [(ep, svc) for ep, svc in eps if svc is not None]
        results = await asyncio.gather(*[probe(c, ep.url, s.ops_http_timeout_s) for ep, _ in eps])
        for (ep, svc), (ok, detail, ms) in zip(eps, results, strict=True):
            optional = ep.gpu_optional and core.gpu_count == 0
            obs.append(
                eval_endpoint(
                    ep, svc, ok=ok, detail=detail, latency_ms=ms, starting=starting, optional=optional
                )
            )

        # GPUs and opted-in Prometheus alerts.
        try:
            obs.extend(eval_gpus(await gpu_facts(c, s), s, core.gpu_count))
        except Exception as e:
            obs.append(
                Observation(
                    "gpu:metrics",
                    "gpu",
                    "unknown",
                    f"Prometheus unavailable: {type(e).__name__}",
                    "GPU metrics",
                )
            )
        try:
            alerts = await _get_json(c, f"{s.prometheus_url}/api/v1/alerts", timeout=8)
            obs.extend(eval_prom_alerts(alerts["data"]["alerts"]))
        except Exception as e:  # Prometheus itself is covered by its endpoint check
            log.debug("could not read Prometheus alerts: %s", e)

    # Temporal queues.
    try:
        for name, pollers, backlog, age, main in await temporal_queues():
            obs.append(eval_queue(name, pollers=pollers, backlog=backlog, age_s=age, main=main, s=s))
    except Exception as e:
        obs.append(
            Observation(
                "queue:temporal",
                "queue",
                "unknown",
                f"could not read task queues: {type(e).__name__}",
                "Task queues",
            )
        )

    # Jobs, chat runs, email outbox.
    durations: list[tuple[str, str, str, float]] = []
    try:
        f = await db_facts(s)
        obs.append(eval_failures("jobs", "Background jobs", f["jobs"], f["stuck_jobs"], s))
        obs.append(eval_failures("runs", "Agent runs", f["runs"], f["stuck_runs"], s))
        obs.append(eval_email(f["email_failed"], f["email_stuck"]))
        durations = f["job_durations"]
    except Exception as e:
        obs.append(
            Observation(
                "database",
                "resource",
                "critical",
                f"the monitor cannot query the database: {type(e).__name__}",
                "Database",
            )
        )
    return Collected(obs, disk_obs.value if disk_obs.status != "unknown" else None, durations)
