# SPDX-License-Identifier: AGPL-3.0-or-later
"""Async client parity, SSE parsing and webhook signature verification."""

from __future__ import annotations

import hashlib
import hmac
import json
import time

import httpx
import pytest
from conftest import WS
from test_client import _chat_routes, _chunk_routes

from virelo._core import iter_sse
from virelo.webhooks import WebhookSignatureError, compute_signature, construct_event, verify_signature


async def test_async_chat_stream_and_ask(api, aclient):
    _chat_routes(api, drop_first=True)
    stream = await aclient.chat.stream("hi")
    types = [e.type async for e in stream]
    assert types == ["thinking", "text", "tool_call", "text", "done"]
    assert stream.text == "Hello" and stream.run.status == "succeeded"
    res = await aclient.chat.ask("hi", conversation_id="conv-1")
    assert res.answer == "Hello"


async def test_async_chunked_upload_and_retry(api, aclient):
    state = _chunk_routes(api, fail_complete_once=True)
    api.sequence("PUT", "/api/uploads/u1/parts/3", [httpx.ConnectError("x"), httpx.Response(200, json={})])
    a = await aclient.assets.upload(b"abcdefghij", name="big.bin", chunked=True)
    assert a.size_bytes == 10 and state["complete_calls"] == 2


async def test_async_jobs_and_default_workspace(api, aclient):
    api.on(
        "POST",
        f"/api/workspaces/{WS}/jobs",
        lambda r, m: httpx.Response(201, json={"id": "j", "status": "queued", **json.loads(r.content)}),
    )
    job = await aclient.jobs.submit("knowledge.ingest", {"document_id": "d"})
    assert job.kind == "knowledge.ingest" and job.input == {"document_id": "d"}
    api.on("GET", "/api/jobs/j", {"id": "j", "status": "failed", "error": "no text"})
    job = await aclient.jobs.wait("j")
    assert job.status == "failed" and job.error == "no text"


def test_sse_parser():
    lines = [": comment", "id: 7", "event: x", 'data: {"a":', "data: 1}", "", "", "data: plain", ""]
    msgs = list(iter_sse(lines))
    assert len(msgs) == 2
    assert msgs[0].id == "7" and msgs[0].event == "x" and json.loads(msgs[0].data) == {"a": 1}
    assert msgs[1].data == "plain" and msgs[1].id is None


# ---------------------------------------------------------------------------- webhooks

SECRET = "whsec_test_secret_value_1234567890"
BODY = (
    b'{"created_at":"2026-01-01T00:00:00+00:00","data":{"job_id":"j"},'
    b'"id":"e1","type":"job.succeeded","workspace_id":"w"}'
)


def _header(body=BODY, secret=SECRET, t=None):
    t = int(time.time()) if t is None else t
    return f"t={t},v1={hmac.new(secret.encode(), f'{t}.'.encode() + body, hashlib.sha256).hexdigest()}"


def test_construct_event_accepts_valid_signature():
    ev = construct_event(BODY, _header(), SECRET)
    assert ev.id == "e1" and ev.type == "job.succeeded" and ev.data == {"job_id": "j"}
    assert construct_event(BODY.decode(), _header(), SECRET).id == "e1"


def test_signature_matches_server_algorithm():
    # The same construction the server uses: HMAC-SHA256 over "<t>.<body>" with the whsec_ string as key.
    assert (
        compute_signature(SECRET, BODY, 1700000000)
        == hmac.new(SECRET.encode(), b"1700000000." + BODY, hashlib.sha256).hexdigest()
    )


@pytest.mark.parametrize(
    "header",
    [
        "",
        "t=abc,v1=00",
        "t=1700000000",
        _header(secret="whsec_other"),
        _header(t=int(time.time()) - 3600),
        _header(body=BODY + b" "),
        f"t={int(time.time())},v1=\u00e9\u00e9",  # non-ASCII signature must not raise TypeError
        "t=\u0661\u0662\u0663,v1=00",  # non-ASCII digits
    ],
)
def test_construct_event_rejects_bad_signatures(header):
    with pytest.raises(WebhookSignatureError):
        construct_event(BODY, header, SECRET)


def test_tolerance_can_be_relaxed_and_rotation_with_two_signatures():
    old = int(time.time()) - 3600
    verify_signature(SECRET, BODY, _header(t=old), tolerance=7200)
    t = int(time.time())
    good = compute_signature(SECRET, BODY, t)
    verify_signature(SECRET, BODY, f"t={t},v1={'0' * 64},v1={good}")
