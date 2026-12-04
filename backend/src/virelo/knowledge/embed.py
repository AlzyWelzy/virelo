# SPDX-License-Identifier: AGPL-3.0-or-later
"""Clients for the local embedding (BGE-M3) and reranking (bge-reranker-v2-m3) services (TEI)."""

from __future__ import annotations

import httpx

from virelo.config import get_settings

BATCH = 32
MAX_INPUT_CHARS = 8000


async def embed(texts: list[str]) -> list[list[float]]:
    s = get_settings()
    out: list[list[float]] = []
    async with httpx.AsyncClient(timeout=120, trust_env=False) as c:
        for i in range(0, len(texts), BATCH):
            batch = [t[:MAX_INPUT_CHARS] for t in texts[i : i + BATCH]]
            r = await c.post(
                f"{s.embed_base_url}/embed", json={"inputs": batch, "normalize": True, "truncate": True}
            )
            r.raise_for_status()
            out.extend(r.json())
    return out


async def rerank(query: str, texts: list[str]) -> list[float]:
    """Relevance score per text (same order)."""
    if not texts:
        return []
    s = get_settings()
    async with httpx.AsyncClient(timeout=60, trust_env=False) as c:
        r = await c.post(
            f"{s.rerank_base_url}/rerank",
            json={"query": query[:2000], "texts": [t[:MAX_INPUT_CHARS] for t in texts], "truncate": True},
        )
        r.raise_for_status()
        scores = [0.0] * len(texts)
        for item in r.json():
            scores[item["index"]] = float(item["score"])
        return scores
