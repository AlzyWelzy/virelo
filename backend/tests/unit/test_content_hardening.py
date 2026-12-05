# SPDX-License-Identifier: AGPL-3.0-or-later
"""Regression tests for the content hardening pass: chat input, knowledge, files and jobs."""

from __future__ import annotations

import io
import json
import uuid
import zipfile
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import psycopg
import pytest
from docx import Document
from pydantic import ValidationError
from sqlalchemy.exc import DataError

from virelo.knowledge.parse import MAX_UNPACKED_BYTES, UnsupportedDocument, parse

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


# ---------------------------------------------------------------------------- chat input


def test_blank_messages_are_refused():
    from virelo.api.routers.chat import MessageIn
    from virelo.api.routers.workspaceui import RetryIn

    for blank in (" ", "\n\t ", "　"):
        with pytest.raises(ValidationError, match="empty"):
            MessageIn(content=blank)
        with pytest.raises(ValidationError, match="empty"):
            RetryIn(content=blank)
    assert MessageIn(content=" hi ").content == " hi "
    assert RetryIn().content is None  # regenerate without editing is still allowed


def test_unstorable_values_become_422_not_500():
    from virelo.api.app import _loggable_path, _unstorable_value

    nul = psycopg.DataError("PostgreSQL text fields cannot contain NUL (0x00) bytes")
    wrapped = DataError("insert ...", {}, nul)
    assert _unstorable_value(wrapped)
    try:  # raised from inside other handling, as SQLAlchemy does
        try:
            raise nul
        except psycopg.DataError as e:
            raise RuntimeError("flush failed") from e
    except RuntimeError as outer:
        assert _unstorable_value(outer)
    try:
        "\ud800".encode()
    except UnicodeEncodeError as e:
        assert _unstorable_value(e)
    assert not _unstorable_value(RuntimeError("a real bug"))
    assert not _unstorable_value(UnicodeEncodeError("latin-1", "Ж", 0, 1, "ordinal not in range"))
    # the incoming-webhook token never reaches the logs
    assert _loggable_path("/api/hooks/whk_secret") == "/api/hooks/[token]"
    assert _loggable_path("/api/assets") == "/api/assets"


def test_list_endpoints_bound_limit_and_parse_filters():
    """`?limit=-1` used to reach Postgres (500); `?before=abc` and `?status=bogus` too."""
    from virelo.api.routers import assets, chat, jobs, knowledge

    def params(router, path):
        (route,) = [r for r in router.routes if r.path == path and "GET" in r.methods]
        return {q.name: q.field_info for q in route.dependant.query_params}

    for router, path in (
        (chat.router, "/workspaces/{ws_id}/conversations"),
        (assets.router, "/workspaces/{ws_id}/assets"),
        (jobs.router, "/workspaces/{ws_id}/jobs"),
        (knowledge.router, "/knowledge/documents/{doc_id}/chunks"),
    ):
        limit = params(router, path)["limit"]
        assert any(getattr(m, "ge", None) == 1 for m in limit.metadata), path
        assert router is jobs.router or any(getattr(m, "le", None) for m in limit.metadata), path
    assert "datetime" in str(params(assets.router, "/workspaces/{ws_id}/assets")["before"].annotation)
    assert "RunStatus" in str(params(jobs.router, "/workspaces/{ws_id}/jobs")["status"].annotation)


# ---------------------------------------------------------------------------- knowledge parsing


def test_nul_characters_and_lone_surrogates_are_removed():
    secs = parse(b"hello\x00 world " * 3, "text/plain", "a.txt")
    assert "\x00" not in secs[0].text and "hello world" in secs[0].text
    from virelo.knowledge.parse import clean_text

    assert clean_text("a\ud800b").encode() == b"a?b"


def test_damaged_office_files_are_refused_clearly():
    with pytest.raises(UnsupportedDocument, match="damaged"):
        parse(b"PK\x03\x04 not really a zip", DOCX, "a.docx")
    with pytest.raises(UnsupportedDocument, match="damaged"):
        parse(b"%PDF-1.4 garbage", "application/pdf", "a.pdf")


def test_zip_bombs_are_refused_before_parsing():
    d = Document()
    d.add_paragraph("tiny")
    b = io.BytesIO()
    d.save(b)
    bomb = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(b.getvalue())) as src,
        zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as z,
    ):
        for item in src.infolist():
            z.writestr(item, src.read(item.filename))
        z.writestr("word/media/padding.bin", b"\0" * (MAX_UNPACKED_BYTES + 1))
    assert len(bomb.getvalue()) < 2 * 1024**2
    with pytest.raises(UnsupportedDocument, match="unpacks to more than"):
        parse(bomb.getvalue(), DOCX, "a.docx")


def test_collection_patch_keeps_omitted_fields():
    from virelo.api.routers.knowledge import CollectionPatch

    body = CollectionPatch.model_validate({"name": "Renamed"})
    assert body.name == "Renamed" and body.description is None
    with pytest.raises(ValidationError):
        CollectionPatch.model_validate({"name": ""})


# ---------------------------------------------------------------------------- knowledge jobs


def test_ingest_is_not_a_direct_job_and_counts_against_documents_per_day():
    from virelo.jobs.base import KINDS

    k = KINDS["knowledge.ingest"]
    assert k.direct is False and k.quota == "documents_per_day"


async def test_ingest_refuses_a_document_from_another_workspace(monkeypatch):
    from virelo.jobs.base import JobContext, JobFailed
    from virelo.jobs.handlers import knowledge as h

    doc = SimpleNamespace(
        id=uuid.uuid4(), workspace_id=uuid.uuid4(), status="ready", asset_id=None, source_url="", title="x"
    )

    class Sess:
        async def get(self, model, key):
            return doc

    @asynccontextmanager
    async def fake_session(*a, **kw):
        yield Sess()

    monkeypatch.setattr(h, "db_session", fake_session)
    ctx = JobContext.__new__(JobContext)
    ctx.job_id, ctx.workspace_id, ctx.user_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    with pytest.raises(JobFailed, match="no longer exists"):
        await h.ingest(ctx, h.IngestIn(document_id=doc.id))
    assert doc.status == "ready"  # untouched


async def test_ingest_reports_fetch_failures_without_retrying(monkeypatch):
    from virelo.jobs.base import JobContext, JobFailed
    from virelo.jobs.handlers import knowledge as h

    ws = uuid.uuid4()
    doc = SimpleNamespace(
        id=uuid.uuid4(),
        workspace_id=ws,
        status="pending",
        error="",
        asset_id=None,
        source_url="https://example.invalid/x",
        title="x",
        collection_id=uuid.uuid4(),
        chunk_count=0,
        version=1,
    )

    class Sess:
        async def get(self, model, key):
            return doc

    @asynccontextmanager
    async def fake_session(*a, **kw):
        yield Sess()

    async def fetch(url):
        req = httpx.Request("GET", url)
        raise httpx.HTTPStatusError("nope", request=req, response=httpx.Response(404, request=req))

    monkeypatch.setattr(h, "db_session", fake_session)
    monkeypatch.setattr(h, "_fetch", fetch)
    monkeypatch.setattr(h, "emit_on_commit", lambda *a, **k: None)

    class Ctx(JobContext):
        def __init__(self):
            self.job_id, self.workspace_id, self.user_id = uuid.uuid4(), ws, uuid.uuid4()

        async def progress(self, *a, **k):
            return None

    with pytest.raises(JobFailed, match="HTTP 404"):
        await h.ingest(Ctx(), h.IngestIn(document_id=doc.id))
    assert doc.status == "failed" and "HTTP 404" in doc.error


# ---------------------------------------------------------------------------- chat history and the context


def test_fit_history_keeps_the_most_recent_whole_turns():
    from virelo.workflows.activities import fit_history

    turn = lambda tag, n: [{"kind": "request", "parts": [{"content": tag * n}]}, {"kind": "response"}]
    prior = [turn("a", 5000), turn("b", 100), turn("c", 100)]
    assert fit_history(prior, 10_000) == [m for t in prior for m in t]
    kept = fit_history(prior, 1_000)
    assert kept == prior[1] + prior[2]  # the oldest, large turn is dropped whole
    assert fit_history(prior, 10) == []  # even the last turn does not fit: no history rather than an error
    assert fit_history([None, turn("d", 1)], 1_000) == turn("d", 1)


async def test_model_context_length_comes_from_the_model_server(monkeypatch):
    from virelo.workflows import activities

    def handler(request):
        assert request.url.path.endswith("/models")
        return httpx.Response(200, json={"data": [{"id": "virelo-chat", "max_model_len": 65536}]})

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(activities, "_context_tokens", None)
    assert await activities.model_context_tokens() == 65536

    # llama.cpp (CPU mode) has no max_model_len; it reports the context it was started with as meta.n_ctx
    # (n_ctx_train is the model's training maximum, not what the server accepts).
    def llamacpp(request):
        meta = {"n_ctx": 4096, "n_ctx_train": 262144, "n_vocab": 248320}
        return httpx.Response(
            200, json={"data": [{"id": "virelo-chat", "owned_by": "llamacpp", "meta": meta}]}
        )

    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(llamacpp), **kw)
    )
    monkeypatch.setattr(activities, "_context_tokens", None)
    assert await activities.model_context_tokens() == 4096

    def down(request):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(down), **kw))
    monkeypatch.setattr(activities, "_context_tokens", None)
    assert await activities.model_context_tokens() == activities.DEFAULT_CONTEXT_TOKENS
    assert activities._context_tokens is None  # not cached: asked again next turn


# ---------------------------------------------------------------------------- automation templates and secrets


@pytest.mark.parametrize(
    "src",
    [
        '{{ (["x"*100000]*100000)|join }}',  # 10 GB in one join
        '{{ ([["x"*1000]*1000]*1000)|length }}',  # nested repetition
        '{% set ns = namespace(s="x") %}{% for i in range(40) %}{% set ns.s = ns.s ~ ns.s %}{% endfor %}x',
        '{% set ns = namespace(l=["x"*1000]) %}{% for i in range(40) %}{% set ns.l = ns.l + ns.l %}{% endfor %}',
        '{{ (["x"*100000]*20)|sum(start="") }}',
    ],
)
def test_templates_cannot_build_huge_values(src):
    from virelo.automation.templating import TemplateProblem, render

    with pytest.raises(TemplateProblem, match="too large"):
        render(src, {"trigger": {}})


def test_ordinary_template_arithmetic_still_works():
    from virelo.automation.templating import render

    out = render(
        '{{ ["a","b"]|join(",") }} {{ [1,2]|sum }} {{ "x" + "y" }} {{ [1] + [2] }} {{ "ab" * 3 }}', {}
    )
    assert out == "a,b 3 xy [1, 2] ababab"


async def test_secrets_never_reach_run_history_even_encoded():
    from tests.unit.test_automation_executors import rc, run
    from virelo.automation.executors import NodeError

    secret = "tok+abc/123=="
    seen: list[httpx.Request] = []

    def handler(req):
        seen.append(req)
        return httpx.Response(500, text="no")

    c = rc(secrets={"TOKEN": secret}, secret_hosts={"TOKEN": ["api.example.com"]})
    out = await run(
        "http.request",
        c,
        transport=httpx.MockTransport(handler),
        method="POST",
        url="https://api.example.com/x?k={{ secrets.TOKEN|urlencode }}",
        body='{"k": "{{ secrets.TOKEN|reverse }}", "p": "{{ secrets.TOKEN[0:6] }}"}',
        fail_on_status=False,
    )
    assert seen and "tok%2Babc" in str(seen[0].url)  # the request itself carries the secret
    recorded = json.dumps({"in": out.input, "out": out.output})
    for leak in ("tok%2Babc", "tok+ab", secret[::-1], "123"):
        assert leak not in recorded, leak
    assert out.input["url"] == "https://api.example.com/[secret]" and out.input["body"] == "[secret]"
    # an error message would quote the secret: hidden
    with pytest.raises(NodeError) as e:
        await run(
            "http.request",
            c,
            transport=httpx.MockTransport(handler),
            url="https://api.example.com/",
            headers={"X": "{{ trigger[secrets.TOKEN] + 1 }}"},
        )
    assert secret not in str(e.value) and "details hidden" in str(e.value)
    # a failing status names the host only
    with pytest.raises(NodeError) as e:
        await run(
            "http.request",
            c,
            transport=httpx.MockTransport(handler),
            url="https://api.example.com/x?k={{ secrets.TOKEN|urlencode }}",
        )
    assert "tok" not in str(e.value) and "api.example.com" in str(e.value)


def test_incoming_webhooks_drop_secret_headers_and_refuse_nan():
    from fastapi import HTTPException
    from starlette.requests import Request

    from virelo.api.routers.hooks import _headers, _parse

    raw = [
        (b"content-type", b"application/json"),
        (b"x-gitlab-token", b"shared-secret"),
        (b"x-api-key", b"k"),
        (b"x-github-event", b"push"),
        (b"x-hub-signature-256", b"sha256=abc"),
        (b"authorization", b"Bearer t"),
    ]
    h = _headers(Request({"type": "http", "headers": raw}))
    assert h == {
        "content-type": "application/json",
        "x-github-event": "push",
        "x-hub-signature-256": "sha256=abc",
    }
    for bad in (b'{"a": NaN}', b"[Infinity]", b"-Infinity"):
        with pytest.raises(HTTPException) as e:
            _parse(bad, "application/json")
        assert e.value.status_code == 400


def test_a_bad_schedule_node_does_not_break_listings():
    from virelo.automation import graph as G

    raw = {
        "nodes": [
            {"id": "s", "type": "trigger.schedule", "config": {"cron": "0 7 * * *", "x": 1}},
            {"id": "t", "type": "transform", "config": {"template": "x"}},
        ],
        "edges": [{"id": "e", "source": "s", "target": "t"}],
    }
    g, problems = G.validate(raw)
    assert problems  # reported to the author
    assert G.schedule_nodes(g) == [] if g else True  # and no exception


def test_cron_and_names_refuse_lookalike_input():
    from virelo.agents.config import SLUG_RE
    from virelo.automation import cron
    from virelo.automation import graph as G

    for bad in ("² 7 * * *", "0 ٧ * * *", "*/² * * * *"):
        with pytest.raises(cron.CronError):
            cron.parse(bad)
    for rx, ok in ((G.NODE_ID, "step_1"), (G.SECRET_NAME, "API_TOKEN"), (SLUG_RE, "writer")):
        assert rx.match(ok) and not rx.match(ok + "\n")


def test_expression_membership_with_a_list_key_is_a_clear_error():
    from virelo.automation import expr

    for src in ("[1] in trigger", "contains(trigger, [1])"):
        with pytest.raises(expr.ExprError, match="looked up"):
            expr.eval_condition(src, {"trigger": {"a": 1}})
    assert expr.eval_condition('"a" in trigger', {"trigger": {"a": 1}})


# ---------------------------------------------------------------------------- external models, webhooks, evals


async def test_delegated_agents_do_not_reach_external_models_without_acknowledgement(monkeypatch):
    from virelo.agents import activities as act
    from virelo.agents.spec import AgentSpec
    from virelo.byok import service

    acked: set[uuid.UUID] = set()

    async def resolve_model(s, ws, model_id, source):
        return SimpleNamespace(
            external=True, ref="byok:openai:p:m", usage_label="ext:openai:m", label="m (P)"
        )

    async def has_acknowledged(s, user_id):
        return user_id in acked

    monkeypatch.setattr(service, "resolve_model", resolve_model)
    monkeypatch.setattr(service, "has_acknowledged", has_acknowledged)
    agent = SimpleNamespace(workspace_id=uuid.uuid4(), name="Writer")
    user = uuid.uuid4()
    spec = AgentSpec(id="a", key="writer", name="Writer", version=1)
    await act._external_model(None, agent, "m1", spec, user)
    assert spec.model == "" and "has not yet confirmed" in spec.model_error
    acked.add(user)
    spec = AgentSpec(id="a", key="writer", name="Writer", version=1)
    await act._external_model(None, agent, "m1", spec, user)
    assert spec.model == "byok:openai:p:m" and not spec.model_error


async def test_a_binary_webhook_response_is_stored_without_nul():
    from virelo.services import webhooks as wh

    t = httpx.MockTransport(lambda req: httpx.Response(200, content=b"ok\x00\x01binary"))
    res = await wh.attempt(
        "https://h.example/x", "whsec_" + "a" * 43, {"x": 1}, delivery_id="d", attempt_no=1, transport=t
    )
    assert res.ok and "\x00" not in res.body


def test_storable_removes_nul_everywhere():
    from virelo.workflows.activities import storable

    v = {"a\x00": ["x\x00y", {"k": "\x00"}], "n": 1, "t": ("q\x00",)}
    assert storable(v) == {"a�": ["x�y", {"k": "�"}], "n": 1, "t": ["q�"]}
    assert storable("plain") == "plain"


def test_eval_import_and_checks_refuse_deep_nesting_clearly():
    from virelo.api.routers.evals import parse_jsonl
    from virelo.evals.scoring import CHECKS

    cases, errors = parse_jsonl("[" * 100_000 + "\n" + json.dumps({"input": "ok"}))
    assert len(cases) == 1 and errors and errors[0]["line"] == 1
    d: dict = {}
    cur = d
    for _ in range(1500):
        cur["a"] = {}
        cur = cur["a"]
    with pytest.raises(ValidationError, match="nested too deeply"):
        CHECKS.validate_python([{"type": "json_schema", "schema": d}])


async def test_ipv6_base_urls_keep_their_brackets():
    from virelo.byok.http import check_base_url

    out = await check_base_url("http://[fd00::5]:8000/v1/", frozenset({"[fd00::5]:8000", "fd00::5:8000"}))
    assert out == "http://[fd00::5]:8000/v1"
    httpx.URL(out)  # parses again


def test_social_events_are_in_the_catalogue():
    from virelo.services.events import EVENT_TYPES, validate_filters

    assert {"social.post.published", "social.post.failed"} <= set(EVENT_TYPES)
    assert validate_filters(["social.*"]) == ["social.*"]
