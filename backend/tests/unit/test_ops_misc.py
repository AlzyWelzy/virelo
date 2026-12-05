# SPDX-License-Identifier: AGPL-3.0-or-later
"""Job admission pause (D-11), the recovery client, tracing safety, metrics."""

from __future__ import annotations

import json

import httpx
import pytest
from fastapi import HTTPException

from virelo.db.models import SystemSetting
from virelo.ops import admission, metrics, remediation, tracing
from virelo.ops.checks import Observation
from virelo.ops.settings import OpsSettings


class FakeSession:
    def __init__(self, value=None):
        self.row = SystemSetting(key=admission.ADMISSION_KEY, value=value) if value is not None else None

    async def get(self, _model, _key, **_kw):
        return self.row

    def add(self, row):
        self.row = row


# ---------------------------------------------------------------------------- admission


async def test_admission_open_by_default():
    await admission.check_admission(FakeSession())
    await admission.check_admission(FakeSession({"paused": False}))


async def test_admission_paused_by_disk_has_clear_message():
    with pytest.raises(HTTPException) as e:
        await admission.check_admission(FakeSession({"paused": True, "source": "disk", "disk_pct": 92.4}))
    assert e.value.status_code == 503 and "disk" in e.value.detail and "92.4" in e.value.detail


async def test_admission_paused_by_admin():
    with pytest.raises(HTTPException) as e:
        await admission.check_admission(FakeSession({"paused": True, "source": "admin", "reason": "upgrade"}))
    assert e.value.status_code == 503 and "upgrade" in e.value.detail


async def test_set_admission_round_trip():
    s = FakeSession()
    v = await admission.set_admission(s, paused=True, source="disk", disk_pct=91.26, reason="x")
    assert v["paused"] and v["disk_pct"] == 91.3 and s.row.value == v
    assert (await admission.admission_state(s))["source"] == "disk"


async def test_jobs_admit_honours_the_pause():
    from virelo.jobs import service

    with pytest.raises(HTTPException) as e:
        await service.admit(FakeSession({"paused": True, "source": "disk", "disk_pct": 95}), None, "x", None)
    assert e.value.status_code == 503


# ---------------------------------------------------------------------------- recovery client


async def test_call_recovery_requests_and_results():
    seen = {}
    s = OpsSettings(recovery_token="k" * 40, recovery_url="http://recovery:8000")

    def handler(req: httpx.Request) -> httpx.Response:
        seen["auth"] = req.headers["authorization"]
        seen["body"] = json.loads(req.content)
        if seen["body"]["service"] == "api":
            return httpx.Response(200, json={"result": "restarted", "message": "ok", "restarts_last_hour": 1})
        if seen["body"]["service"] == "llm":
            return httpx.Response(409, json={"result": "rate_limited", "message": "3 times"})
        return httpx.Response(401, json={"detail": "unauthorized"})

    t = httpx.MockTransport(handler)
    out = await remediation.call_recovery("api", reason="r", requested_by="auto", s=s, transport=t)
    assert out["result"] == "restarted" and seen["auth"] == "Bearer " + "k" * 40
    assert seen["body"] == {
        "service": "api",
        "reason": "r",
        "requested_by": "auto",
        "incident_id": "",
        "allow_protected": False,
    }
    assert (await remediation.call_recovery("llm", reason="", requested_by="auto", s=s, transport=t))[
        "result"
    ] == "rate_limited"
    assert (await remediation.call_recovery("x", reason="", requested_by="auto", s=s, transport=t))[
        "result"
    ] == "unavailable"


async def test_call_recovery_without_token_or_reachability():
    out = await remediation.call_recovery(
        "api", reason="", requested_by="auto", s=OpsSettings(recovery_token="")
    )
    assert out["result"] == "unavailable" and "token" in out["message"]

    def down(req):
        raise httpx.ConnectError("no", request=req)

    s = OpsSettings(recovery_token="k" * 40)
    out = await remediation.call_recovery(
        "api", reason="", requested_by="auto", s=s, transport=httpx.MockTransport(down)
    )
    assert out["result"] == "unavailable"


# ---------------------------------------------------------------------------- tracing


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        ("http://tempo:4318", True),
        ("http://localhost:4318", True),
        ("http://127.0.0.1:4318", True),
        ("http://10.0.0.5:4318", True),
        ("https://otlp.example.com", False),
        ("http://tempo.example.com:4318", False),
        ("http://8.8.8.8:4318", False),
        ("ftp://tempo", False),
        ("tempo:4318", False),
    ],
)
def test_tracing_endpoint_must_be_local(url, ok):
    assert tracing.endpoint_is_local(url) is ok


def test_tracing_off_by_default_and_refuses_remote(monkeypatch):
    for k in ("VIRELO_OTEL_ENABLED", "VIRELO_OTEL_ENDPOINT", "VIRELO_OTEL_SAMPLE_RATIO"):
        monkeypatch.delenv(
            k, raising=False
        )  # the installation's own settings (tracing is on in a running stack)
    monkeypatch.setattr(tracing, "_state", {"configured": False, "enabled": False})
    monkeypatch.setattr(tracing, "ops_settings", lambda: OpsSettings())
    assert tracing.setup_tracing("t") is False
    monkeypatch.setattr(tracing, "_state", {"configured": False, "enabled": False})
    remote = OpsSettings(otel_enabled=True, otel_endpoint="https://collector.example.com")
    monkeypatch.setattr(tracing, "ops_settings", lambda: remote)
    assert tracing.setup_tracing("t") is False
    assert tracing.temporal_interceptors() == []


# ---------------------------------------------------------------------------- metrics


def test_metrics_publish_and_job_histogram():
    from prometheus_client import REGISTRY

    obs = [
        Observation("service:api", "service", "critical", "x"),
        Observation("disk:data", "resource", "ok", "y"),
    ]
    metrics.publish(obs, {"critical": 1}, 42.0, True, 1000.0)
    assert (
        REGISTRY.get_sample_value(
            "virelo_ops_component_status", {"component": "service:api", "category": "service"}
        )
        == 2
    )
    assert REGISTRY.get_sample_value("virelo_ops_incidents_open", {"severity": "critical"}) == 1
    assert REGISTRY.get_sample_value("virelo_ops_jobs_admission_paused") == 1
    metrics.publish(obs[1:], {}, None, False, 1001.0)  # a component that disappeared is dropped
    assert (
        REGISTRY.get_sample_value(
            "virelo_ops_component_status", {"component": "service:api", "category": "service"}
        )
        is None
    )
    labels = {"kind": "unit.test", "status": "succeeded"}
    before = REGISTRY.get_sample_value("virelo_job_duration_seconds_count", labels) or 0
    metrics.observe_jobs([("j1", "unit.test", "succeeded", 3.0)], 2000)
    metrics.observe_jobs([("j1", "unit.test", "succeeded", 3.0)], 2060)  # seen again next cycle
    assert REGISTRY.get_sample_value("virelo_job_duration_seconds_count", labels) == before + 1


# ---------------------------------------------------------------------------- workflows


async def test_ops_workflows_pass_the_temporal_sandbox_validation():
    """What Worker() does at start-up: import each workflow module inside the deterministic sandbox."""
    from temporalio.worker.workflow_sandbox import SandboxedWorkflowRunner
    from temporalio.workflow import _Definition

    from virelo.ops.workflows import OPS_ACTIVITIES, OPS_WORKFLOWS

    runner = SandboxedWorkflowRunner()
    for wf in OPS_WORKFLOWS:
        runner.prepare_workflow(_Definition.must_from_class(wf))
    names = {a.__temporal_activity_definition.name for a in OPS_ACTIVITIES}
    assert names == {"ops_collect", "ops_reconcile", "ops_restart", "ops_notify", "ops_analyze"}
