# SPDX-License-Identifier: AGPL-3.0-or-later
"""Load test of the model gateway: streamed chat and autocomplete at rising concurrency. Run by gateway-load.sh.

Reads the base URL from VIRELO_LIVE_BASE_URL and models-only keys (one per throwaway user, comma-separated) from
VIRELO_LOAD_KEYS. Requests go to the keys in turn, so N keys load the gateway as N people. Prints one JSON line
per (endpoint, concurrency) step and a Markdown table at the end. Keys are never printed.
"""

from __future__ import annotations

import asyncio
import json
import os
import statistics
import sys
import time
from typing import Any

import httpx

BASE = os.environ["VIRELO_LIVE_BASE_URL"].rstrip("/")
KEYS = [k for k in os.environ["VIRELO_LOAD_KEYS"].split(",") if k]
LEVELS = [int(x) for x in os.environ.get("VIRELO_LOAD_LEVELS", "1,2,4,8,16,32").split(",")]
ROUNDS = int(os.environ.get("VIRELO_LOAD_ROUNDS", "3"))  # requests per concurrent client at each level
CHAT_TOKENS = int(os.environ.get("VIRELO_LOAD_CHAT_TOKENS", "256"))
ENDPOINTS = os.environ.get("VIRELO_LOAD_ENDPOINTS", "chat,autocomplete").split(",")
# The Host header to send when BASE is the server's own Traefik (gateway-load.sh --local), not the public URL.
HOST = os.environ.get("VIRELO_LOAD_HOST", "")

PROMPT = (
    "Explain, in about 150 words, how a hash map handles collisions, then give a short Python example of "
    "separate chaining."
)
PREFIX = "import math\n\n\ndef area_of_circle(radius: float) -> float:\n    "
SUFFIX = "\n\n\ndef main() -> None:\n    print(area_of_circle(2.0))\n"


def pct(xs: list[float], p: float) -> float | None:
    if not xs:
        return None
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, round(p / 100 * (len(xs) - 1)))], 3)


async def chat(c: httpx.AsyncClient, key: str) -> dict[str, Any]:
    body = {
        "model": "virelo-coder-fast",
        "messages": [{"role": "user", "content": PROMPT}],
        "max_tokens": CHAT_TOKENS,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    t0 = time.monotonic()
    ttft = None
    tokens = 0
    async with c.stream("POST", "/v1/chat/completions", json=body, headers={"Authorization": f"Bearer {key}"}) as r:
        if r.status_code != 200:
            await r.aread()
            return {"status": r.status_code, "total": time.monotonic() - t0}
        async for line in r.aiter_lines():
            if not line.startswith("data: ") or line == "data: [DONE]":
                continue
            ev = json.loads(line[6:])
            delta = (ev.get("choices") or [{}])[0].get("delta") or {}
            if ttft is None and (delta.get("content") or delta.get("reasoning_content") or delta.get("reasoning")):
                ttft = time.monotonic() - t0
            if ev.get("usage"):
                tokens = ev["usage"].get("completion_tokens") or 0
    return {"status": 200, "ttft": ttft, "total": time.monotonic() - t0, "tokens": tokens}


async def autocomplete(c: httpx.AsyncClient, key: str) -> dict[str, Any]:
    body = {"prefix": PREFIX, "suffix": SUFFIX, "path": "geometry.py", "max_tokens": 48, "max_lines": 1}
    t0 = time.monotonic()
    r = await c.post("/v1/ide/completions", json=body, headers={"Authorization": f"Bearer {key}"})
    total = time.monotonic() - t0
    if r.status_code != 200:
        return {"status": r.status_code, "total": total}
    usage = r.json().get("usage") or {}
    return {"status": 200, "ttft": total, "total": total, "tokens": usage.get("completion_tokens") or 0}


async def step(name: str, level: int) -> dict[str, Any]:
    fn = chat if name == "chat" else autocomplete
    results: list[dict[str, Any]] = []
    limits = httpx.Limits(max_connections=level + 4, max_keepalive_connections=level + 4)
    headers = {"Host": HOST} if HOST else {}
    timeout = httpx.Timeout(180, connect=20)
    async with httpx.AsyncClient(base_url=BASE, timeout=timeout, limits=limits, headers=headers) as c:

        async def client(i: int) -> None:
            for j in range(ROUNDS):
                key = KEYS[(i + j * level) % len(KEYS)]
                try:
                    results.append(await fn(c, key))
                except httpx.HTTPError as e:
                    results.append({"status": type(e).__name__, "total": None})

        t0 = time.monotonic()
        await asyncio.gather(*(client(i) for i in range(level)))
        wall = time.monotonic() - t0
    ok = [x for x in results if x["status"] == 200]
    codes: dict[str, int] = {}
    for x in results:
        codes[str(x["status"])] = codes.get(str(x["status"]), 0) + 1
    tokens = sum(x.get("tokens") or 0 for x in ok)
    return {
        "endpoint": name,
        "concurrency": level,
        "requests": len(results),
        "ok": len(ok),
        "codes": codes,
        "ttft_p50": pct([x["ttft"] for x in ok if x.get("ttft") is not None], 50),
        "ttft_p95": pct([x["ttft"] for x in ok if x.get("ttft") is not None], 95),
        "total_p50": pct([x["total"] for x in ok], 50),
        "total_p95": pct([x["total"] for x in ok], 95),
        "req_per_s": round(len(ok) / wall, 2),
        "out_tok_per_s": round(tokens / wall, 1),
        "tok_per_req": round(statistics.mean([x.get("tokens") or 0 for x in ok]), 1) if ok else None,
        "wall_s": round(wall, 1),
    }


async def main() -> int:
    if not KEYS:
        print("no keys", file=sys.stderr)
        return 2
    rows = []
    for name in ENDPOINTS:
        for level in LEVELS:
            row = await step(name, level)
            rows.append(row)
            print(json.dumps(row), flush=True)
    print(f"\nroute: {BASE}{' (Host ' + HOST + ')' if HOST else ''}")
    print(f"keys (users): {len(KEYS)}, requests per client per step: {ROUNDS}, chat max_tokens: {CHAT_TOKENS}\n")
    print(
        "| Endpoint | Concurrent | OK / sent | Other codes | TTFT p50 / p95 (s) | Total p50 / p95 (s) | Req/s | Output tok/s |"
    )
    print("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for r in rows:
        other = ", ".join(f"{k}×{v}" for k, v in r["codes"].items() if k != "200") or "–"
        print(
            f"| {r['endpoint']} | {r['concurrency']} | {r['ok']}/{r['requests']} | {other} | "
            f"{r['ttft_p50']} / {r['ttft_p95']} | {r['total_p50']} / {r['total_p95']} | {r['req_per_s']} | "
            f"{r['out_tok_per_s']} |"
        )
    return 0 if all(r["ok"] == r["requests"] for r in rows) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
