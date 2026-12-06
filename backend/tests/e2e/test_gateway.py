# SPDX-License-Identifier: AGPL-3.0-or-later
"""End-to-end test of the model gateway against the running stack and its real model servers, through Traefik.

Covers: inference keys (refused by the rest of the API), key restrictions (models, protocols, daily tokens),
expiry and revocation, /v1/models, OpenAI Chat Completions (plain, streamed, tool calls), Completions,
Responses (plain, streamed, retrieval by its owner only), Anthropic Messages (plain, streamed, tool use,
count_tokens), embeddings, rerank, autocomplete when an autocomplete model is installed, the request log and
its row-level security.

Run with:  infrastructure/tests/e2e.sh tests/e2e/test_gateway.py
"""

from __future__ import annotations

import json
import os
import time

import httpx
import pytest
from sqlalchemy import text

from tests.e2e.test_m1_flow import (  # noqa: F401  (fixtures)
    BASE,
    PW,
    client,
    make_admin,
    owner_db,
    reset_rate_limits,
    signup_and_activate,
)
from tests.e2e.test_m2_flow import admin_client

TOOL_OPENAI = {
    "type": "function",
    "function": {
        "name": "get_weather",
        "description": "Current weather for a city",
        "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]},
    },
}
TOOL_ANTHROPIC = {
    "name": "get_weather",
    "description": "Current weather for a city",
    "input_schema": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]},
}
ASK = [{"role": "user", "content": "Use the get_weather tool to look up the weather in Paris."}]


def gw(key: str | None, **headers: str) -> httpx.Client:
    h = dict(headers)
    if key:
        h["Authorization"] = f"Bearer {key}"
    return httpx.Client(base_url=BASE, headers=h, timeout=300)


def events(r: httpx.Response) -> list[tuple[str | None, dict | str]]:
    out: list[tuple[str | None, dict | str]] = []
    for block in r.text.split("\n\n"):
        ev, data = None, []
        for line in block.splitlines():
            if line.startswith("event:"):
                ev = line[6:].strip()
            elif line.startswith("data:"):
                data.append(line[5:].strip())
        if data:
            d = "\n".join(data)
            out.append((ev, d if d == "[DONE]" else json.loads(d)))
    return out


def new_key(c: httpx.Client, **body) -> str:
    r = c.post("/api/auth/api-keys", json={"name": "e2e-gateway", **body})
    assert r.status_code == 201, r.text
    return r.json()["key"]


def wait_key_cache() -> None:
    time.sleep(6)  # the gateway caches key lookups for 5 seconds


def test_gateway(owner_db):  # noqa: F811
    admin = admin_client(owner_db)
    _, alice = signup_and_activate(owner_db, admin, "alice")
    _, bob = signup_and_activate(owner_db, admin, "bob")

    key = new_key(alice, kind="inference")
    bob_key = new_key(bob, kind="inference")
    api_key = new_key(alice)  # an ordinary API key works on the gateway too

    # --- an inference key is refused everywhere but the gateway
    with gw(key) as c:
        assert c.get("/api/auth/me").status_code == 401
        assert c.get("/api/workspaces").status_code == 401
    with gw(api_key) as c:
        assert c.get("/api/auth/me").status_code == 200

    # --- authentication errors, in each protocol's shape
    with gw(None) as c:
        r = c.post("/v1/chat/completions", json={"model": "virelo-coder"})
        assert r.status_code == 401 and r.json()["error"]["type"] == "authentication_error"
        r = c.post("/anthropic/v1/messages", json={"model": "virelo-coder"}, headers={"x-api-key": "vk_nope"})
        assert r.status_code == 401 and r.json()["type"] == "error"

    # --- models
    with gw(key) as c:
        models = c.get("/v1/models").json()["data"]
        ids = {m["id"] for m in models}
        assert {"virelo-general", "virelo-coder", "virelo-embedding"} <= ids, ids
        coder = next(m for m in models if m["id"] == "virelo-coder")
        assert coder["virelo"]["available"] and coder["virelo"]["context_length"]
        assert "anthropic" in coder["virelo"]["protocols"]
        assert c.get("/v1/models/virelo-coder").json()["id"] == "virelo-coder"
        assert c.get("/v1/models/gpt-4").status_code == 404
        am = c.get("/anthropic/v1/models").json()
        assert "virelo-coder" in {m["id"] for m in am["data"]}

    with gw(key, **{"User-Agent": "virelo-e2e/1"}) as c:
        # --- OpenAI Chat Completions
        r = c.post("/v1/chat/completions", json={"model": "virelo-coder-fast", "max_tokens": 200,
                                                  "messages": [{"role": "user", "content": "Say OK."}]})  # fmt: skip
        assert r.status_code == 200, r.text
        j = r.json()
        assert j["model"] == "virelo-coder-fast" and j["usage"]["prompt_tokens"] > 0
        assert r.headers["x-request-id"]

        r = c.post("/v1/chat/completions", json={"model": "virelo-coder", "max_tokens": 400, "messages": ASK,
                                                  "tools": [TOOL_OPENAI], "tool_choice": "required"})  # fmt: skip
        assert r.status_code == 200, r.text
        calls = r.json()["choices"][0]["message"].get("tool_calls") or []
        assert calls and calls[0]["function"]["name"] == "get_weather", r.text
        assert "paris" in json.loads(calls[0]["function"]["arguments"])["city"].lower()

        r = c.post("/v1/chat/completions", json={"model": "virelo-coder-fast", "max_tokens": 200, "stream": True,
                                                  "messages": [{"role": "user", "content": "Count to 3."}]})  # fmt: skip
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
        ev = events(r)
        assert ev[-1][1] == "[DONE]"
        chunks = [d for _, d in ev if isinstance(d, dict)]
        assert all(d["model"] == "virelo-coder-fast" for d in chunks)
        assert not any("usage" in d and d.get("usage") for d in chunks)  # not asked for: hidden

        r = c.post("/v1/chat/completions", json={"model": "virelo-coder-fast", "max_tokens": 50, "stream": True,
                                                  "stream_options": {"include_usage": True},
                                                  "messages": [{"role": "user", "content": "Hi"}]})  # fmt: skip
        assert any(isinstance(d, dict) and d.get("usage") for _, d in events(r))

        # --- legacy Completions
        r = c.post(
            "/v1/completions", json={"model": "virelo-general", "prompt": "def add(a, b):", "max_tokens": 20}
        )
        assert r.status_code == 200 and r.json()["choices"][0]["text"] is not None, r.text

        # --- OpenAI Responses
        r = c.post(
            "/v1/responses", json={"model": "virelo-coder-fast", "input": "Say OK.", "max_output_tokens": 200}
        )
        assert r.status_code == 200, r.text
        resp = r.json()
        assert resp["object"] == "response" and resp["model"] == "virelo-coder-fast"
        r = c.post("/v1/responses", json={"model": "virelo-coder", "input": ASK[0]["content"], "stream": True,
                                          "tools": [{"type": "function", **TOOL_OPENAI["function"]}],
                                          "tool_choice": "required", "max_output_tokens": 400})  # fmt: skip
        assert r.status_code == 200, r.text
        types = [d.get("type") for _, d in events(r) if isinstance(d, dict)]
        assert types[0] == "response.created" and "response.completed" in types, types
        assert (
            "response.function_call_arguments.delta" in types
            or "response.function_call_arguments.done" in types
        )

        # --- Anthropic Messages
        r = c.post("/anthropic/v1/messages", headers={"anthropic-version": "2023-06-01"},
                   json={"model": "virelo-coder-fast", "max_tokens": 200,
                         "messages": [{"role": "user", "content": "Say OK."}]})  # fmt: skip
        assert r.status_code == 200, r.text
        m = r.json()
        assert m["type"] == "message" and m["model"] == "virelo-coder-fast" and m["usage"]["input_tokens"] > 0
        r = c.post("/anthropic/v1/messages", json={"model": "virelo-coder", "max_tokens": 400, "messages": ASK,
                                                    "tools": [TOOL_ANTHROPIC], "tool_choice": {"type": "any"}})  # fmt: skip
        assert r.status_code == 200, r.text
        uses = [b for b in r.json()["content"] if b["type"] == "tool_use"]
        assert uses and uses[0]["name"] == "get_weather" and "paris" in uses[0]["input"]["city"].lower(), (
            r.text
        )
        r = c.post("/anthropic/v1/messages", json={"model": "virelo-coder-fast", "max_tokens": 100, "stream": True,
                                                    "messages": [{"role": "user", "content": "Hi"}]})  # fmt: skip
        ev = events(r)
        assert ev[0][0] == "message_start" and ev[-1][0] == "message_stop", ev[:2]
        assert ev[0][1]["message"]["model"] == "virelo-coder-fast"
        r = c.post("/anthropic/v1/messages/count_tokens",
                   json={"model": "virelo-coder", "messages": [{"role": "user", "content": "Hello there"}]})  # fmt: skip
        assert r.status_code == 200 and r.json()["input_tokens"] > 0, r.text

        # --- embeddings and rerank
        r = c.post("/v1/embeddings", json={"model": "virelo-embedding", "input": ["hello", "world"]})
        assert r.status_code == 200, r.text
        assert len(r.json()["data"]) == 2 and len(r.json()["data"][0]["embedding"]) == 1024
        r = c.post("/v1/rerank", json={"model": "virelo-reranker", "query": "capital of France", "top_n": 1,
                                       "return_documents": True,
                                       "documents": ["Berlin is in Germany.", "Paris is the capital of France."]})  # fmt: skip
        assert r.status_code == 200, r.text
        assert r.json()["results"][0]["index"] == 1 and r.json()["results"][0]["document"]["text"].startswith(
            "Paris"
        )

        # --- wrong endpoint for a model, unknown model, bad body
        assert c.post("/v1/embeddings", json={"model": "virelo-coder", "input": "x"}).status_code == 400
        assert c.post("/v1/chat/completions", json={"model": "nope", "messages": []}).status_code == 404
        assert (
            c.post(
                "/v1/chat/completions", content=b"{", headers={"content-type": "application/json"}
            ).status_code
            == 400
        )

        # --- autocomplete, when an autocomplete model is installed (VIRELO_E2E_AUTOCOMPLETE=1: it must be)
        auto = next((m for m in c.get("/v1/models", params={"all": "true"}).json()["data"]
                     if m["id"] == "virelo-autocomplete"), None)  # fmt: skip
        if os.environ.get("VIRELO_E2E_AUTOCOMPLETE") == "1":
            assert auto and auto["virelo"]["available"], auto
        if auto and auto["virelo"]["available"]:
            r = c.post("/v1/ide/completions", json={"prefix": "def fibonacci(n):\n    ", "suffix": "\n\nprint(fibonacci(10))\n",
                                                    "path": "fib.py", "max_tokens": 48})  # fmt: skip
            assert r.status_code == 200, r.text
            assert r.json()["object"] == "ide.completion" and r.json()["completion"].strip()
            # One line in the middle of a line: the gateway stops at the line's end and drops what already follows.
            r = c.post("/v1/ide/completions", json={"prefix": "def add(a, b):\n    return a", "suffix": "\n",
                                                    "max_lines": 1})  # fmt: skip
            assert r.status_code == 200 and "\n" not in r.json()["completion"], r.text
            # Context files reach the model: it completes with a name defined only in another file.
            r = c.post("/v1/ide/completions", json={
                "prefix": "from geometry import circle_area\n\nprint(", "suffix": ")\n", "path": "main.py",
                "context": [{"path": "geometry.py", "text": "import math\n\ndef circle_area(radius):\n    return math.pi * radius ** 2\n"}],
                "max_lines": 1})  # fmt: skip
            assert r.status_code == 200 and "circle_area" in r.json()["completion"], r.text

    # --- the stored response: its owner may fetch it, nobody else
    with gw(key) as c:
        got = c.get(f"/v1/responses/{resp['id']}")
        assert got.status_code in (200, 404)  # 404 when the server keeps no responses (store=false)
    with gw(bob_key) as c:
        assert c.get(f"/v1/responses/{resp['id']}").status_code == 404

    # --- the request log: rows with tokens and timing; each user sees only their own
    time.sleep(1)
    with owner_db.begin() as db:
        rows = db.execute(
            text("SELECT protocol, alias, status_code, prompt_tokens, completion_tokens, ttft_ms, client, tool_calls "
                 "FROM gateway_requests g JOIN api_keys k ON k.id = g.key_id "
                 "WHERE k.key_hash = encode(sha256(:k), 'hex')"),
            {"k": key.encode()},
        ).all()  # fmt: skip
    protocols = {r.protocol for r in rows}
    assert {"openai_chat", "openai_responses", "anthropic", "embeddings", "rerank"} <= protocols, protocols
    ok = [r for r in rows if r.status_code == 200 and r.protocol == "openai_chat"]
    assert ok and all(r.prompt_tokens for r in ok) and any(r.ttft_ms for r in ok)
    assert any(r.tool_calls for r in rows) and all(r.client == "virelo-e2e/1" for r in ok)

    # --- restrictions: models, protocols, tokens per day
    only_embed = new_key(alice, kind="inference", allowed_models=["virelo-embedding"])
    only_anthropic = new_key(alice, kind="inference", allowed_protocols=["anthropic"])
    tiny = new_key(alice, kind="inference", tokens_per_day=1)
    assert (
        alice.post("/api/auth/api-keys", json={"name": "x", "allowed_models": ["no-such-alias"]}).status_code
        == 422
    )
    with gw(only_embed) as c:
        assert {m["id"] for m in c.get("/v1/models").json()["data"]} == {"virelo-embedding"}
        assert (
            c.post("/v1/chat/completions", json={"model": "virelo-coder", "messages": []}).status_code == 404
        )
        assert c.post("/v1/embeddings", json={"model": "virelo-embedding", "input": "x"}).status_code == 200
    with gw(only_anthropic) as c:
        r = c.post("/v1/chat/completions", json={"model": "virelo-coder", "messages": []})
        assert r.status_code == 403 and r.json()["error"]["code"] == "protocol_not_allowed"
    with gw(tiny) as c:
        body = {
            "model": "virelo-coder-fast",
            "max_tokens": 20,
            "messages": [{"role": "user", "content": "Hi"}],
        }
        assert c.post("/v1/chat/completions", json=body).status_code == 200
        time.sleep(1)
        r = c.post("/v1/chat/completions", json=body)
        assert (
            r.status_code == 429
            and r.json()["error"]["code"] == "tokens_exhausted"
            and r.headers["retry-after"]
        )

    # --- expiry and revocation take effect within the cache time
    with owner_db.begin() as db:
        db.execute(
            text("UPDATE api_keys SET expires_at = now() - interval '1 minute' "
                 "WHERE key_hash = encode(sha256(:k), 'hex')"),
            {"k": only_embed.encode()},
        )  # fmt: skip
    kid = next(k["id"] for k in alice.get("/api/auth/api-keys").json() if k["kind"] == "inference"
               and k["allowed_protocols"] == ["anthropic"])  # fmt: skip
    assert alice.delete(f"/api/auth/api-keys/{kid}").status_code == 204
    wait_key_cache()
    with gw(only_embed) as c:
        r = c.post("/v1/embeddings", json={"model": "virelo-embedding", "input": "x"})
        assert r.status_code == 401 and "expired" in r.json()["error"]["message"]
    with gw(only_anthropic) as c:
        assert c.post("/anthropic/v1/messages", json={"model": "virelo-coder"}).status_code == 401


@pytest.mark.parametrize("path", ["/v1/metrics", "/metrics", "/healthz", "/anthropic/metrics"])
def test_no_metrics_on_the_public_entrypoint(path):
    """Neither the gateway's nor Traefik's metrics are reachable through Traefik's public entrypoint."""
    with httpx.Client(base_url=BASE, timeout=30) as c:
        r = c.get(path)
    assert "virelo_gateway_" not in r.text and "traefik_" not in r.text and "go_gc_duration" not in r.text
