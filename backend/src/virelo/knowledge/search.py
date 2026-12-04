# SPDX-License-Identifier: AGPL-3.0-or-later
"""Hybrid retrieval: semantic (pgvector HNSW) + keyword (Postgres full text), fused with reciprocal rank
fusion, then reranked by a cross-encoder. Runs under the caller's row-level security, so only workspaces
the user belongs to are ever searched."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text

from virelo.knowledge.embed import embed, rerank

RRF_K = 60


@dataclass
class Hit:
    chunk_id: int
    document_id: str
    document_title: str
    collection_id: str
    text: str
    meta: dict[str, Any]
    score: float
    source_url: str = ""

    def citation(self) -> str:
        loc = []
        for k in ("page", "slide", "sheet", "heading"):
            if k in self.meta:
                loc.append(f"{k} {self.meta[k]}")
        return f"{self.document_title}" + (f" ({', '.join(loc)})" if loc else "")


async def search(
    s,
    workspace_id: uuid.UUID,
    query: str,
    *,
    collection_ids: list[uuid.UUID] | None = None,
    k: int = 8,
    candidates: int = 40,
    use_rerank: bool = True,
) -> list[Hit]:
    qvec = (await embed([query]))[0]
    filt = "c.workspace_id = :ws"
    params: dict[str, Any] = {"ws": workspace_id, "q": query, "qv": str(qvec), "n": candidates}
    if collection_ids:
        filt += " AND c.collection_id = ANY(:cols)"
        params["cols"] = collection_ids
    sql = f"""
    WITH sem AS (
      SELECT c.id, row_number() OVER (ORDER BY c.embedding <=> CAST(:qv AS vector)) AS r
      FROM knowledge_chunks c WHERE {filt}
      ORDER BY c.embedding <=> CAST(:qv AS vector) LIMIT :n
    ), kw AS (
      SELECT c.id, row_number() OVER (ORDER BY ts_rank_cd(to_tsvector('simple', c.text), q) DESC) AS r
      FROM knowledge_chunks c, websearch_to_tsquery('simple', :q) q
      WHERE {filt} AND to_tsvector('simple', c.text) @@ q
      ORDER BY ts_rank_cd(to_tsvector('simple', c.text), q) DESC LIMIT :n
    ), fused AS (
      SELECT id, sum(1.0 / ({RRF_K} + r)) AS score FROM (SELECT * FROM sem UNION ALL SELECT * FROM kw) u
      GROUP BY id ORDER BY score DESC LIMIT :n
    )
    SELECT c.id, c.document_id, d.title, c.collection_id, c.text, c.meta, f.score, d.source_url
    FROM fused f JOIN knowledge_chunks c ON c.id = f.id JOIN knowledge_documents d ON d.id = c.document_id
    ORDER BY f.score DESC
    """
    rows = (await s.execute(text(sql), params)).all()
    hits = [Hit(r[0], str(r[1]), r[2], str(r[3]), r[4], r[5] or {}, float(r[6]), r[7] or "") for r in rows]
    if use_rerank and len(hits) > 1:
        scores = await rerank(query, [h.text for h in hits])
        for h, sc in zip(hits, scores, strict=True):
            h.score = sc
        hits.sort(key=lambda h: h.score, reverse=True)
    return hits[:k]
