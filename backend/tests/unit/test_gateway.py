# SPDX-License-Identifier: AGPL-3.0-or-later
"""The model gateway (virelo.gateway): metering of recorded streams, priority admission, fill-in-the-middle
prompts, key headers, and the proxy itself against a fake model server (no database: authentication, aliases,
limits and the request log are replaced by stand-ins)."""

from __future__ import annotations

import asyncio
import json
import uuid

import httpx
import pytest

from virelo.gateway import aliases as A
from virelo.gateway import app as G
from virelo.gateway import fim
from virelo.gateway import responses_compat as RC
from virelo.gateway.keys import AuthError, KeyContext, key_from_headers
from virelo.gateway.metering import Meter, SSESplitter, observe_json, process_event, rename_model
from virelo.gateway.scheduler import Busy, PriorityLimiter

# ---------------------------------------------------------------------------- metering


def sse(*objs, event: str | None = None) -> bytes:
    out = b""
    for o in objs:
        head = f"event: {o.get('type')}\n".encode() if event == "typed" else b""
        out += head + b"data: " + json.dumps(o).encode() + b"\n\n"
    return out


def run_stream(m: Meter, raw: bytes, keep: bool, chunk: int = 7) -> list[bytes]:
    """Feed `raw` in small pieces (events split across chunks) and return what would be forwarded."""
    split = SSESplitter()
    out = []
    for i in range(0, len(raw), chunk):
        for ev in split.feed(raw[i : i + chunk]):
            r = process_event(m, ev, keep_usage_chunk=keep)
            if r is not None:
                out.append(r)
    return out


CHAT_STREAM = (
    sse(
        {"id": "c1", "model": "virelo-chat", "choices": [{"index": 0, "delta": {"role": "assistant"}}]},
        {"id": "c1", "model": "virelo-chat", "choices": [{"index": 0, "delta": {"reasoning_content": "hm"}}]},
        {
            "id": "c1",
            "model": "virelo-chat",
            "choices": [
                {
                    "index": 0,
                    "delta": {"tool_calls": [{"index": 0, "id": "call_1", "function": {"name": "f"}}]},
                }
            ],
        },
        {
            "id": "c1",
            "model": "virelo-chat",
            "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
        },
        {
            "id": "c1",
            "model": "virelo-chat",
            "choices": [],
            "usage": {"prompt_tokens": 12, "completion_tokens": 9},
        },
    )
    + b"data: [DONE]\n\n"
)


def test_chat_stream_usage_chunk_dropped_unless_asked():
    m = Meter("openai_chat", "virelo-coder", "virelo-chat")
    out = run_stream(m, CHAT_STREAM, keep=False)
    assert (m.prompt_tokens, m.completion_tokens, m.tool_calls, m.finish) == (12, 9, 1, "tool_calls")
    assert m.ttft_ms is not None
    assert (
        len(out) == 5
    )  # four choice chunks and [DONE]; the usage-only chunk the client did not ask for is gone
    assert all(b'"usage"' not in e for e in out)
    assert b'"model":"virelo-coder"' in out[0] and b"virelo-chat" not in b"".join(out)
    assert out[-1] == b"data: [DONE]\n\n"

    m2 = Meter("openai_chat", "virelo-coder", "virelo-chat")
    out2 = run_stream(m2, CHAT_STREAM, keep=True)
    assert len(out2) == 6 and b'"usage"' in out2[4]


def test_anthropic_stream():
    raw = sse(
        {
            "type": "message_start",
            "message": {"id": "m1", "model": "virelo-chat", "usage": {"input_tokens": 30}},
        },
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Hi"}},
        {
            "type": "content_block_start",
            "index": 1,
            "content_block": {"type": "tool_use", "id": "t", "name": "x"},
        },
        {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 17}},
        {"type": "message_stop"},
        event="typed",
    )
    m = Meter("anthropic", "virelo-coder", "virelo-chat")
    out = run_stream(m, raw, keep=False)
    assert (m.prompt_tokens, m.completion_tokens, m.tool_calls, m.finish) == (30, 17, 1, "tool_use")
    assert len(out) == 6
    assert out[0].startswith(b"event: message_start\ndata: ")
    assert b'"model":"virelo-coder"' in out[0]


def test_responses_stream_collects_ids_and_usage():
    raw = sse(
        {"type": "response.created", "response": {"id": "resp_1", "model": "virelo-chat"}},
        {"type": "response.output_item.added", "item": {"type": "function_call", "name": "f"}},
        {"type": "response.output_text.delta", "delta": "x"},
        {
            "type": "response.completed",
            "response": {
                "id": "resp_1",
                "status": "completed",
                "usage": {"input_tokens": 5, "output_tokens": 2},
            },
        },
        event="typed",
    )
    m = Meter("openai_responses", "virelo-coder", "virelo-chat")
    run_stream(m, raw, keep=False)
    assert m.response_ids == ["resp_1"]
    assert (m.prompt_tokens, m.completion_tokens, m.tool_calls, m.finish) == (5, 2, 1, "completed")


def test_observe_json_and_rename():
    m = Meter("anthropic", "a", "virelo-chat")
    obj = {"model": "virelo-chat", "usage": {"input_tokens": 3, "output_tokens": 4}, "stop_reason": "end_turn",
           "content": [{"type": "text"}, {"type": "tool_use"}]}  # fmt: skip
    observe_json(m, obj)
    rename_model(obj, "virelo-chat", "a")
    assert (m.prompt_tokens, m.completion_tokens, m.tool_calls, obj["model"]) == (3, 4, 1, "a")


def test_non_json_events_pass_through():
    m = Meter("openai_chat", "a", "s")
    assert process_event(m, b": keep-alive", keep_usage_chunk=False) == b": keep-alive\n\n"
    assert process_event(m, b"data: not json", keep_usage_chunk=False) == b"data: not json\n\n"


# ---------------------------------------------------------------------------- scheduler


async def test_scheduler_priority_order_and_per_user_cap():
    lim = PriorityLimiter(slots=1, per_user=1)
    await lim.acquire("u0", 1)
    order: list[str] = []

    async def want(user: str, prio: int) -> None:
        await lim.acquire(user, prio, timeout=5)
        order.append(user)

    tasks = [asyncio.create_task(want("bg", 3)), asyncio.create_task(want("chat", 1))]
    await asyncio.sleep(0.01)
    tasks.append(asyncio.create_task(want("fim", 0)))
    await asyncio.sleep(0.01)
    for _ in range(3):
        lim.release(order[-1] if order else "u0")
        await asyncio.sleep(0.01)
    await asyncio.gather(*tasks)
    assert order == ["fim", "chat", "bg"]


async def test_scheduler_per_user_limit_lets_others_pass():
    lim = PriorityLimiter(slots=3, per_user=1)
    await lim.acquire("a", 1)
    got = []

    async def want(user):
        await lim.acquire(user, 1, timeout=1)
        got.append(user)

    t1 = asyncio.create_task(want("a"))  # a is at its cap: waits
    await asyncio.sleep(0.01)
    await want("b")  # b is admitted although a queued first
    assert got == ["b"] and lim.active == 2
    lim.release("a")
    await t1
    assert got == ["b", "a"]


async def test_scheduler_busy_and_cancel():
    lim = PriorityLimiter(slots=1, per_user=5)
    await lim.acquire("a", 1)
    with pytest.raises(Busy):
        await lim.acquire("b", 1, timeout=0.05)
    t = asyncio.create_task(lim.acquire("c", 1, timeout=5))
    await asyncio.sleep(0.01)
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t
    lim.release("a")
    assert lim.active == 0 and lim.stats()["waiting"] == 0
    await lim.acquire("d", 1, timeout=0.1)  # the cancelled waiter did not take the slot
    assert lim.active == 1


# ---------------------------------------------------------------------------- fill-in-the-middle


def test_fim_prompt_formats():
    q = fim.TEMPLATES["qwen2.5-coder"]
    p = fim.build_prompt(q, "def f(", "):\n", "src/a.py", [{"path": "src/b.py", "text": "X = 1"}])
    assert (
        p
        == "<|file_sep|>src/b.py\nX = 1\n<|file_sep|>src/a.py\n<|fim_prefix|>def f(<|fim_suffix|>):\n<|fim_middle|>"
    )
    m = fim.TEMPLATES["mellum"]
    assert (
        fim.build_prompt(m, "def f(", "):\n", "a.py", [{"path": "b.py", "text": "X = 1"}])
        == "<filename>b.py\nX = 1\n<filename>a.py\n<fim_suffix>):\n<fim_prefix>def f(<fim_middle>"
    )
    g = fim.TEMPLATES["granite-code"]
    assert fim.build_prompt(g, "a", "b", "x.py") == "<filename>x.py\n<fim_prefix>a<fim_suffix>b<fim_middle>"
    d = fim.TEMPLATES["deepseek-coder"]
    assert fim.build_prompt(d, "a", "b", "x.py") == "<｜fim▁begin｜>a<｜fim▁hole｜>b<｜fim▁end｜>"


def test_fim_transform_clips_and_validates():
    body, path = fim.to_completions(
        {"model": "served", "prefix": "x" * 50_000, "suffix": "y", "max_tokens": 9999, "stop": "\n\n"},
        {"fim": "qwen2.5-coder"},
    )
    assert path == "/completions" and body["max_tokens"] == fim.MAX_TOKENS and body["stream"] is False
    assert len(body["prompt"]) < fim.MAX_PREFIX_CHARS + 100
    assert body["stop"] == [
        "\n\n",
        "<|file_sep|>",
        "<|fim_pad|>",
        "<|repo_name|>",
    ]  # at most 4 (vLLM's limit)
    assert body["skip_special_tokens"] is False
    # The format is recognised from the served model when the alias names none.
    served = {"_served_root": "/models/Qwen/Qwen2.5-Coder-1.5B"}
    one, _ = fim.to_completions(
        {"model": "m", "prefix": "x", "max_lines": 1, "stop": ["a", "b", "c"]}, served
    )
    assert one["stop"] == ["\n", "a", "<|file_sep|>", "<|fim_pad|>"]
    for bad in ({"model": "m"}, {"model": "m", "prefix": 1}, {"model": "m", "prefix": "", "context": "x"},
                {"model": "m", "prefix": "", "max_tokens": "many"}):  # fmt: skip
        with pytest.raises(ValueError):
            fim.to_completions(bad, served)
    with pytest.raises(ValueError):
        fim.to_completions({"model": "m", "prefix": ""}, {"fim": "unknown-family"})
    with pytest.raises(ValueError, match="administrator"):  # neither named nor recognised
        fim.to_completions({"model": "m", "prefix": ""}, {"_served_root": "/models/some/other-model"})
    # An explicit format wins over the recognised one.
    mel, _ = fim.to_completions({"model": "m", "prefix": "p", "suffix": "s"}, {**served, "fim": "mellum"})
    assert mel["prompt"] == "<fim_suffix>s<fim_prefix>p<fim_middle>"


def test_fim_detect_format():
    assert fim.detect_format("/models/Qwen/Qwen2.5-Coder-1.5B") == "qwen2.5-coder"
    assert fim.detect_format("Qwen/Qwen2.5-Coder-7B-Instruct") == "qwen2.5-coder"
    assert fim.detect_format("/models/JetBrains/Mellum-4b-base") == "mellum"
    assert fim.detect_format("/models/ibm-granite/granite-3b-code-base-128k") == "granite-code"
    assert fim.detect_format("bigcode/starcoder2-3b") == "starcoder2"
    assert fim.detect_format("deepseek-ai/deepseek-coder-1.3b-base") == "deepseek-coder"
    assert fim.detect_format("/models/openai/gpt-oss-20b") is None
    assert fim.detect_format(None) is None
    assert all(fmt in fim.TEMPLATES for _, fmt in fim.FAMILY_HINTS)


def test_fim_tidy():
    assert fim.tidy("a, b)", ")\n    return", None) == "a, b"  # drops the bracket that already follows
    assert fim.tidy("one\ntwo\nthree", "", 1) == "one"
    assert fim.tidy("x = 1", "", None) == "x = 1"
    assert fim.tidy("y = 2<|file_sep|>other.py", "", None) == "y = 2"  # cut at a marker


# ---------------------------------------------------------------------------- keys


def test_key_headers():
    assert key_from_headers({"authorization": "Bearer vk_abc"}) == "vk_abc"
    assert key_from_headers({"x-api-key": " vk_def "}) == "vk_def"
    assert key_from_headers({}) is None
    k = KeyContext(uuid.uuid4(), uuid.uuid4(), "inference", False, allowed_models=("virelo-coder",),
                   allowed_protocols=("anthropic",))  # fmt: skip
    assert k.may_use_model("virelo-coder") and not k.may_use_model("virelo-general")
    assert k.may_use_protocol("anthropic") and not k.may_use_protocol("openai_chat")


# ---------------------------------------------------------------------------- the proxy, against a fake vLLM


class Chunks(httpx.AsyncByteStream):
    """A streamed upstream body, delivered in small pieces like a real server-sent event stream."""

    def __init__(self, data: bytes, size: int = 11) -> None:
        self.data, self.size = data, size

    async def __aiter__(self):
        for i in range(0, len(self.data), self.size):
            yield self.data[i : i + self.size]


KEY = KeyContext(uuid.uuid4(), uuid.uuid4(), "inference", False)


@pytest.fixture
def gw(monkeypatch):
    """A gateway app whose upstream is a fake model server; returns (client, seen upstream requests, recorded)."""
    seen: list[dict] = []
    recorded: list[dict] = []

    def upstream(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        seen.append({"path": req.url.path, "body": body, "auth": req.headers.get("authorization")})
        if req.url.path.endswith("/responses"):  # the model calls the last tool it was given
            call = {
                "type": "function_call",
                "call_id": "c1",
                "name": body["tools"][-1]["name"],
                "arguments": "{}",
            }
            done = {"id": "resp_1", "model": body["model"], "status": "completed", "output": [call],
                    "usage": {"input_tokens": 9, "output_tokens": 2}}  # fmt: skip
            if body.get("stream"):
                raw = sse({"type": "response.output_item.added", "item": call},
                          {"type": "response.completed", "response": done}, event="typed")  # fmt: skip
                return httpx.Response(200, stream=Chunks(raw), headers={"content-type": "text/event-stream"})
            return httpx.Response(200, json=done)
        if req.url.path.endswith("/completions") and "prompt" in body:
            return httpx.Response(200, json={"model": body["model"], "choices": [{"text": "a, b)", "finish_reason": "stop"}],
                                             "usage": {"prompt_tokens": 20, "completion_tokens": 3}})  # fmt: skip
        if body.get("stream"):
            return httpx.Response(
                200, stream=Chunks(CHAT_STREAM), headers={"content-type": "text/event-stream"}
            )
        if body.get("messages") == [{"role": "user", "content": "fail"}]:
            return httpx.Response(400, json={"error": {"message": "bad thing", "type": "BadRequestError"}})
        return httpx.Response(200, json={"model": body["model"], "choices": [{"message": {"content": "hi"}}],
                                         "usage": {"prompt_tokens": 4, "completion_tokens": 1}})  # fmt: skip

    async def authenticate(headers, ip=""):
        if headers.get("authorization") != "Bearer vk_good" and headers.get("x-api-key") != "vk_good":
            raise AuthError(401, "Invalid API key.")
        return KEY

    aliases = {
        "virelo-coder": A.Alias("virelo-coder", "llm", "virelo-chat", defaults={"reasoning_effort": "medium"},
                                available=True),
        "virelo-autocomplete": A.Alias("virelo-autocomplete", "coder", "coder-model", available=True,
                                       served_root="/models/Qwen/Qwen2.5-Coder-1.5B"),
        "virelo-down": A.Alias("virelo-down", "llm", "x", available=False),
    }  # fmt: skip

    async def resolve(name):
        return aliases.get(name)

    async def no_limits(key):
        return None

    async def record(key, m, **kw):
        recorded.append({"alias": m.alias, "tokens": (m.prompt_tokens, m.completion_tokens), **kw})

    monkeypatch.setattr(G, "authenticate", authenticate)
    monkeypatch.setattr(A, "resolve", resolve)
    monkeypatch.setattr(G, "check_limits", no_limits)
    monkeypatch.setattr(G, "record", record)
    monkeypatch.setattr(G, "_http", httpx.AsyncClient(transport=httpx.MockTransport(upstream)))
    monkeypatch.setattr(G, "_limiters", {})
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=G.create_app()), base_url="http://gw")
    return client, seen, recorded


async def test_proxy_auth_errors_in_each_protocols_shape(gw):
    client, _, _ = gw
    r = await client.post("/anthropic/v1/messages", json={"model": "virelo-coder"})
    assert r.status_code == 401 and r.json()["type"] == "error"
    assert r.json()["error"]["type"] == "authentication_error"
    r = await client.post(
        "/v1/chat/completions", json={"model": "virelo-coder"}, headers={"x-api-key": "vk_no"}
    )
    assert r.status_code == 401 and r.json()["error"]["type"] == "authentication_error"


async def test_proxy_chat_rewrites_model_and_applies_defaults(gw):
    client, seen, recorded = gw
    r = await client.post("/v1/chat/completions", headers={"authorization": "Bearer vk_good"},
                          json={"model": "virelo-coder", "messages": [{"role": "user", "content": "x"}]})  # fmt: skip
    assert r.status_code == 200 and r.json()["model"] == "virelo-coder"
    up = seen[-1]
    assert up["body"]["model"] == "virelo-chat" and up["body"]["reasoning_effort"] == "medium"
    assert (
        up["auth"].startswith("Bearer ") and "vk_good" not in up["auth"]
    )  # the client's key never reaches vLLM
    await asyncio.sleep(0)
    assert recorded[-1]["tokens"] == (4, 1) and recorded[-1]["status"] == 200


async def test_proxy_unknown_unavailable_and_upstream_errors(gw):
    client, _, _ = gw
    h = {"authorization": "Bearer vk_good"}
    r = await client.post("/v1/chat/completions", headers=h, json={"model": "gpt-4"})
    assert r.status_code == 404 and r.json()["error"]["code"] == "model_not_found"
    r = await client.post("/v1/chat/completions", headers=h, json={"model": "virelo-down"})
    assert r.status_code == 503 and r.headers["retry-after"] == "30"
    r = await client.post("/v1/chat/completions", headers=h, json={"model": "virelo-autocomplete"})
    assert r.status_code == 400  # the autocomplete model does not serve chat
    r = await client.post("/v1/chat/completions", headers=h,
                          json={"model": "virelo-coder", "messages": [{"role": "user", "content": "fail"}]})  # fmt: skip
    assert r.status_code == 400 and r.json()["error"]["message"] == "bad thing"
    r = await client.post(
        "/v1/chat/completions", headers={**h, "content-type": "application/json"}, content=b"{"
    )
    assert r.status_code == 400


async def test_proxy_stream_forces_usage_and_hides_it(gw):
    client, seen, recorded = gw
    r = await client.post("/v1/chat/completions", headers={"authorization": "Bearer vk_good"},
                          json={"model": "virelo-coder", "stream": True, "messages": []})  # fmt: skip
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    assert seen[-1]["body"]["stream_options"] == {"include_usage": True}
    assert b'"usage"' not in r.content and r.content.endswith(b"data: [DONE]\n\n")
    await asyncio.sleep(0.01)
    assert recorded[-1]["tokens"] == (12, 9) and recorded[-1]["stream"] is True
    assert G._limiters["llm"].active == 0  # the slot was released


async def test_ide_completions(gw):
    client, seen, recorded = gw
    r = await client.post("/v1/ide/completions", headers={"x-api-key": "vk_good"},
                          json={"prefix": "f(", "suffix": ")\n", "path": "a.py", "stream": True})  # fmt: skip
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["object"] == "ide.completion" and body["model"] == "virelo-autocomplete"
    assert body["completion"] == "a, b" and body["usage"] == {"prompt_tokens": 20, "completion_tokens": 3}
    up = seen[-1]
    assert up["path"] == "/v1/completions" and up["body"]["model"] == "coder-model"
    assert up["body"]["stream"] is False and up["body"]["prompt"].endswith("<|fim_middle|>")
    await asyncio.sleep(0)
    assert recorded[-1]["priority"] == 0
    r = await client.post("/v1/ide/completions", headers={"x-api-key": "vk_good"}, json={"suffix": "x"})
    assert r.status_code == 400 and "prefix" in r.json()["error"]["message"]


async def test_priority_header_only_lowers(gw):
    client, _, recorded = gw
    h = {"authorization": "Bearer vk_good"}
    await client.post("/v1/chat/completions", headers={**h, "x-virelo-priority": "0"},
                      json={"model": "virelo-coder", "messages": []})  # fmt: skip
    await client.post("/v1/chat/completions", headers={**h, "x-virelo-priority": "3"},
                      json={"model": "virelo-coder", "messages": []})  # fmt: skip
    await asyncio.sleep(0)
    assert [x["priority"] for x in recorded[-2:]] == [1, 3]


# ---------------------------------------------------------------------------- Responses features vLLM lacks

NAMESPACED = {
    "type": "namespace",
    "name": "multi_agent_v1",
    "description": "Sub-agents",
    "tools": [
        {"type": "function", "name": "spawn_agent", "parameters": {"type": "object", "properties": {}}},
        {"type": "function", "name": "exec_command", "parameters": {"type": "object", "properties": {}}},
    ],
}
EXEC = {"type": "function", "name": "exec_command", "parameters": {"type": "object", "properties": {}}}


def test_responses_namespaces_flattened_and_hosted_tools_dropped():
    body = {
        "tools": [EXEC, NAMESPACED, {"type": "web_search", "external_web_access": True}],
        "tool_choice": {"type": "web_search"},
        "input": [
            {"type": "function_call", "call_id": "a", "name": "spawn_agent", "namespace": "multi_agent_v1",
             "arguments": "{}"},
            {"type": "function_call", "call_id": "b", "name": "exec_command", "namespace": "multi_agent_v1",
             "arguments": "{}"},
            {"type": "function_call", "call_id": "c", "name": "exec_command", "arguments": "{}"},
        ],
    }  # fmt: skip
    ns = RC.prepare(body)
    assert [t["name"] for t in body["tools"]] == [
        "exec_command",
        "spawn_agent",
        "multi_agent_v1__exec_command",
    ]
    assert all(t["type"] == "function" for t in body["tools"]) and body["tool_choice"] == "auto"
    assert [(i["name"], "namespace" in i) for i in body["input"]] == [
        ("spawn_agent", False), ("multi_agent_v1__exec_command", False), ("exec_command", False)
    ]  # fmt: skip
    out = {"output": [{"type": "function_call", "name": "multi_agent_v1__exec_command"},
                      {"type": "function_call", "name": "exec_command"}, {"type": "message"}]}  # fmt: skip
    RC.restore_response(out, ns)
    assert out["output"][0] == {
        "type": "function_call",
        "name": "exec_command",
        "namespace": "multi_agent_v1",
    }
    assert "namespace" not in out["output"][1]


def test_responses_only_hosted_tools_leaves_no_tools():
    body = {
        "tools": [{"type": "web_search"}],
        "tool_choice": "auto",
        "parallel_tool_calls": True,
        "input": "hi",
    }
    assert not RC.prepare(body)
    assert body == {"input": "hi"}


PATCH_TOOL = {
    "type": "custom",
    "name": "apply_patch",
    "description": "Edit files.",
    "format": {"type": "grammar", "syntax": "lark", "definition": "start: begin_patch hunk+ end_patch"},
}


def test_responses_custom_tools_become_functions_and_back():
    body = {
        "tools": [EXEC, PATCH_TOOL],
        "tool_choice": {"type": "custom", "name": "apply_patch"},
        "input": [
            {"type": "custom_tool_call", "id": "ctc_1", "call_id": "a", "name": "apply_patch",
             "input": "*** Begin Patch\n*** End Patch\n"},
            {"type": "custom_tool_call_output", "call_id": "a", "output": "Done"},
        ],
    }  # fmt: skip
    ns = RC.prepare(body)
    fn = body["tools"][1]
    assert fn["type"] == "function" and fn["name"] == "apply_patch"
    assert fn["parameters"]["required"] == ["input"] and "start: begin_patch" in fn["description"]
    assert body["tool_choice"] == {"type": "function", "name": "apply_patch"}
    assert body["input"] == [
        {"type": "function_call", "call_id": "a", "name": "apply_patch",
         "arguments": json.dumps({"input": "*** Begin Patch\n*** End Patch\n"})},
        {"type": "function_call_output", "call_id": "a", "output": "Done"},
    ]  # fmt: skip
    out = {"output": [
        {"type": "function_call", "id": "fc_1", "call_id": "b", "name": "apply_patch",
         "arguments": json.dumps({"input": "*** Begin Patch\n"}), "status": "completed"},
        {"type": "function_call", "call_id": "c", "name": "apply_patch", "arguments": "*** Begin Patch\n"},
        {"type": "function_call", "call_id": "d", "name": "exec_command", "arguments": "{}"},
    ]}  # fmt: skip
    RC.restore_response(out, ns)
    assert out["output"][0] == {"type": "custom_tool_call", "id": "fc_1", "call_id": "b", "name": "apply_patch",
                                "input": "*** Begin Patch\n", "status": "completed"}  # fmt: skip
    assert out["output"][1]["type"] == "custom_tool_call" and out["output"][1]["input"] == "*** Begin Patch\n"
    assert out["output"][2]["type"] == "function_call"


async def test_proxy_responses_restores_namespace(gw):
    client, seen, _ = gw
    h = {"authorization": "Bearer vk_good"}
    req = {"model": "virelo-coder", "input": "hi", "tools": [EXEC, NAMESPACED, {"type": "web_search"}]}
    r = await client.post("/v1/responses", headers=h, json=req)
    assert r.status_code == 200, r.text
    assert [t["type"] for t in seen[-1]["body"]["tools"]] == ["function"] * 3
    assert r.json()["output"][0] == {"type": "function_call", "call_id": "c1", "name": "exec_command",
                                     "arguments": "{}", "namespace": "multi_agent_v1"}  # fmt: skip
    r = await client.post("/v1/responses", headers=h, json={**req, "stream": True})
    events = [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: ")]
    assert events[0]["item"]["namespace"] == "multi_agent_v1" and events[0]["item"]["name"] == "exec_command"
    assert events[1]["response"]["output"][0]["namespace"] == "multi_agent_v1"
    assert events[1]["response"]["model"] == "virelo-coder"


async def test_proxy_responses_restores_custom_tool(gw):
    client, seen, _ = gw
    h = {"authorization": "Bearer vk_good"}
    req = {"model": "virelo-coder", "input": "hi", "tools": [EXEC, PATCH_TOOL]}
    r = await client.post("/v1/responses", headers=h, json=req)
    assert r.status_code == 200, r.text
    assert [t["type"] for t in seen[-1]["body"]["tools"]] == ["function", "function"]
    item = r.json()["output"][0]
    assert item["type"] == "custom_tool_call" and item["name"] == "apply_patch" and "arguments" not in item
    r = await client.post("/v1/responses", headers=h, json={**req, "stream": True})
    events = [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: ")]
    assert events[0]["item"]["type"] == "custom_tool_call"
    assert events[1]["response"]["output"][0]["type"] == "custom_tool_call"


async def test_proxy_responses_fills_reasoning_effort(gw):
    client, seen, _ = gw
    h = {"authorization": "Bearer vk_good"}
    base = {"model": "virelo-coder", "input": "hi", "tools": [EXEC]}
    await client.post("/v1/responses", headers=h, json={**base, "reasoning": {"summary": "auto"}})
    assert seen[-1]["body"]["reasoning"] == {"summary": "auto", "effort": "medium"}
    await client.post("/v1/responses", headers=h, json={**base, "reasoning": {"effort": "low"}})
    assert seen[-1]["body"]["reasoning"] == {"effort": "low"}
    await client.post("/v1/responses", headers=h, json=base)
    assert seen[-1]["body"]["reasoning"] == {"effort": "medium"}


# ---------------------------------------------------------------------------- wrong keys


@pytest.fixture
def key_env(monkeypatch):
    from virelo.gateway import keys

    counts: dict[str, int] = {}

    async def hit(key, window_s):
        counts[key] = counts.get(key, 0) + 1
        return counts[key]

    async def reached(key, limit, window_s):
        return counts.get(key, 0) >= limit

    async def lookup(key):
        if key == "vk_good":
            return KeyContext(key_id=uuid.uuid4(), user_id=uuid.uuid4(), kind="api", is_superadmin=False), ""
        return None, "Invalid or revoked API key."

    monkeypatch.setattr(keys, "count_hit", hit)
    monkeypatch.setattr(keys, "limit_reached", reached)
    monkeypatch.setattr(keys, "_lookup", lookup)
    monkeypatch.setenv("VIRELO_GATEWAY_BAD_KEY_LIMIT", "3")
    from virelo.config import get_settings

    get_settings.cache_clear()
    keys.forget_cache()
    yield keys
    keys.forget_cache()
    get_settings.cache_clear()


async def test_too_many_wrong_keys_from_one_address_get_429(key_env):
    for i in range(3):
        with pytest.raises(AuthError) as e:
            await key_env.authenticate({"authorization": f"Bearer vk_bad{i}"}, "1.2.3.4")
        assert e.value.status == 401
    with pytest.raises(AuthError) as e:
        await key_env.authenticate({"authorization": "Bearer vk_good"}, "1.2.3.4")
    assert e.value.status == 429 and e.value.headers["retry-after"] == "60"
    # Another address is unaffected.
    assert (await key_env.authenticate({"authorization": "Bearer vk_good"}, "5.6.7.8")).kind == "api"


async def test_a_full_key_cache_drops_its_oldest_entries(key_env, monkeypatch):
    monkeypatch.setattr(key_env, "CACHE_MAX", 2)
    await key_env.authenticate({"authorization": "Bearer vk_good"}, "")
    for i in range(2):
        with pytest.raises(AuthError):
            await key_env.authenticate({"authorization": f"Bearer vk_bad{i}"}, "")
    assert len(key_env._cache) == 2
    assert key_env.token_hash("vk_good") not in key_env._cache
    assert key_env.token_hash("vk_bad1") in key_env._cache
