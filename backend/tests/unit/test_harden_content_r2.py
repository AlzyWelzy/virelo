# SPDX-License-Identifier: AGPL-3.0-or-later
"""Regression tests for the second content hardening pass (jobs allowlist, job hooks, tracing, approvals,
outbound URLs, retention, uploads, webhook idempotency, knowledge clean-up, account deletion)."""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException

from virelo.db.models import WorkspaceRole
from virelo.jobs import handlers as _handlers  # noqa: F401  (registers the job kinds)

# ---------------------------------------------------------------------------- 1. one job-kind allowlist


def test_only_direct_kinds_are_submittable_and_feature_kinds_are_not():
    from virelo.jobs.base import KINDS, submittable, submittable_kinds

    names = {k.name for k in submittable_kinds()}
    assert names == {k for k, v in KINDS.items() if v.direct}
    for kind in (
        "hub.import",
        "hub.fetch",
        "hub.export",
        "voice.prepare",
        "social.assist",
        "social.metrics",
        "social.media.prepare",
        "eval.run",
        "external_ai.test",
        "knowledge.ingest",
        "coding.init",
        "coding.push",
        "models.install",
        "models.benchmark",
        # started (and permission-checked) by their own endpoints
        "workspace.export",
        "workspace.import",
        "agents.draft",
    ):
        assert kind in KINDS and not submittable(kind), kind
    assert not submittable("no.such.kind")
    assert "video.render" in names


def _job_graph(kind: str) -> dict:
    return {
        "nodes": [
            {"id": "start", "type": "trigger.manual", "config": {}},
            {"id": "j", "type": "job.submit", "config": {"kind": kind, "input": {}}},
        ],
        "edges": [{"id": "e", "source": "start", "target": "j"}],
    }


def test_automation_job_steps_use_the_same_allowlist():
    from virelo.automation import graph

    g, problems = graph.validate(_job_graph("hub.import"), specialists=set())
    assert g is not None and problems
    assert "can't be started from an automation" in problems[0].message
    _g, problems = graph.validate(_job_graph("nope.kind"), specialists=set())
    assert "Unknown job kind" in problems[0].message
    _g, problems = graph.validate(_job_graph("video.render"), specialists=set())
    assert not problems, problems


async def test_the_automation_editor_offers_only_submittable_kinds():
    from virelo.api.routers import automations
    from virelo.jobs.base import submittable

    out = await automations.node_types(p=None)  # type: ignore[arg-type]
    kinds = {k["kind"] for k in out["job_kinds"]}
    assert kinds and all(submittable(k) for k in kinds)
    assert "hub.import" not in kinds and "workspace.export" not in kinds


async def test_generic_job_endpoint_refuses_feature_kinds():
    from virelo.api.routers import jobs

    p = SimpleNamespace(user=SimpleNamespace(id=uuid.uuid4(), is_superadmin=False))
    for kind in ("workspace.import", "agents.draft", "hub.import"):
        with pytest.raises(HTTPException) as e:
            await jobs.submit(uuid.uuid4(), jobs.JobIn(kind=kind), p)  # type: ignore[arg-type]
        assert e.value.status_code == 403


# ---------------------------------------------------------------------------- 2. job failure hooks


class _OneRow:
    def __init__(self, row):
        self.row = row

    async def get(self, model, key, **kw):
        return self.row

    async def execute(self, stmt):
        self.stmt = stmt


def _fake_session(sess):
    @asynccontextmanager
    async def fake(*a, **kw):
        yield sess

    return fake


@pytest.mark.parametrize(
    ("module", "hook", "inp", "status_before", "status_after"),
    [
        ("hub", "_import_failed", "ImportJobIn", "applying", "ready"),
        ("hub", "_fetch_failed", "FetchJobIn", "fetching", "failed"),
        ("coding", "_on_init_unsuccessful", "InitIn", "creating", "failed"),
        ("collab", "_export_failed", "ExportIn", "running", "failed"),
        ("knowledge", "_on_unsuccessful", "IngestIn", "processing", "failed"),
    ],
)
async def test_failure_hooks_touch_only_rows_of_the_jobs_workspace(
    monkeypatch, module, hook, inp, status_before, status_after
):
    import importlib

    from virelo.jobs.base import _ENDING_WORKSPACE

    mod = importlib.import_module(f"virelo.jobs.handlers.{module}")
    model = getattr(mod, inp)
    fields = {}
    for name, f in model.model_fields.items():
        if f.is_required():
            fields[name] = uuid.uuid4() if "id" in name else ({} if name == "decisions" else "x")
    if module == "hub" and inp == "ImportJobIn":
        from virelo.hub import content

        fields["decisions"] = content.ApplyIn()
    if inp == "FetchJobIn":
        fields.update(url="https://hub.example.org/p.zip", sha256="0" * 64)
    victim_ws = uuid.uuid4()
    row = SimpleNamespace(workspace_id=victim_ws, status=status_before, error="", id=uuid.uuid4(), meta={})
    monkeypatch.setattr(mod, "db_session", _fake_session(_OneRow(row)))
    monkeypatch.setattr(mod, "emit_on_commit", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(mod, "_doc_event", lambda d: {}, raising=False)
    fn = getattr(mod, hook)
    value = model.model_validate(fields)

    token = _ENDING_WORKSPACE.set(uuid.uuid4())  # a job of another workspace naming the victim's row
    try:
        await fn(value, "cancelled", "")
    finally:
        _ENDING_WORKSPACE.reset(token)
    assert row.status == status_before

    await fn(value, "failed", "x")  # no job context at all: nothing either
    assert row.status == status_before

    token = _ENDING_WORKSPACE.set(victim_ws)  # the row's own job
    try:
        await fn(value, "failed", "boom")
    finally:
        _ENDING_WORKSPACE.reset(token)
    assert row.status == status_after


async def test_job_end_runs_hooks_with_the_jobs_workspace(monkeypatch):
    from pydantic import BaseModel

    from virelo.collab import notifications
    from virelo.db.models import RunStatus
    from virelo.jobs import base, runtime

    ws = uuid.uuid4()
    seen: list = []

    async def hook(inp, status, error):
        seen.append(base.ending_job_workspace())

    async def nothing(*a, **k):
        return None

    class In(BaseModel):
        pass

    job = SimpleNamespace(status=RunStatus.running, kind="test.hooked", input={}, workspace_id=ws, created_by=None,
                          output={}, error="", progress=0.0, finished_at=None)  # fmt: skip
    monkeypatch.setattr(runtime, "db_session", _fake_session(_OneRow(job)))
    monkeypatch.setattr(runtime, "emit_event", nothing)
    monkeypatch.setattr(notifications, "job_finished", nothing)
    monkeypatch.setitem(
        base.KINDS,
        "test.hooked",
        base.JobKind("test.hooked", "cpu-default", In, nothing, on_unsuccessful=hook),
    )
    await runtime.job_end(runtime.JobEnd(job_id=str(uuid.uuid4()), status="failed", error="x"))
    assert seen == [ws]
    assert base.ending_job_workspace() is None


# ---------------------------------------------------------------------------- 3. tracing


async def test_traces_never_record_the_incoming_webhook_token():
    from fastapi import FastAPI
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from virelo.ops import tracing

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    app = FastAPI()

    @app.post("/api/hooks/{token}")
    async def hook(token: str) -> dict:
        return {"ok": True}

    @app.get("/api/things/{thing_id}")
    async def thing(thing_id: str) -> dict:
        return {"id": thing_id}

    tracing.instrument_app(app, tracer_provider=provider)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        await c.post("/api/hooks/whk_SECRETTOKEN0123456789abcd")
        await c.post("/api/hooks/whk_SECRETTOKEN0123456789abcd?x=1")
        await c.post("/api/hooks/whk_SECRETTOKEN0123456789abcd/more")  # 404, still redacted
        await c.post("//api//hooks/whk_SECRETTOKEN0123456789abcd")
        await c.get("/api/things/42")
    spans = exporter.get_finished_spans()
    assert spans
    for sp in spans:
        assert "SECRETTOKEN" not in sp.name
        assert "SECRETTOKEN" not in str(dict(sp.attributes or {})), sp.attributes
    targets = [dict(sp.attributes or {}).get("http.target") for sp in spans]
    assert "/api/hooks/[token]" in targets and "/api/things/42" in targets


def test_loggable_path_is_shared_by_logs_and_traces():
    from virelo.api.app import _loggable_path
    from virelo.ops.tracing import loggable_path

    for p in ("/api/hooks/whk_x", "//api/hooks/whk_x", "/api//hooks/whk_x/y", "/api/hooks"):
        assert _loggable_path(p) == loggable_path(p) == "/api/hooks/[token]"
    assert loggable_path("/api/hooksmith") == "/api/hooksmith"
    assert loggable_path("/api/assets") == "/api/assets"


# ---------------------------------------------------------------------------- 4. high-risk approvals


def _graph(nodes, edges):
    from virelo.automation import graph

    g, problems = graph.validate({"nodes": nodes, "edges": edges}, specialists=set(), job_kinds=set())
    assert g is not None, problems
    return g


def test_an_approval_before_an_http_request_is_high_risk():
    from virelo.automation import graph

    nodes = [
        {"id": "start", "type": "trigger.manual", "config": {}},
        {"id": "ok", "type": "approval", "config": {}},
        {"id": "t", "type": "transform", "config": {"template": "x"}},
        {"id": "call", "type": "http.request", "config": {"url": "https://api.example.org/x"}},
        {"id": "late", "type": "approval", "config": {}},
        {"id": "mail", "type": "notify", "config": {"to": "me", "title": "t", "message": "m"}},
    ]
    edges = [
        {"id": "1", "source": "start", "target": "ok"},
        {"id": "2", "source": "ok", "target": "t", "branch": "approved"},
        {"id": "3", "source": "t", "target": "call"},
        {"id": "4", "source": "call", "target": "late"},
        {"id": "5", "source": "late", "target": "mail", "branch": "approved"},
    ]
    g = _graph(nodes, edges)
    assert graph.approval_is_high_risk(g, "ok")  # two steps later
    assert not graph.approval_is_high_risk(g, "late")  # only a notification after it
    # a rejection branch that calls out is high-risk too
    edges2 = [*edges[:1], {"id": "2", "source": "ok", "target": "call", "branch": "rejected"}]
    assert graph.approval_is_high_risk(_graph(nodes, edges2), "ok")
    risks = {t["type"]: t["risk"] for t in graph.catalogue()}
    assert risks["http.request"] == "high" and risks["email.send"] == "low"


def test_waived_high_risk_tools():
    from virelo.api.routers.agents import waived_high_risk

    assert waived_high_risk({"tools": ["http_request", "calculate"], "approval_tools": []}) == {
        "http_request"
    }
    assert waived_high_risk({"tools": ["http_request"], "approval_tools": ["http_request"]}) == set()
    assert waived_high_risk({"tools": ["fetch_url"], "approval_tools": []}) == set()  # medium risk
    assert waived_high_risk(None) == set()


def _principal(superadmin: bool = False):
    return SimpleNamespace(
        user=SimpleNamespace(id=uuid.uuid4(), is_superadmin=superadmin, email="x@example.com")
    )


async def test_members_cannot_waive_approval_for_high_risk_tools(monkeypatch):
    from virelo.api.routers import agents

    role = {"r": WorkspaceRole.member}

    async def my_role(s, ws, uid):
        return role["r"]

    monkeypatch.setattr(agents, "my_role", my_role)
    ws = uuid.uuid4()
    waive = {"tools": ["http_request"], "approval_tools": []}
    with pytest.raises(HTTPException) as e:
        await agents._check_waivers(None, ws, _principal(), waive)
    assert e.value.status_code == 403 and "http_request" in e.value.detail
    # an owner's earlier waiver survives a member's unrelated edit
    await agents._check_waivers(None, ws, _principal(), waive, waive)
    # keeping approval is fine; owners, admins and installation administrators may waive
    await agents._check_waivers(
        None, ws, _principal(), {"tools": ["http_request"], "approval_tools": ["http_request"]}
    )
    await agents._check_waivers(None, ws, _principal(superadmin=True), waive)
    for r in (WorkspaceRole.owner, WorkspaceRole.admin):
        role["r"] = r
        await agents._check_waivers(None, ws, _principal(), waive)


class _ApprovalSession:
    def __init__(self, approval, run):
        self.approval, self.run = approval, run

    async def get(self, model, key, **kw):
        return self.approval if model.__name__.endswith("Approval") else self.run


@pytest.mark.parametrize("high_risk", [True, False])
async def test_members_cannot_decide_high_risk_tool_calls(monkeypatch, high_risk):
    from virelo.api.routers import agents

    p = _principal()
    a = SimpleNamespace(
        id=uuid.uuid4(), workspace_id=uuid.uuid4(), run_id=uuid.uuid4(), tool_name="http_request",
        high_risk=high_risk, token="wf:1",
    )  # fmt: skip
    run = SimpleNamespace(created_by=p.user.id, workflow_id="other")
    monkeypatch.setattr(agents, "db_session", _fake_session(_ApprovalSession(a, run)))

    async def member(s, ws, uid):
        return WorkspaceRole.member

    monkeypatch.setattr(agents, "my_role", member)
    with pytest.raises(HTTPException) as e:
        await agents.decide(a.id, agents.DecisionIn(decision="approve"), p)  # type: ignore[arg-type]
    if high_risk:
        assert e.value.status_code == 403 and "high-risk" in e.value.detail
    else:  # past the role checks (then refused because the fake run is not resumable)
        assert e.value.status_code == 409


@pytest.mark.parametrize(("role", "superadmin", "allowed"), [
    (WorkspaceRole.member, False, False),
    (WorkspaceRole.member, True, True),
    (WorkspaceRole.admin, False, True),
    (WorkspaceRole.owner, False, True),
])  # fmt: skip
async def test_high_risk_automation_approvals_need_an_owner_or_admin(monkeypatch, role, superadmin, allowed):
    from virelo.api.routers import automations

    a = SimpleNamespace(id=uuid.uuid4(), workspace_id=uuid.uuid4(), high_risk=True, status="decided")

    class Sess:
        async def get(self, model, key, **kw):
            return a

    monkeypatch.setattr(automations, "db_session", _fake_session(Sess()))

    async def my_role(s, ws, uid):
        return role

    monkeypatch.setattr(automations, "my_role", my_role)
    with pytest.raises(HTTPException) as e:
        await automations.decide(a.id, automations.DecisionIn(approve=True), None, _principal(superadmin))  # type: ignore[arg-type]
    if allowed:
        assert e.value.status_code == 409  # got past the role check: "already decided"
    else:
        assert e.value.status_code == 403 and "high-risk" in e.value.detail


# ---------------------------------------------------------------------------- 5. outbound URLs


def _fake_dns(monkeypatch, table: dict[str, list[str]]):
    import asyncio
    import socket

    async def getaddrinfo(self, host, port, *a, **kw):
        if host not in table:
            raise socket.gaierror("no such host")
        return [
            (socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0))
            for ip in table[host]
        ]

    monkeypatch.setattr(asyncio.BaseEventLoop, "getaddrinfo", getaddrinfo)


@pytest.mark.parametrize(
    ("ip", "kind"),
    [
        ("93.184.215.14", "public"),
        ("2606:4700::1111", "public"),
        ("10.1.2.3", "lan"),
        ("172.16.5.4", "lan"),
        ("192.168.1.20", "lan"),
        ("fd12:3456::1", "lan"),
        ("::ffff:192.168.1.20", "lan"),
        ("127.0.0.1", None),
        ("::1", None),
        ("169.254.169.254", None),
        ("fe80::1", None),
        ("fd00:ec2::254", None),  # AWS metadata over IPv6, inside the unique-local range
        ("100.64.0.1", None),  # carrier-grade NAT
        ("0.0.0.0", None),
        ("224.0.0.1", None),
        ("::ffff:127.0.0.1", None),
        ("64:ff9b::7f00:1", None),  # NAT64 form of 127.0.0.1
        ("2002:7f00:1::1", None),  # 6to4 form of 127.0.0.1
        ("2002:c0a8:114::1", "lan"),  # 6to4 form of 192.168.1.20
    ],
)
def test_outbound_address_classes(ip, kind):
    from virelo.security.outbound import classify

    assert classify(ip, own=()) == kind


def test_virelos_own_networks_never_count_as_the_lan():
    import ipaddress

    from virelo.security.outbound import classify

    own = (ipaddress.ip_network("172.18.0.0/16"), ipaddress.ip_network("fd00:dead::/64"))
    assert classify("172.18.0.5", own=own) is None  # a sibling container (database, model server, ...)
    assert classify("fd00:dead::5", own=own) is None
    assert classify("172.19.0.5", own=own) == "lan"


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        ("https://hooks.example.org/x", True),
        ("http://hooks.example.org/x", False),  # public over http
        ("http://nas.lan:8123/api", True),
        ("https://nas.lan/api", True),
        ("http://192.168.1.20/hook", True),
        ("http://127.0.0.1/hook", False),
        ("https://localhost/hook", False),
        ("http://metadata.internal/", False),
        ("https://mixed.example.org/", False),
        ("https://user:pw@hooks.example.org/", False),
        ("ftp://hooks.example.org/", False),
        ("https://nowhere.invalid/", False),
    ],
)
async def test_check_outbound_url(monkeypatch, url, ok):
    from virelo.security import outbound

    monkeypatch.setattr(outbound, "own_networks", lambda: ())
    _fake_dns(
        monkeypatch,
        {
            "hooks.example.org": ["93.184.215.14"],
            "nas.lan": ["192.168.1.20"],
            "localhost": ["127.0.0.1"],
            "metadata.internal": ["169.254.169.254"],
            "mixed.example.org": ["93.184.215.14", "10.0.0.1"],
        },
    )
    if ok:
        assert await outbound.check_outbound_url(url) == url
    else:
        with pytest.raises(outbound.OutboundRefused):
            await outbound.check_outbound_url(url)


async def test_http_to_a_public_host_is_refused_at_connect_time(monkeypatch):
    """The transport applies the rule to the address it dials: a name that resolved to the LAN when the URL was
    saved and to a public address at send time does not get the body over http://."""
    from virelo.security import outbound

    monkeypatch.setattr(outbound, "own_networks", lambda: ())
    _fake_dns(monkeypatch, {"flip.example": ["93.184.215.14"], "inner.example": ["127.0.0.1"]})
    async with httpx.AsyncClient(transport=outbound.outbound_transport()) as c:
        with pytest.raises(httpx.ConnectError, match="https://"):
            await c.post("http://flip.example/hook", content=b"{}")
        with pytest.raises(httpx.ConnectError, match="private or internal"):
            await c.post("https://inner.example/hook", content=b"{}")


async def test_a_public_http_webhook_is_switched_off_with_a_reason(monkeypatch):
    from virelo.services import webhooks as wh
    from virelo.workflows import webhooks as wf

    monkeypatch.setattr("virelo.security.outbound.own_networks", lambda: ())
    _fake_dns(monkeypatch, {"hooks.example.org": ["93.184.215.14"]})
    res = await wh.attempt("http://hooks.example.org/x", "s" * 30, {"id": "e"}, delivery_id="d", attempt_no=1)
    assert not res.ok and res.permanent and res.refused and "https://" in res.error

    hook = SimpleNamespace(id=uuid.uuid4(), workspace_id=uuid.uuid4(), active=True, url="http://hooks.example.org/x",
                           secret_enc=b"", failure_count=0, disabled_reason="", last_failure_at=None)  # fmt: skip
    d = SimpleNamespace(status="pending", webhook_id=hook.id, payload={"id": "e"}, max_attempts=8, attempts=0)

    class Sess:
        async def get(self, model, key, **kw):
            return d if model.__name__ == "WebhookDelivery" else hook

    async def attempt(*a, **kw):
        return res

    audits: list = []

    async def audit(s, action, **kw):
        audits.append(action)

    monkeypatch.setattr(wf, "db_session", _fake_session(Sess()))
    monkeypatch.setattr(wf.wh, "attempt", attempt)
    monkeypatch.setattr(wf.wh, "decrypt_secret", lambda *a: "s" * 30)
    monkeypatch.setattr(wf, "audit", audit)
    out = await wf.webhook_attempt(wf.AttemptInput(delivery_id=str(uuid.uuid4()), attempt_no=1))
    assert out.done and out.status == "failed"
    assert hook.active is False and "https://" in hook.disabled_reason
    assert audits == ["webhook.auto_disable"]
    assert hook.url == "http://hooks.example.org/x"  # kept, not deleted


async def test_automation_http_steps_follow_the_outbound_rule(monkeypatch):
    from virelo.automation.executors import NodeError, safe_request
    from virelo.security import outbound

    monkeypatch.setattr(outbound, "own_networks", lambda: ())
    _fake_dns(monkeypatch, {"api.example.org": ["93.184.215.14"]})
    with pytest.raises(NodeError, match="https://"):
        await safe_request("POST", "http://api.example.org/x", lan=True)


async def test_saving_an_automation_with_a_public_http_url_is_a_422(monkeypatch):
    from virelo.api.routers import automations
    from virelo.security import outbound

    monkeypatch.setattr(outbound, "own_networks", lambda: ())
    _fake_dns(monkeypatch, {"api.example.org": ["93.184.215.14"], "ha.lan": ["192.168.1.5"]})

    def g(url):
        return {"nodes": [{"id": "h", "type": "http.request", "config": {"url": url}}], "edges": []}

    with pytest.raises(HTTPException) as e:
        await automations._check_outbound_urls(g("http://api.example.org/x"))
    assert e.value.status_code == 422 and "https://" in e.value.detail["message"]
    await automations._check_outbound_urls(g("https://api.example.org/x"))
    await automations._check_outbound_urls(g("http://ha.lan:8123/api/services"))
    await automations._check_outbound_urls(g("http://{{ trigger.body.host }}/x"))  # checked when it runs
    await automations._check_outbound_urls(g("https://not-yet.invalid/x"))  # may resolve later
