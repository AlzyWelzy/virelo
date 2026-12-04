# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sync client: auth, errors, retries, workspaces, chat streaming, uploads, jobs, knowledge, webhooks."""

from __future__ import annotations

import io
import json

import httpx
import pytest
from conftest import BASE, KEY, RUN, WS, sse

import virelo
from virelo import (
    APIConnectionError,
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
    ServerError,
    ValidationError,
)


def test_auth_header_user_agent_and_base_url(api, client):
    client.workspaces.list()
    req = api.requests[-1]
    assert req.headers["authorization"] == f"Bearer {KEY}"
    assert req.headers["user-agent"] == f"virelo-python/{virelo.__version__}"
    assert str(req.url) == f"{BASE}/api/workspaces"


@pytest.mark.parametrize("url", ["https://virelo.test/", "https://virelo.test/api", "https://virelo.test/api/"])
def test_base_url_is_normalised(api, url):
    c = virelo.Client(url, KEY, transport=httpx.MockTransport(api))
    c.workspaces.list()
    assert str(api.requests[-1].url) == f"{BASE}/api/workspaces"


def test_settings_from_environment_and_config_file(api, monkeypatch, tmp_path):
    from virelo._core import save_config

    with pytest.raises(virelo.VireloError, match="No Virelo URL"):
        virelo.Client()
    path = save_config({"base_url": "https://from-file.test", "api_key": "vk_file"})
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    c = virelo.Client(transport=httpx.MockTransport(api))
    assert c.base_url == "https://from-file.test"
    monkeypatch.setenv("VIRELO_BASE_URL", "https://from-env.test")
    monkeypatch.setenv("VIRELO_API_KEY", "vk_env")
    c = virelo.Client(transport=httpx.MockTransport(api))
    c.workspaces.list()
    assert c.base_url == "https://from-env.test"
    assert api.requests[-1].headers["authorization"] == "Bearer vk_env"


@pytest.mark.parametrize(
    ("status", "body", "exc", "message", "code"),
    [
        (404, {"detail": "Workspace not found"}, NotFoundError, "Workspace not found", None),
        (403, {"detail": "Viewers can't start jobs."}, PermissionDeniedError, "Viewers can't start jobs.", None),
        (409, {"detail": {"code": "parts_missing", "missing": [2]}}, ConflictError, "parts_missing", "parts_missing"),
        (
            422,
            {"detail": [{"loc": ["body", "url"], "msg": "Field required"}]},
            ValidationError,
            "url: Field required",
            "validation_error",
        ),
        (500, {"detail": "Internal error"}, ServerError, "Internal error", None),
    ],
)
def test_error_mapping(api, client, status, body, exc, message, code):
    api.on("GET", "/api/jobs/x", lambda req, m: httpx.Response(status, json=body))
    client.max_retries = 0
    with pytest.raises(exc) as ei:
        client.jobs.get("x")
    assert ei.value.message == message and ei.value.status == status and ei.value.code == code
    assert message in str(ei.value)


def test_idempotent_requests_are_retried(api, client):
    api.sequence(
        "GET", "/api/jobs/j", [httpx.Response(503), httpx.ConnectError("boom"), httpx.Response(200, json={"id": "j"})]
    )
    assert client.jobs.get("j").id == "j"
    assert len([r for r in api.requests if r.url.path == "/api/jobs/j"]) == 3


def test_post_is_not_retried_on_503_but_is_on_429(api, client):
    api.sequence("POST", f"/api/workspaces/{WS}/jobs", [httpx.Response(503, json={"detail": "down"})])
    with pytest.raises(ServerError):
        client.jobs.submit("k", {}, WS)
    api.sequence(
        "POST",
        f"/api/workspaces/{WS}/jobs",
        [
            httpx.Response(429, json={"detail": "slow down"}, headers={"retry-after": "1"}),
            httpx.Response(201, json={"id": "j2"}),
        ],
    )
    assert client.jobs.submit("k", {}, WS).id == "j2"


def test_retries_give_up(api, client):
    api.on("GET", "/api/jobs/j", lambda r, m: httpx.Response(429, json={"detail": "Too many requests"}))
    with pytest.raises(RateLimitError):
        client.jobs.get("j")
    assert len([r for r in api.requests if r.url.path == "/api/jobs/j"]) == 3  # 1 + max_retries(2)

    def down(r, m):
        raise httpx.ConnectError("refused")

    api.on("GET", "/api/jobs/k", down)
    with pytest.raises(APIConnectionError, match="Could not reach"):
        client.jobs.get("k")


def test_default_workspace_is_first_and_cached(api, client):
    api.on("GET", f"/api/workspaces/{WS}/assets", [])
    client.assets.list()
    client.assets.list()
    assert len([r for r in api.requests if r.url.path == "/api/workspaces"]) == 1
    c = virelo.Client(BASE, KEY, workspace_id="other", transport=httpx.MockTransport(api))
    api.on("GET", "/api/workspaces/other/assets", [])
    c.assets.list()
    assert api.requests[-1].url.path == "/api/workspaces/other/assets"


# ---------------------------------------------------------------------------- chat


def _chat_routes(api, drop_first=False):
    api.on(
        "POST",
        f"/api/workspaces/{WS}/conversations",
        lambda r, m: httpx.Response(
            201, json={"id": "conv-1", "workspace_id": WS, "title": json.loads(r.content)["title"]}
        ),
    )
    api.on(
        "POST",
        "/api/conversations/conv-1/messages",
        lambda r, m: httpx.Response(
            201,
            json={
                "message": {"id": "m1", "role": "user", "content": json.loads(r.content)["content"], "run_id": "run-1"},
                "run": RUN,
            },
        ),
    )
    done = {**RUN, "status": "succeeded", "usage": {"output_tokens": 3}}
    calls = {"n": 0}

    def events(req, m):
        calls["n"] += 1
        if drop_first and calls["n"] == 1:
            return httpx.Response(
                200, content=sse((0, {"type": "thinking", "delta": "hmm"}), (1, {"type": "text", "delta": "Hel"}))
            )
        start = int(req.headers.get("last-event-id", "-1")) + 1
        evs = [
            (0, {"type": "thinking", "delta": "hmm"}),
            (1, {"type": "text", "delta": "Hel"}),
            (2, {"type": "tool_call", "id": "t", "name": "calculate", "args": {"expression": "1+1"}}),
            (3, {"type": "text", "delta": "lo"}),
            (None, {"type": "done", "run": done}),
        ]
        return httpx.Response(
            200,
            content=sse(*[e for e in evs if e[0] is None or e[0] >= start]),
            headers={"content-type": "text/event-stream"},
        )

    api.on("GET", "/api/runs/run-1/events", events)
    api.on(
        "GET",
        "/api/conversations/conv-1",
        {
            "id": "conv-1",
            "workspace_id": WS,
            "title": "t",
            "messages": [{"id": "m2", "role": "assistant", "content": "Hello", "run_id": "run-1"}],
            "active_runs": [],
            "failed_runs": [],
        },
    )
    return calls


def test_chat_stream(api, client):
    _chat_routes(api)
    stream = client.chat.stream("Say hello")
    events = list(stream)
    assert [e.type for e in events] == ["thinking", "text", "tool_call", "text", "done"]
    assert stream.text == "Hello" and stream.run.status == "succeeded" and stream.conversation_id == "conv-1"
    assert events[2].name == "calculate" and events[2].args == {"expression": "1+1"} and events[1].event_id == "1"
    assert api.json_of(api.last("POST", "/conversations$"))["title"] == "Say hello"
    assert api.last("GET", "/events$").headers["accept"] == "text/event-stream"


def test_chat_stream_resumes_after_drop(api, client):
    calls = _chat_routes(api, drop_first=True)
    stream = client.chat.stream("x", conversation_id="conv-1")
    assert [e.type for e in stream] == ["thinking", "text", "tool_call", "text", "done"]  # no duplicates
    assert calls["n"] == 2
    assert api.last("GET", "/events$").headers["last-event-id"] == "1"
    assert stream.text == "Hello"


def test_chat_ask_returns_saved_answer(api, client):
    _chat_routes(api)
    res = client.chat.ask("hi")
    assert (
        res.ok and res.answer == "Hello" and res.conversation_id == "conv-1" and res.run.usage == {"output_tokens": 3}
    )


# ---------------------------------------------------------------------------- uploads


ASSET = {
    "id": "a1",
    "workspace_id": WS,
    "kind": "document",
    "name": "n.txt",
    "mime": "text/plain",
    "size_bytes": 10,
    "sha256": "x",
    "url": "/api/assets/a1/content",
}


def test_direct_upload(api, client, tmp_path):
    api.on("POST", f"/api/workspaces/{WS}/assets", lambda r, m: httpx.Response(201, json=ASSET))
    f = tmp_path / "n.txt"
    f.write_bytes(b"0123456789")
    seen = []
    a = client.assets.upload(f, on_progress=lambda s, t: seen.append((s, t)))
    assert a.id == "a1" and a.kind == "document" and seen == [(10, 10)]
    body = api.last("POST", "/assets$").content
    assert b'filename="n.txt"' in body and b"0123456789" in body


def _chunk_routes(api, size=10, part=4, fail_complete_once=False):
    state = {"parts": {}, "complete_calls": 0}
    api.on(
        "POST",
        f"/api/workspaces/{WS}/uploads",
        lambda r, m: httpx.Response(
            201,
            json={
                "id": "u1",
                "name": "big.bin",
                "size_bytes": size,
                "part_size": part,
                "part_count": -(-size // part),
                "parts_received": [],
            },
        ),
    )

    def put(r, m):
        state["parts"][int(m.group(1))] = r.content
        return httpx.Response(200, json={})

    api.on("PUT", r"/api/uploads/u1/parts/(\d+)", put)

    def complete(r, m):
        state["complete_calls"] += 1
        if fail_complete_once and state["complete_calls"] == 1:
            state["parts"].pop(2, None)
            return httpx.Response(409, json={"detail": {"code": "parts_missing", "missing": [2]}})
        return httpx.Response(201, json={**ASSET, "size_bytes": size})

    api.on("POST", "/api/uploads/u1/complete", complete)
    api.on(
        "GET",
        "/api/uploads/u1",
        lambda r, m: httpx.Response(
            200,
            json={
                "id": "u1",
                "name": "big.bin",
                "size_bytes": size,
                "part_size": part,
                "part_count": 3,
                "parts_received": sorted(state["parts"]),
            },
        ),
    )
    return state


def test_chunked_upload_sends_exact_parts(api, client):
    state = _chunk_routes(api)
    progress = []
    a = client.assets.upload(b"abcdefghij", name="big.bin", chunked=True, on_progress=lambda s, t: progress.append(s))
    assert a.size_bytes == 10
    assert state["parts"] == {1: b"abcd", 2: b"efgh", 3: b"ij"}
    assert progress == [4, 8, 10]
    assert api.json_of(api.last("POST", "/uploads$")) == {
        "name": "big.bin",
        "size_bytes": 10,
        "mime": "application/octet-stream",
    }


def test_chunked_upload_recovers_missing_parts(api, client):
    state = _chunk_routes(api, fail_complete_once=True)
    client.assets.upload(io.BytesIO(b"abcdefghij"), name="big.bin", chunked=True)
    assert state["complete_calls"] == 2 and state["parts"][2] == b"efgh"


def test_resume_upload_sends_only_missing_parts(api, client):
    state = _chunk_routes(api)
    state["parts"].update({1: b"abcd", 3: b"ij"})
    client.assets.resume_upload("u1", b"abcdefghij")
    puts = [r.url.path for r in api.requests if r.method == "PUT"]
    assert puts == ["/api/uploads/u1/parts/2"]


def test_failed_part_is_retried(api, client):
    _chunk_routes(api)
    api.sequence("PUT", "/api/uploads/u1/parts/1", [httpx.Response(502), httpx.Response(200, json={})])
    client.assets.upload(b"abcdefghij", name="big.bin", chunked=True)
    assert len([r for r in api.requests if r.url.path == "/api/uploads/u1/parts/1"]) == 2


# ---------------------------------------------------------------------------- jobs, knowledge, webhooks, events


def test_jobs_wait(api, client):
    statuses = iter(["queued", "running", "succeeded"])
    api.on(
        "GET",
        "/api/jobs/j",
        lambda r, m: httpx.Response(
            200, json={"id": "j", "status": next(statuses), "progress": 0.5, "output": {"n": 1}}
        ),
    )
    seen = []
    job = client.jobs.wait("j", on_update=lambda j: seen.append(j.status))
    assert job.status == "succeeded" and job.done and seen == ["queued", "running", "succeeded"]


def test_jobs_wait_timeout(api, client):
    api.on("GET", "/api/jobs/j", {"id": "j", "status": "running"})
    with pytest.raises(TimeoutError, match="still running"):
        client.jobs.wait("j", timeout=0)


def test_knowledge_search(api, client):
    api.on(
        "POST",
        f"/api/workspaces/{WS}/knowledge/search",
        {
            "query": "q",
            "results": [
                {
                    "chunk_id": 1,
                    "document_id": "d",
                    "document_title": "Fleet",
                    "collection_id": "c",
                    "text": "1987",
                    "meta": {},
                    "score": 0.9,
                    "source_url": "",
                    "citation": "Fleet (page 2)",
                    "new_field": 1,
                }
            ],
        },
    )
    hits = client.knowledge.search("q", collection_ids=["c"], k=3)
    assert hits[0].citation == "Fleet (page 2)" and hits[0].raw["new_field"] == 1
    assert api.json_of(api.requests[-1]) == {"query": "q", "k": 3, "rerank": True, "collection_ids": ["c"]}


def test_webhooks_and_events(api, client):
    api.on(
        "POST",
        f"/api/workspaces/{WS}/webhooks",
        lambda r, m: httpx.Response(
            201,
            json={
                "id": "h",
                "url": "https://x",
                "events": ["job.*"],
                "secret": "whsec_full_secret",
                "secret_hint": "whsec_full…",
            },
        ),
    )
    hook = client.webhooks.create("https://x", ["job.*"], name="ci")
    assert hook.secret == "whsec_full_secret" and "whsec_full_secret" not in repr(hook)
    assert api.json_of(api.requests[-1]) == {"url": "https://x", "events": ["job.*"], "name": "ci", "active": True}
    api.on("PATCH", "/api/webhooks/h", lambda r, m: httpx.Response(200, json={"id": "h", **json.loads(r.content)}))
    assert client.webhooks.update("h", active=False).active is False
    api.on(
        "GET",
        f"/api/workspaces/{WS}/events",
        [{"id": "e", "type": "job.succeeded", "created_at": "t", "workspace_id": WS, "data": {"job_id": "j"}}],
    )
    evs = client.events.list(type="job.*")
    assert evs[0].data == {"job_id": "j"} and api.requests[-1].url.params["type"] == "job.*"
