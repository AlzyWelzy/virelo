# SPDX-License-Identifier: AGPL-3.0-or-later
"""Health-check evaluators and the collector, without a running stack."""

from __future__ import annotations

import time

import httpx
import pytest

from virelo.ops import checks
from virelo.ops.checks import Observation
from virelo.ops.settings import OpsSettings

S = OpsSettings(recovery_token="t" * 40)


def c(service, state="running", health="healthy", status=None, oneshot=False):
    return {
        "service": service,
        "name": f"virelo-{service}-1",
        "state": state,
        "health": health,
        "status": status or ("Up 2 hours" + (f" ({health})" if health else "")),
        "oneshot": oneshot,
    }


# ---------------------------------------------------------------------------- containers


@pytest.mark.parametrize(
    ("status", "seconds"),
    [
        ("Up 5 minutes (healthy)", 300),
        ("Up About a minute", 60),
        ("Up About an hour (health: starting)", 3600),
        ("Up 2 hours", 7200),
        ("Up 3 days", 259200),
        ("Up Less than a second", None),
        ("Exited (0) 2 hours ago", None),
    ],
)
def test_uptime_parse(status, seconds):
    assert checks.uptime_seconds(status) == seconds


def test_container_states():
    assert checks.eval_container("api", c("api")).status == "ok"
    o = checks.eval_container("api", c("api", health="unhealthy"))
    assert o.status == "critical" and o.service == "api"  # restart may help
    o = checks.eval_container("api", c("api", state="exited", health="", status="Exited (137) 1 minute ago"))
    assert o.status == "critical" and "137" in o.summary and o.service == "api"
    o = checks.eval_container("api", c("api", state="restarting", health=""))
    assert o.status == "critical" and o.service == ""  # crash loop: a restart would not help
    starting = checks.eval_container(
        "llm", c("llm", health="starting", status="Up 3 minutes (health: starting)")
    )
    assert starting.status == "unknown"
    slow = checks.eval_container("llm", c("llm", health="starting", status="Up 2 hours (health: starting)"))
    assert slow.status == "warning"
    assert checks.eval_container("grafana", c("grafana", health="")).status == "ok"


def test_one_shot_jobs():
    done = c("migrate", state="exited", health="", status="Exited (0) 3 hours ago")
    assert checks.eval_container("migrate", done).status == "ok"
    bad = c("migrate", state="exited", health="", status="Exited (1) 3 hours ago")
    o = checks.eval_container("migrate", bad)
    assert o.status == "warning" and o.service == ""


def test_missing_core_services_are_critical_and_worst_container_wins():
    obs = checks.eval_containers(
        [c("api"), c("api", health="unhealthy"), c("worker"), c("x", oneshot=True), {"service": ""}]
    )
    by = {o.component: o for o in obs}
    assert by["service:api"].status == "critical"
    assert by["service:postgres"].status == "critical" and "no container" in by["service:postgres"].summary
    assert "service:x" not in by


# ---------------------------------------------------------------------------- endpoints


def test_endpoint_service_selection():
    eps = {e.name: e for e in checks.endpoints(S)}
    assert checks.pick_service(eps["llm"], {"llm-cpu", "api"}) == "llm-cpu"
    assert checks.pick_service(eps["embed"], {"api"}) is None  # not deployed: not probed
    assert checks.pick_service(eps["llm"], None) == "llm"  # container list unavailable: probe core ones
    assert checks.pick_service(eps["searxng"], None) is None
    assert eps["llm"].url == "http://llm:8000/health"


def test_endpoint_eval():
    ep = checks.Endpoint("llm", "http://llm:8000/health", ("llm",))
    ok = checks.eval_endpoint(ep, "llm", ok=True, detail="ok", latency_ms=12.0, starting=set())
    assert ok.status == "ok" and ok.value == 12.0
    down = checks.eval_endpoint(ep, "llm", ok=False, detail="ConnectError", latency_ms=None, starting=set())
    assert down.status == "critical" and down.service == "llm"
    loading = checks.eval_endpoint(ep, "llm", ok=False, detail="HTTP 503", latency_ms=3, starting={"llm"})
    assert loading.status == "unknown"


def test_media_and_embedding_endpoints_are_optional_on_cpu_only_installs():
    eps = {e.name: e for e in checks.endpoints(S)}
    assert eps["comfyui"].url == "http://comfyui:8188/system_stats"
    assert eps["speech"].url == "http://speech:8000/health"
    assert eps["embed"].url == "http://embed:80/health" and eps["rerank"].url == "http://rerank:80/health"
    assert all(eps[n].gpu_optional for n in ("comfyui", "speech", "embed", "rerank"))
    assert not eps["llm"].gpu_optional and not eps["api"].gpu_optional
    # Not deployed (CPU profile has no comfyui/speech): not probed at all.
    assert checks.pick_service(eps["comfyui"], {"api", "llm-cpu"}) is None
    # Deployed but failing on a CPU-only install: a warning, and no automatic restart.
    o = checks.eval_endpoint(
        eps["speech"],
        "speech",
        ok=False,
        detail="ConnectError",
        latency_ms=None,
        starting=set(),
        optional=True,
    )
    assert o.status == "warning" and o.service == "" and "optional" in o.summary


# ---------------------------------------------------------------------------- disk, GPU, backups


def disk(pct):
    total = 1000 * 1024**3
    used = int(total * pct / 100)
    return {"used_bytes": used, "free_bytes": total - used, "total_bytes": total}


def test_disk_thresholds():
    assert checks.eval_disk(disk(50), S).status == "ok"
    assert checks.eval_disk(disk(82), S).status == "warning"
    o = checks.eval_disk(disk(91), S)
    assert o.status == "critical" and "paused" in o.summary and o.value == pytest.approx(91, abs=0.1)
    assert checks.eval_disk(None, S).status == "unknown"


def test_admission_hysteresis():
    d = checks.admission_decision
    assert d(91, False, S) is True  # pause at 90 %
    assert d(91, True, S) is None  # already paused
    assert d(88, True, S) is None  # between 85 and 90: stay paused
    assert d(84.9, True, S) is False  # resume below 85 %
    assert d(84.9, False, S) is None
    assert d(None, True, S) is None  # unknown disk: change nothing


def test_gpus():
    gpus = {
        "0": {"temp_c": 70, "mem_used_mib": 20000, "mem_free_mib": 4000, "util": 90, "xid": 0},
        "1": {"temp_c": 91, "mem_used_mib": 23900, "mem_free_mib": 100, "xid": 0},
        "2": {"temp_c": 60, "xid": 79},
    }
    by = {o.component: o for o in checks.eval_gpus(gpus, S, 3)}
    assert by["gpu:0"].status == "ok" and "70 °C" in by["gpu:0"].summary
    assert by["gpu:1"].status == "critical" and "memory" in by["gpu:1"].summary
    assert by["gpu:2"].status == "critical" and "XID error 79" in by["gpu:2"].summary
    assert checks.eval_gpus({}, S, 2)[0].status == "warning"
    assert checks.eval_gpus({}, S, 0) == []


def test_backup_freshness():
    now = time.time()
    assert checks.eval_backup(now - 3600, now, S).status == "ok"
    assert checks.eval_backup(now - 40 * 3600, now, S).status == "warning"
    assert checks.eval_backup(now - 80 * 3600, now, S).status == "critical"
    assert checks.eval_backup(None, now, S).status == "warning"
    assert checks.eval_backup(None, now, S, available=False).status == "unknown"


# ---------------------------------------------------------------------------- queues, jobs, email, alerts


def test_queues():
    q = checks.eval_queue
    assert q("virelo-main", pollers=0, backlog=0, age_s=0, main=True, s=S).status == "critical"
    assert q("gpu1-media", pollers=0, backlog=0, age_s=0, main=False, s=S).status == "ok"
    starved = q("gpu1-media", pollers=0, backlog=3, age_s=60, main=False, s=S)
    assert starved.status == "critical" and starved.service == "worker"
    assert q("cpu-default", pollers=2, backlog=60, age_s=10, main=False, s=S).status == "warning"
    assert q("cpu-default", pollers=2, backlog=2, age_s=3600, main=False, s=S).status == "warning"
    assert q("cpu-default", pollers=2, backlog=2, age_s=10, main=False, s=S).status == "ok"


def test_job_failures():
    f = checks.eval_failures
    assert f("jobs", "Jobs", {"succeeded": 10, "failed": 1}, 0, S).status == "ok"
    assert f("jobs", "Jobs", {"succeeded": 2, "failed": 3}, 0, S).status == "ok"  # too few to judge
    assert f("jobs", "Jobs", {"succeeded": 4, "failed": 6}, 0, S).status == "warning"
    assert f("jobs", "Jobs", {}, 2, S).status == "warning"


def test_email():
    assert checks.eval_email(0, 0).status == "ok"
    assert checks.eval_email(2, 1).status == "warning"


def test_prometheus_alerts_opt_in_only():
    alerts = [
        {
            "labels": {"alertname": "VireloGpuXid", "severity": "critical", "ops_ingest": "true", "gpu": "1"},
            "annotations": {"summary": "GPU 1 reported XID error 79"},
            "state": "firing",
        },
        {"labels": {"alertname": "VireloDiskFull", "severity": "critical"}, "state": "firing"},
        {"labels": {"alertname": "X", "ops_ingest": "true"}, "state": "pending"},
    ]
    obs = checks.eval_prom_alerts(alerts)
    assert [o.component for o in obs] == ["alert:VireloGpuXid:1"] and obs[0].status == "critical"
    assert obs[0].summary == "GPU 1 reported XID error 79" and obs[0].service == ""


def test_observation_round_trip():
    o = Observation("a", "b", "ok", "s", "t", 1.5, "svc", {"k": [1]})
    assert Observation.from_dict(o.to_dict()) == o


# ---------------------------------------------------------------------------- collector


async def test_collect_with_fake_services(monkeypatch):
    now = time.time()
    containers = [c(s) for s in checks.CORE_SERVICES] + [c("llm", health="unhealthy"), c("prometheus")]
    status = {
        "containers": containers,
        "docker_error": "",
        "disk": disk(40),
        "backup": {"last_success": now - 60},
    }

    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if url.endswith("/v1/status"):
            assert req.headers["authorization"] == f"Bearer {S.recovery_token}"
            return httpx.Response(200, json=status)
        if "llm:8000/health" in url:
            return httpx.Response(503)
        if url.endswith("/api/v1/alerts"):
            alert = {"labels": {"alertname": "VireloLlmBacklog", "ops_ingest": "true"}, "state": "firing"}
            return httpx.Response(200, json={"data": {"alerts": [alert]}})
        if "/api/v1/query" in url:
            q = req.url.params["query"]
            if q == "DCGM_FI_DEV_GPU_TEMP":
                return httpx.Response(
                    200, json={"data": {"result": [{"metric": {"gpu": "0"}, "value": [0, "65"]}]}}
                )
            return httpx.Response(200, json={"data": {"result": []}})
        return httpx.Response(200, json={})

    async def queues():
        return [("virelo-main", 1, 0, 0.0, True), ("gpu1-media", 1, 0, 0.0, False)]

    async def facts(_s):
        return {
            "jobs": {"succeeded": 3},
            "stuck_jobs": 0,
            "runs": {},
            "stuck_runs": 0,
            "email_failed": 0,
            "email_stuck": 0,
            "job_durations": [("j1", "knowledge.ingest", "succeeded", 4.2)],
        }

    monkeypatch.setattr(checks, "temporal_queues", queues)
    monkeypatch.setattr(checks, "db_facts", facts)
    out = await checks.collect(S, transport=httpx.MockTransport(handler))
    by = {o.component: o for o in out.observations}
    assert by["recovery"].status == "ok"
    assert by["service:llm"].status == "critical"
    assert by["endpoint:llm"].status == "critical" and by["endpoint:llm"].service == "llm"
    assert by["endpoint:api"].status == "ok" and by["endpoint:prometheus"].status == "ok"
    assert "endpoint:embed" not in by  # not deployed
    assert by["disk:data"].status == "ok" and out.disk_pct == pytest.approx(40, abs=0.1)
    assert by["backup"].status == "ok" and by["gpu:0"].status == "ok"
    assert by["queue:virelo-main"].status == "ok" and by["jobs"].status == "ok"
    assert out.job_durations == [("j1", "knowledge.ingest", "succeeded", 4.2)]
    assert by["alert:VireloLlmBacklog"].status == "warning"


async def test_collect_survives_everything_down(monkeypatch):
    def handler(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=req)

    async def boom(*_a):
        raise RuntimeError("no")

    monkeypatch.setattr(checks, "temporal_queues", boom)
    monkeypatch.setattr(checks, "db_facts", boom)
    out = await checks.collect(S, transport=httpx.MockTransport(handler))
    by = {o.component: o for o in out.observations}
    assert by["recovery"].status == "warning"
    assert by["endpoint:api"].status == "critical"  # core endpoints are still probed
    assert by["backup"].status == "unknown"
    assert by["queue:temporal"].status == "unknown"
    assert by["database"].status == "critical"
