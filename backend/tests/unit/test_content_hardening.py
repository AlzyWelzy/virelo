# SPDX-License-Identifier: AGPL-3.0-or-later
"""Regression tests for the content hardening pass: chat input, knowledge, files and jobs."""

from __future__ import annotations

import io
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
        assert any(getattr(m, "le", None) for m in limit.metadata), path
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

    def down(request):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(down), **kw))
    monkeypatch.setattr(activities, "_context_tokens", None)
    assert await activities.model_context_tokens() == activities.DEFAULT_CONTEXT_TOKENS
    assert activities._context_tokens is None  # not cached: asked again next turn
