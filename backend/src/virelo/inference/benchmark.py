# SPDX-License-Identifier: AGPL-3.0-or-later
"""Model benchmarks measured on this installation's own hardware, never quoted from specifications.

- chat: time to first token (TTFT) and decode speed for one stream, then aggregate throughput with several
  concurrent streams, against the OpenAI-compatible server (vLLM or llama.cpp).
- embedding / rerank: batch latency and throughput against Text Embeddings Inference.

The `models.benchmark` job (jobs/handlers/models_benchmark.py) runs these and stores the result in
`ai_models.benchmark`. The endpoints are the installation's own internal services, never user-supplied URLs.
"""

from __future__ import annotations

import asyncio
import json
import statistics
import time
from typing import Any

import httpx

from virelo.config import get_settings

# Tests replace this with an httpx.MockTransport.
TRANSPORT: httpx.AsyncBaseTransport | None = None

CHAT_PROMPT = (
    "Write a detailed, well-structured explanation of how a refrigerator works, covering the refrigeration "
    "cycle, the role of the compressor, condenser, expansion valve and evaporator, and common energy-saving tips."
)
PASSAGE = (
    "Self-hosted software keeps data on hardware its owners control. Benchmarks measured on that hardware are "
    "the only honest basis for capacity planning, because throughput depends on the GPU, memory bandwidth, "
    "batch size, sequence length and concurrent load. "
)


class BenchmarkError(Exception):
    pass


def _client(timeout: float = 300) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=timeout, trust_env=False, transport=TRANSPORT)


async def served_chat_model() -> str:
    s = get_settings()
    async with _client(10) as c:
        r = await c.get(s.llm_base_url.rstrip("/") + "/models")
        r.raise_for_status()
        data = r.json().get("data") or []
    return str(data[0].get("root") or data[0].get("id")) if data else ""


async def served_tei_model(base_url: str) -> str:
    async with _client(10) as c:
        r = await c.get(base_url.rstrip("/") + "/info")
        r.raise_for_status()
        return str(r.json().get("model_id") or "")


def matches_repo(served: str, repo: str) -> bool:
    """Whether the identity reported by a server (a path or a repo id) is this catalog repo."""
    if not served:
        return True  # nothing reported; cannot tell, so do not refuse
    s, r = served.lower().rstrip("/"), repo.lower()
    return r in s or s.endswith("/" + r.split("/")[-1]) or s == r.split("/")[-1]


async def _one_stream(c: httpx.AsyncClient, max_tokens: int) -> dict[str, float]:
    s = get_settings()
    body = {
        "model": s.llm_model,
        "messages": [{"role": "user", "content": CHAT_PROMPT}],
        "max_tokens": max_tokens,
        "temperature": 0.7,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    t0 = time.perf_counter()
    first: float | None = None
    deltas = 0
    completion_tokens: int | None = None
    async with c.stream("POST", s.llm_base_url.rstrip("/") + "/chat/completions", json=body) as r:
        if r.status_code >= 400:
            await r.aread()
            raise BenchmarkError(f"inference server returned HTTP {r.status_code}: {r.text[:200]}")
        async for line in r.aiter_lines():
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                chunk = json.loads(data)
            except ValueError:
                continue
            for ch in chunk.get("choices") or []:
                d = ch.get("delta") or {}
                if d.get("content") or d.get("reasoning_content") or d.get("reasoning"):
                    deltas += 1
                    if first is None:
                        first = time.perf_counter()
            u = chunk.get("usage")
            if u and u.get("completion_tokens") is not None:
                completion_tokens = int(u["completion_tokens"])
    end = time.perf_counter()
    if first is None:
        raise BenchmarkError("the model produced no tokens")
    tokens = completion_tokens if completion_tokens is not None else deltas
    decode_s = max(end - first, 1e-6)
    return {
        "ttft_s": first - t0,
        "tokens": float(tokens),
        "total_s": end - t0,
        "decode_tokens_per_s": max(tokens - 1, 0) / decode_s,
    }


async def bench_chat(*, repeats: int = 3, max_tokens: int = 256, concurrency: int = 4) -> dict[str, Any]:
    async with _client() as c:
        await _one_stream(c, 16)  # warm-up (prefix cache, CUDA graphs), not counted
        singles = [await _one_stream(c, max_tokens) for _ in range(repeats)]
        t0 = time.perf_counter()
        multi = await asyncio.gather(*[_one_stream(c, max_tokens) for _ in range(concurrency)])
        wall = time.perf_counter() - t0
    total_tokens = sum(m["tokens"] for m in multi)
    return {
        "single_stream": {
            "runs": repeats,
            "ttft_s": round(statistics.median(x["ttft_s"] for x in singles), 3),
            "tokens_per_s": round(statistics.median(x["decode_tokens_per_s"] for x in singles), 1),
            "tokens_per_run": round(statistics.mean(x["tokens"] for x in singles)),
        },
        "concurrent": {
            "streams": concurrency,
            "ttft_s": round(statistics.median(x["ttft_s"] for x in multi), 3),
            "tokens_per_s_per_stream": round(statistics.mean(x["decode_tokens_per_s"] for x in multi), 1),
            "aggregate_tokens_per_s": round(total_tokens / max(wall, 1e-6), 1),
        },
        "max_tokens": max_tokens,
        "tokens_generated": int(sum(x["tokens"] for x in singles) + total_tokens),
    }


async def _timed_post(c: httpx.AsyncClient, url: str, body: dict[str, Any]) -> float:
    t0 = time.perf_counter()
    r = await c.post(url, json=body)
    if r.status_code >= 400:
        raise BenchmarkError(f"{url} returned HTTP {r.status_code}: {r.text[:200]}")
    return time.perf_counter() - t0


async def bench_embed(*, batch: int = 32, repeats: int = 5) -> dict[str, Any]:
    url = get_settings().embed_base_url.rstrip("/") + "/embed"
    texts = [f"{i}. {PASSAGE * 2}" for i in range(batch)]
    chars = sum(len(t) for t in texts)
    async with _client() as c:
        await _timed_post(c, url, {"inputs": texts[:2], "normalize": True, "truncate": True})  # warm-up
        single = [await _timed_post(c, url, {"inputs": [texts[0]], "truncate": True}) for _ in range(repeats)]
        batched = [await _timed_post(c, url, {"inputs": texts, "truncate": True}) for _ in range(repeats)]
    med = statistics.median(batched)
    return {
        "single_latency_s": round(statistics.median(single), 4),
        "batch_size": batch,
        "batch_latency_s": round(med, 4),
        "texts_per_s": round(batch / med, 1),
        "chars_per_s": round(chars / med),
        "runs": repeats,
    }


async def bench_rerank(*, batch: int = 32, repeats: int = 5) -> dict[str, Any]:
    url = get_settings().rerank_base_url.rstrip("/") + "/rerank"
    texts = [f"{i}. {PASSAGE}" for i in range(batch)]
    body = {
        "query": "Why should benchmarks be measured on your own hardware?",
        "texts": texts,
        "truncate": True,
    }
    async with _client() as c:
        await _timed_post(c, url, {**body, "texts": texts[:2]})  # warm-up
        lat = [await _timed_post(c, url, body) for _ in range(repeats)]
    med = statistics.median(lat)
    return {
        "batch_size": batch,
        "batch_latency_s": round(med, 4),
        "pairs_per_s": round(batch / med, 1),
        "runs": repeats,
    }
