# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

import json

import httpx
import pytest

from virelo.inference import benchmark as B


def sse(chunks: list[dict]) -> bytes:
    return b"".join(f"data: {json.dumps(c)}\n\n".encode() for c in chunks) + b"data: [DONE]\n\n"


def chat_stream(tokens: int, with_usage: bool = True) -> bytes:
    chunks = [{"choices": [{"delta": {"reasoning_content": "thinking"}}]}]
    chunks += [{"choices": [{"delta": {"content": f"t{i} "}}]} for i in range(tokens - 1)]
    if with_usage:
        chunks.append({"choices": [], "usage": {"completion_tokens": tokens, "prompt_tokens": 40}})
    return sse(chunks)


@pytest.fixture
def mock(monkeypatch):
    calls: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        calls.append((request.url.path, body))
        p = request.url.path
        if p.endswith("/models"):
            return httpx.Response(
                200, json={"data": [{"id": "virelo-chat", "root": "/models/openai/gpt-oss-20b"}]}
            )
        if p.endswith("/info"):
            return httpx.Response(200, json={"model_id": "/data/BAAI/bge-m3"})
        if p.endswith("/chat/completions"):
            assert body["stream"] and body["stream_options"] == {"include_usage": True}
            return httpx.Response(200, content=chat_stream(min(body["max_tokens"], 50)))
        if p.endswith("/embed"):
            return httpx.Response(200, json=[[0.1, 0.2]] * len(body["inputs"]))
        if p.endswith("/rerank"):
            return httpx.Response(200, json=[{"index": i, "score": 0.5} for i in range(len(body["texts"]))])
        return httpx.Response(404)

    monkeypatch.setattr(B, "TRANSPORT", httpx.MockTransport(handler))
    return calls


async def test_chat_benchmark(mock):
    out = await B.bench_chat(repeats=2, max_tokens=64, concurrency=3)
    assert out["single_stream"]["runs"] == 2 and out["single_stream"]["tokens_per_run"] == 50
    assert out["single_stream"]["ttft_s"] >= 0 and out["single_stream"]["tokens_per_s"] > 0
    assert out["concurrent"]["streams"] == 3 and out["concurrent"]["aggregate_tokens_per_s"] > 0
    # warm-up + 2 single + 3 concurrent
    assert sum(1 for p, _ in mock if p.endswith("/chat/completions")) == 6
    assert out["tokens_generated"] == 5 * 50


async def test_chat_benchmark_counts_deltas_without_usage(monkeypatch):
    def handler(request):
        return httpx.Response(200, content=chat_stream(10, with_usage=False))

    monkeypatch.setattr(B, "TRANSPORT", httpx.MockTransport(handler))
    out = await B.bench_chat(repeats=1, max_tokens=32, concurrency=1)
    assert out["single_stream"]["tokens_per_run"] == 10


async def test_chat_benchmark_reports_server_errors(monkeypatch):
    monkeypatch.setattr(B, "TRANSPORT", httpx.MockTransport(lambda r: httpx.Response(503, text="loading")))
    with pytest.raises(B.BenchmarkError, match="503"):
        await B.bench_chat(repeats=1, max_tokens=32, concurrency=1)


async def test_embed_and_rerank_benchmarks(mock):
    e = await B.bench_embed(batch=8, repeats=3)
    assert e["batch_size"] == 8 and e["texts_per_s"] > 0 and e["chars_per_s"] > 0
    rr = await B.bench_rerank(batch=8, repeats=3)
    assert rr["pairs_per_s"] > 0
    assert await B.served_chat_model() == "/models/openai/gpt-oss-20b"
    assert await B.served_tei_model("http://embed:80") == "/data/BAAI/bge-m3"


def test_matches_repo():
    assert B.matches_repo("/models/openai/gpt-oss-20b", "openai/gpt-oss-20b")
    assert B.matches_repo("BAAI/bge-m3", "BAAI/bge-m3")
    assert B.matches_repo("/data/bge-m3", "BAAI/bge-m3")
    assert not B.matches_repo("/models/openai/gpt-oss-20b", "ggml-org/Qwen3.5-4B-GGUF")
    assert B.matches_repo("", "anything")
