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


# ---------------------------------------------------------------------------- 6. history retention


def test_history_period_setting():
    from virelo.collab.maintenance import DEFAULT_HISTORY_DAYS, history_days_of

    assert history_days_of(None) == history_days_of({}) == DEFAULT_HISTORY_DAYS == 90
    assert history_days_of({"history_days": 0}) == 0  # keep forever
    assert history_days_of({"history_days": 30}) == 30
    for bad in (-1, 99999, "30", True, 1.5):
        assert history_days_of({"history_days": bad}) == DEFAULT_HISTORY_DAYS


class _Recorder:
    """A session that records the SQL it is given; delete statements report `rowcount` rows."""

    def __init__(self, log: list, counts: list[int]):
        self.log, self.counts = log, counts

    async def execute(self, stmt):
        from sqlalchemy.dialects import postgresql

        self.log.append(
            str(stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
        )
        return SimpleNamespace(rowcount=self.counts.pop(0) if self.counts else 0)


async def test_prune_history_deletes_old_finished_rows_in_batches_and_never_the_audit_log(monkeypatch):
    from virelo.collab import maintenance as m

    async def days():
        return 90

    sql: list[str] = []
    counts = [m.HISTORY_BATCH, 5]  # automation runs: one full batch, then the rest
    monkeypatch.setattr(m, "history_days", days)
    monkeypatch.setattr(m, "db_session", _fake_session(_Recorder(sql, counts)))
    out = await m.prune_history()
    assert out["automation_runs"] == m.HISTORY_BATCH + 5 and out["days"] == 90
    joined = "\n".join(sql)
    assert "audit_log" not in joined
    for table in ("automation_runs", "automation_approvals", "agent_tool_approvals", "agent_invocations"):
        assert f"DELETE FROM {table}" in joined, table
    assert all(f"LIMIT {m.HISTORY_BATCH}" in q for q in sql)
    assert "'pending'" in joined  # waiting approvals are never deleted
    assert "automation_runs.status IN ('succeeded', 'failed', 'cancelled', 'skipped')" in joined


async def test_prune_history_keeps_everything_at_zero(monkeypatch):
    from virelo.collab import maintenance as m

    async def zero():
        return 0

    monkeypatch.setattr(m, "history_days", zero)
    assert await m.prune_history() == {"days": 0}


def test_nightly_maintenance_runs_the_new_steps():
    import inspect

    from virelo.collab import activities
    from virelo.workflows import collab

    src = inspect.getsource(collab.CollabDailyWorkflow)
    assert "prune_history" in src and "clean_storage" in src and "workflow.patched" in src
    for fn in (activities.prune_history, activities.clean_storage, activities.fill_asset_digest):
        assert fn in activities.COLLAB_ACTIVITIES
    assert collab.AssetDigestWorkflow in collab.COLLAB_WORKFLOWS


async def test_admin_can_read_and_change_the_retention_period(monkeypatch):
    from virelo.api.routers import admin

    stored: dict = {}

    class Sess:
        pass

    async def get_setting(s, key):
        return dict(stored.get(key, {})), {}

    async def put_setting(s, key, value, secret, *, actor):
        stored[key] = value

    async def audit(*a, **k):
        return None

    monkeypatch.setattr(admin, "db_session", _fake_session(Sess()))
    monkeypatch.setattr(admin, "get_setting", get_setting)
    monkeypatch.setattr(admin, "put_setting", put_setting)
    monkeypatch.setattr(admin, "audit", audit)
    assert (await admin.get_retention_settings())["history_days"] == 90
    req = SimpleNamespace(headers={}, client=SimpleNamespace(host="1.2.3.4"))
    await admin.put_retention_settings(admin.RetentionSettingsIn(history_days=0), req, _principal(True))  # type: ignore[arg-type]
    assert stored["retention"] == {"history_days": 0}
    assert (await admin.get_retention_settings())["history_days"] == 0
    from pydantic import ValidationError

    for bad in (-1, 3651, True, "90", 1.5):
        with pytest.raises(ValidationError):
            admin.RetentionSettingsIn(history_days=bad)


# ---------------------------------------------------------------------------- 7. abandoned uploads


async def test_abandoned_uploads_are_aborted_and_removed(monkeypatch):
    from datetime import UTC, datetime, timedelta

    from virelo.collab import maintenance as m
    from virelo.services import storage

    rows = {uuid.uuid4(): ("k1", "s3-1"), uuid.uuid4(): ("k2", "s3-2")}
    deleted, aborted, cutoffs = [], [], []

    class Sess:
        async def execute(self, stmt):
            cutoffs.append(stmt.compile().params)
            return SimpleNamespace(all=lambda: [(i, k, s) for i, (k, s) in rows.items()])

        async def get(self, model, key, **kw):
            return SimpleNamespace(id=key) if key in rows else None

        async def delete(self, u):
            deleted.append(u.id)

    async def abort(key, s3id):
        aborted.append(s3id)
        if s3id == "s3-2":
            raise RuntimeError("already gone")

    monkeypatch.setattr(m, "db_session", _fake_session(Sess()))
    monkeypatch.setattr(storage, "multipart_abort", abort)
    now = datetime(2026, 12, 5, 3, 30, tzinfo=UTC)
    out = await m.clean_abandoned_uploads(now)
    assert out == {"uploads_removed": 2, "abort_failures": 1}
    assert set(deleted) == set(rows) and aborted == ["s3-1", "s3-2"]
    assert now - timedelta(hours=24) in cutoffs[0].values()


# ---------------------------------------------------------------------------- 8. completing a large upload


async def test_completing_a_chunked_upload_does_not_read_the_whole_file(monkeypatch):
    from virelo.api.routers import assets
    from virelo.collab import activities
    from virelo.services import storage

    p = _principal()
    u = SimpleNamespace(id=uuid.uuid4(), workspace_id=uuid.uuid4(), created_by=p.user.id, name="big.bin",
                        size_bytes=3 * 32 * 1024**2, parts={"1": "a", "2": "b", "3": "c"},
                        storage_key="k", s3_upload_id="s3")  # fmt: skip
    added: list = []

    class Sess:
        async def get(self, model, key, **kw):
            return u

        def add(self, a):
            added.append(a)

        async def delete(self, x):
            pass

        async def flush(self):
            pass

    async def nothing(*a, **k):
        return None

    calls: list = []

    async def get_bytes(key, max_bytes=None):
        calls.append(("get_bytes", max_bytes))
        return b"\x00" * 16

    async def sha256_of(key):
        raise AssertionError("the whole file must not be read in the request")

    async def object_size(key):
        return u.size_bytes

    started: list = []

    async def start(aid):
        started.append(aid)

    monkeypatch.setattr(assets, "db_session", _fake_session(Sess()))
    monkeypatch.setattr(assets, "_check_quota", nothing)
    monkeypatch.setattr(assets, "audit", nothing)
    monkeypatch.setattr(assets, "emit_asset_created", lambda *a: None)
    monkeypatch.setattr(storage, "multipart_complete", nothing)
    monkeypatch.setattr(storage, "get_bytes", get_bytes)
    monkeypatch.setattr(storage, "sha256_of", sha256_of)
    monkeypatch.setattr(storage, "object_size", object_size)
    monkeypatch.setattr(activities, "start_asset_digest", start)
    out = await assets.complete_upload(u.id, p)  # type: ignore[arg-type]
    assert out["size_bytes"] == u.size_bytes and calls == [("get_bytes", 8192)]
    assert added[0].sha256 == "" and started == [u.id]

    async def wrong_size(key):
        return 5

    removed: list = []

    async def delete(key):
        removed.append(key)

    monkeypatch.setattr(storage, "object_size", wrong_size)
    monkeypatch.setattr(storage, "delete", delete)
    with pytest.raises(HTTPException) as e:
        await assets.complete_upload(u.id, p)  # type: ignore[arg-type]
    assert e.value.status_code == 409 and removed == ["k"]


async def test_parts_are_checked_against_the_stored_checksum(monkeypatch):
    import hashlib

    from virelo.services import storage

    data = b"part data"

    class Client:
        def __init__(self, etag):
            self.etag = etag

        def upload_part(self, **kw):
            return {"ETag": self.etag}

    monkeypatch.setattr(storage, "_bucket", lambda: "b")
    good = '"' + hashlib.md5(data).hexdigest() + '"'
    monkeypatch.setattr(storage, "_client", lambda: Client(good))
    assert await storage.multipart_put("k", "u", 1, data) == good
    monkeypatch.setattr(storage, "_client", lambda: Client('"' + "0" * 32 + '"'))
    with pytest.raises(storage.IntegrityError):
        await storage.multipart_put("k", "u", 1, data)
    monkeypatch.setattr(storage, "_client", lambda: Client('"opaque-etag-1"'))  # not an MD5: not compared
    assert await storage.multipart_put("k", "u", 1, data) == '"opaque-etag-1"'


async def test_background_digest_fills_in_the_sha256(monkeypatch):
    import hashlib

    from virelo.collab import maintenance as m
    from virelo.services import storage

    a = SimpleNamespace(id=uuid.uuid4(), sha256="", storage_key="k", size_bytes=6, meta={})

    class Sess:
        async def get(self, model, key, **kw):
            return a

    async def stream(key, chunk=1024 * 1024, byte_range=None):
        for c in (b"abc", b"def"):
            yield c

    monkeypatch.setattr(m, "db_session", _fake_session(Sess()))
    monkeypatch.setattr(storage, "stream", stream)
    assert await m.fill_asset_digest(a.id) == hashlib.sha256(b"abcdef").hexdigest() == a.sha256
    assert "integrity" not in a.meta


# ---------------------------------------------------------------------------- 9. webhook idempotency


async def test_incoming_webhook_honours_idempotency_key(monkeypatch):
    from starlette.requests import Request
    from starlette.responses import Response

    from virelo.api.routers import hooks
    from virelo.automation import graph as G

    auto = SimpleNamespace(id=uuid.uuid4(), enabled=True, run_as=uuid.uuid4(), version=1)
    runs: list = []
    locks: list = []
    g = {"nodes": [{"id": "w", "type": "trigger.webhook", "config": {}}], "edges": []}

    last_key: list = [None]  # the key the latest lock was taken for

    class Sess:
        async def scalar(self, stmt):
            text = str(stmt)
            if "automation_versions" in text:
                return g
            if "automation_runs" not in text:
                return auto
            return next((r for r in runs if r.trigger_payload.get("idempotency_key") == last_key[0]), None)

    async def xact_lock(s, key):
        locks.append(key)
        last_key[0] = key.rsplit(":", 1)[-1]

    async def create_run(s, a, *, trigger, payload, actor_id, created_by, trigger_node_id):
        r = SimpleNamespace(id=uuid.uuid4(), status="queued", trigger_payload=payload)
        runs.append(r)
        return r

    async def nothing(*a, **k):
        return None

    monkeypatch.setattr(hooks, "db_session", _fake_session(Sess()))
    monkeypatch.setattr(hooks, "xact_lock", xact_lock)
    monkeypatch.setattr(hooks, "rate_limit", nothing)
    monkeypatch.setattr(hooks.service, "create_run", create_run)
    monkeypatch.setattr(hooks.service, "launch", nothing)
    monkeypatch.setattr(G, "validate", lambda raw: (G.Graph.model_validate(raw), []))

    def request(key: str | None) -> Request:
        headers = [(b"content-type", b"application/json")]
        if key is not None:
            headers.append((b"idempotency-key", key.encode()))
        body = [b'{"a": 1}']

        async def receive():
            return {"type": "http.request", "body": body.pop() if body else b"", "more_body": False}

        return Request({"type": "http", "method": "POST", "path": "/api/hooks/x", "headers": headers,
                        "query_string": b"", "client": ("1.2.3.4", 1)}, receive)  # fmt: skip

    token = "whk_" + "a" * 30
    r1 = await hooks.receive(token, request("delivery-1"), Response())
    resp2 = Response()
    r2 = await hooks.receive(token, request("delivery-1"), resp2)
    assert r2["run_id"] == r1["run_id"] and r2["duplicate"] is True and resp2.status_code == 200
    assert len(runs) == 1 and runs[0].trigger_payload["idempotency_key"] == "delivery-1"
    r3 = await hooks.receive(token, request("delivery-2"), Response())
    assert r3["run_id"] != r1["run_id"] and len(runs) == 2
    await hooks.receive(token, request(None), Response())  # no key: always a new run
    assert len(runs) == 3
    assert locks and all(k.startswith(f"hook-idempotency:{auto.id}:") for k in locks)
    with pytest.raises(HTTPException) as e:
        await hooks.receive(token, request("has space"), Response())
    assert e.value.status_code == 400


# ---------------------------------------------------------------------------- 10. deleted files leave search


def test_deleting_a_file_deletes_its_knowledge_documents():
    from virelo.db.models import KnowledgeDocument

    (fk,) = KnowledgeDocument.__table__.c.asset_id.foreign_keys
    assert fk.ondelete == "CASCADE"
    from pathlib import Path

    mig = (
        Path(__file__).resolve().parents[2]
        / "src/virelo/db/migrations/versions/harden_content_02_approval_risk.py"
    )
    assert "REFERENCES assets(id) ON DELETE CASCADE" in mig.read_text()


async def test_orphaned_knowledge_documents_are_purged(monkeypatch):
    from virelo.collab import maintenance as m

    sql: list[str] = []
    monkeypatch.setattr(m, "db_session", _fake_session(_Recorder(sql, [3])))
    assert await m.purge_knowledge_orphans() == {"documents_removed": 3}
    assert "DELETE FROM knowledge_documents" in sql[0]
    assert "asset_id IS NULL" in sql[0] and "source_url = ''" in sql[0]


# ---------------------------------------------------------------------------- 11. account deletion races


def test_a_write_into_a_deleted_parent_is_a_409_not_a_500():
    import psycopg
    from sqlalchemy.exc import IntegrityError

    from virelo.api.app import _parent_deleted

    class FkViolation(psycopg.errors.ForeignKeyViolation):
        pass

    inner = FkViolation("insert or update on table violates foreign key constraint")
    assert inner.sqlstate == "23503"
    assert _parent_deleted(IntegrityError("insert", {}, inner))
    assert not _parent_deleted(IntegrityError("insert", {}, psycopg.errors.UniqueViolation("dup")))
    assert not _parent_deleted(RuntimeError("x"))


async def test_writes_racing_a_deletion_get_409_or_403_not_500():
    import psycopg
    from sqlalchemy.exc import IntegrityError, ProgrammingError

    from virelo.api.app import create_app

    app = create_app()

    @app.post("/api/_test/fk")
    async def fk():
        raise IntegrityError("insert", {}, psycopg.errors.ForeignKeyViolation("violates foreign key"))

    @app.post("/api/_test/rls")
    async def rls():
        # the membership was removed after the API's own check: row-level security refuses the insert
        raise ProgrammingError(
            "insert", {}, psycopg.errors.InsufficientPrivilege("violates row-level security")
        )

    @app.post("/api/_test/other")
    async def other():
        raise ProgrammingError("insert", {}, psycopg.errors.UndefinedTable("no such table"))

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/api/_test/fk")
        assert r.status_code == 409 and "deleted" in r.json()["detail"]
        r = await c.post("/api/_test/rls")
        assert r.status_code == 403 and "access" in r.json()["detail"]
        assert (await c.post("/api/_test/other")).status_code == 500


async def test_a_file_whose_row_cannot_be_written_is_removed_from_storage(monkeypatch):
    from virelo.services import assets, storage

    stored, removed = [], []

    async def put_bytes(key, data, mime):
        stored.append(key)
        return "d"

    async def delete(key):
        removed.append(key)

    class Sess:
        def add(self, a):
            pass

        async def flush(self):
            raise RuntimeError("workspace deleted meanwhile")

    monkeypatch.setattr(storage, "put_bytes", put_bytes)
    monkeypatch.setattr(storage, "delete", delete)
    with pytest.raises(RuntimeError):
        await assets.create_asset(
            Sess(), workspace_id=uuid.uuid4(), created_by=None, data=b"x", name="a.txt", source="t"
        )
    assert stored and removed == stored


def test_purge_and_deletion_request_serialise():
    import inspect

    from virelo.api.routers import collab_data
    from virelo.collab import maintenance

    purge = inspect.getsource(maintenance.purge_account)
    assert 'xact_lock(s, f"account-purge:{user_id}")' in purge
    # the workspaces are locked before deciding which go and listing their files
    assert purge.index("with_for_update()") < purge.index("Asset.storage_key")
    assert 'xact_lock(s, f"account-deletion:{p.user.id}")' in inspect.getsource(collab_data.request_deletion)


async def test_a_second_purge_click_while_purging_is_not_a_503(monkeypatch):
    from temporalio.exceptions import WorkflowAlreadyStartedError

    from virelo.api.routers import collab_data

    uid = uuid.uuid4()

    class Sess:
        async def get(self, model, key, **kw):
            return SimpleNamespace(id=uid, email="e2e-x@example.com")

    async def audit(*a, **k):
        return None

    class Client:
        async def start_workflow(self, *a, **kw):
            raise WorkflowAlreadyStartedError(kw["id"], "AccountPurge")

    async def get_client():
        return Client()

    import virelo.temporal_client as tc

    monkeypatch.setattr(collab_data, "db_session", _fake_session(Sess()))
    monkeypatch.setattr(collab_data, "audit", audit)
    monkeypatch.setattr(tc, "get_client", get_client)
    req = SimpleNamespace(headers={}, client=SimpleNamespace(host="1.2.3.4"))
    out = await collab_data.admin_purge(
        uid,
        collab_data.PurgeIn(confirm_email="e2e-x@example.com"),
        req,  # type: ignore[arg-type]
        _principal(True),
    )
    assert out == {"status": "purging", "user_id": str(uid)}
