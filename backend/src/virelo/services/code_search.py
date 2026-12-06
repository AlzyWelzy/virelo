# SPDX-License-Identifier: AGPL-3.0-or-later
"""Semantic code search over a code project (docs/CODEBASE_INTELLIGENCE.md).

The code index in the project's sandbox (services/sandbox-image/repoindex.py) cuts the project's code and
documentation into chunks: one per function, class or section, plus runs of code outside any definition.
Configuration files are left out, since their values can be secrets. This module embeds the chunks with the
server's embedding model (BGE-M3) and keeps only the vectors and the chunks' places in `code_chunks`. The text
stays in the project and is read from the sandbox when a search needs it.

A search brings the vectors up to date first: only files whose content hash changed are cut and embedded again,
within a time budget, so a large project is embedded over several searches (each answer says how far it is).
It then combines two rankings, nearest vectors and the index's name search, by reciprocal rank fusion, and
orders the best candidates with the reranker. Without the embedding service it falls back to the name search
alone, and says so.
"""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy import delete, func, select, text

from virelo.db import db_session
from virelo.db.models_coding import CodeChunk
from virelo.knowledge.embed import embed, rerank
from virelo.services import coding as ops
from virelo.services.sandbox import SandboxClient, SandboxError, Target

log = logging.getLogger(__name__)

FILES_PAGE = 5000
FILES_PER_BATCH = 40
MAX_CHUNKS = 30_000  # per project; past this, files are left out (the answer says how many)
RRF_K = 60
CANDIDATES = 24
TEST_DIRS = ("test/", "tests/", "__tests__/", "spec/")


@dataclass
class SyncState:
    files: int = 0
    pending: int = 0
    embedded_now: int = 0
    skipped_over_limit: int = 0

    def public(self) -> dict[str, Any]:
        return {
            "files": self.files,
            "pending": self.pending,
            "embedded_now": self.embedded_now,
            "complete": self.pending == 0,
            "over_limit": self.skipped_over_limit,
        }


def scope_of(t: Target) -> str:
    """Whose chunks: "" for the project's checkout, the session id for a coding session's worktree."""
    return "" if t.root == "/workspace" else t.root.rstrip("/").rsplit("/", 1)[-1][:64]


COPY_SQL = text(
    """
    INSERT INTO code_chunks (workspace_id, project_id, scope, path, file_sha, start_line, end_line, kind, name,
                             embedding)
    SELECT c.workspace_id, c.project_id, :scope, c.path, c.file_sha, c.start_line, c.end_line, c.kind, c.name,
           c.embedding
    FROM code_chunks c
    JOIN unnest(CAST(:paths AS text[]), CAST(:shas AS text[])) AS m(path, sha)
      ON c.path = m.path AND c.file_sha = m.sha
    WHERE c.project_id = :pid AND c.scope = ''
    RETURNING path
    """
)


def _order(path: str) -> tuple[int, str]:
    """Code first, then tests, then documentation: the most useful parts are searchable soonest."""
    p = path.lower()
    doc = p.endswith((".md", ".markdown"))
    test = any(seg in p for seg in TEST_DIRS) or "/test_" in f"/{p}" or ".test." in p or "_test." in p
    return (2 if doc else 1 if test else 0, path)


async def _manifest(sb: SandboxClient, t: Target, timeout_s: int) -> dict[str, str]:
    files: dict[str, str] = {}
    offset = 0
    while True:
        res = await sb.repoindex(
            t, "files", f"--offset={offset}", f"--limit={FILES_PAGE}", timeout_s=timeout_s
        )
        files.update({p: sha for p, sha in res.get("files") or []})
        offset += FILES_PAGE
        if offset >= int(res.get("total") or 0):
            return files


async def sync(
    sb: SandboxClient, t: Target, user_id: uuid.UUID, *, budget_s: float = 60.0, timeout_s: int = 120
) -> SyncState:
    """Bring the project's chunk vectors up to date, for at most budget_s seconds."""
    started = time.monotonic()
    pid, scope = t.project_id, scope_of(t)
    mine = (CodeChunk.project_id == pid, CodeChunk.scope == scope)
    manifest = await _manifest(sb, t, timeout_s)
    async with db_session(user_id) as s:
        rows = (await s.execute(select(CodeChunk.path, CodeChunk.file_sha).where(*mine).distinct())).all()
        stored_count = await s.scalar(select(func.count()).where(*mine)) or 0
    stored: dict[str, set[str]] = {}
    for path, sha in rows:
        stored.setdefault(path, set()).add(sha)
    stale = [p for p, shas in stored.items() if shas != {manifest.get(p)}]
    if stale:
        async with db_session(user_id) as s:
            for i in range(0, len(stale), 500):
                await s.execute(delete(CodeChunk).where(*mine, CodeChunk.path.in_(stale[i : i + 500])))
            stored_count = await s.scalar(select(func.count()).where(*mine)) or 0
    todo = sorted((p for p, sha in manifest.items() if stored.get(p) != {sha}), key=_order)
    if scope and todo:
        # A session's worktree starts as a copy of the project: files the project has already embedded at the
        # same content are copied over instead of embedded again.
        async with db_session(user_id) as s:
            if await s.scalar(
                text("select pg_try_advisory_xact_lock(hashtextextended(:k, 0))"),
                {"k": f"code-chunks:{pid}:{scope}"},
            ):
                copied = set(
                    (
                        await s.execute(
                            COPY_SQL,
                            {"scope": scope, "pid": pid, "paths": todo, "shas": [manifest[p] for p in todo]},
                        )
                    ).scalars()
                )
                stored_count += len(copied)
                todo = [p for p in todo if p not in copied]
    state = SyncState(files=len(manifest), pending=len(todo))
    for i in range(0, len(todo), FILES_PER_BATCH):
        if time.monotonic() - started > budget_s:
            break
        if stored_count >= MAX_CHUNKS:
            state.skipped_over_limit = len(todo) - i
            break
        batch = todo[i : i + FILES_PER_BATCH]
        res = await sb.repoindex(t, "chunks", *[f"--path={p}" for p in batch], timeout_s=timeout_s)
        records: list[dict[str, Any]] = []
        texts: list[str] = []
        for f in res.get("files") or []:
            if not f.get("chunks"):  # nothing to embed: a marker row so the file is not asked for again
                records.append({"path": f["path"], "file_sha": f["sha"], "start_line": 0, "end_line": 0,
                                "kind": "file", "name": "", "embedding": None})  # fmt: skip
            for c in f.get("chunks") or []:
                records.append({"path": f["path"], "file_sha": f["sha"], "start_line": c["start_line"],
                                "end_line": c["end_line"], "kind": c["kind"][:40], "name": c["name"][:500]})  # fmt: skip
                texts.append(c["text"])
        vectors = await embed(texts) if texts else []
        it = iter(vectors)
        for r in records:
            if "embedding" not in r:
                r["embedding"] = next(it)
        done = [f["path"] for f in res.get("files") or []]
        async with db_session(user_id) as s:
            # Another search of the same project may be embedding the same files: one of them writes.
            got = await s.scalar(
                text("select pg_try_advisory_xact_lock(hashtextextended(:k, 0))"),
                {"k": f"code-chunks:{pid}:{scope}"},
            )
            if not got:
                break
            await s.execute(delete(CodeChunk).where(*mine, CodeChunk.path.in_(done)))
            s.add_all(
                CodeChunk(workspace_id=t.workspace_id, project_id=pid, scope=scope, **r) for r in records
            )
        stored_count += len(records)
        state.embedded_now += len(texts)
        state.pending -= len(batch)
    return state


def _rrf(rankings: list[list[tuple[str, int]]]) -> list[tuple[str, int]]:
    score: dict[tuple[str, int], float] = {}
    for ranking in rankings:
        for rank, key in enumerate(ranking):
            score[key] = score.get(key, 0.0) + 1.0 / (RRF_K + rank + 1)
    return sorted(score, key=lambda k: -score[k])


async def search(
    sb: SandboxClient,
    t: Target,
    user_id: uuid.UUID,
    query: str,
    *,
    limit: int = 10,
    budget_s: float = 45.0,
    timeout_s: int = 120,
) -> dict[str, Any]:
    q = (query or "").strip()
    if not q or len(q) > 1000:
        raise SandboxError("Invalid search.", code="bad_query", status=400)
    limit = max(1, min(limit, 50))
    notes: list[str] = []
    semantic = True
    state = SyncState()
    vector_hits: list[tuple[str, int]] = []
    meta: dict[tuple[str, int], dict[str, Any]] = {}
    try:
        state = await sync(sb, t, user_id, budget_s=budget_s, timeout_s=timeout_s)
        qv = (await embed([q]))[0]
        async with db_session(user_id) as s:
            dist = CodeChunk.embedding.cosine_distance(qv)
            rows = (
                await s.execute(
                    select(
                        CodeChunk.path,
                        CodeChunk.start_line,
                        CodeChunk.end_line,
                        CodeChunk.kind,
                        CodeChunk.name,
                    )
                    .where(
                        CodeChunk.project_id == t.project_id,
                        CodeChunk.scope == scope_of(t),
                        CodeChunk.embedding.is_not(None),
                    )
                    .order_by(dist)
                    .limit(CANDIDATES * 2)
                )
            ).all()
        for path, start, end, kind, name in rows:
            vector_hits.append((path, start))
            meta[(path, start)] = {
                "path": path,
                "start_line": start,
                "end_line": end,
                "kind": kind,
                "name": name,
            }
    except (httpx.HTTPError, OSError) as e:
        log.warning("semantic code search: embedding service unavailable (%s)", e)
        semantic = False
        notes.append("The embedding service is unavailable; results come from the name search only.")
    words_hits: list[tuple[str, int]] = []
    try:
        kw = await ops.index_search(sb, t, q, limit=CANDIDATES, timeout_s=timeout_s)
    except SandboxError as e:
        if e.code != "bad_query":  # no usable words: the semantic ranking alone
            raise
        kw = {"results": []}
    for d in kw.get("results") or []:
        key = (d["path"], d["line"])
        words_hits.append(key)
        meta.setdefault(key, {"path": d["path"], "start_line": d["line"], "end_line": d["end_line"],
                              "kind": d["kind"], "name": d["name"]})  # fmt: skip
    keys = _rrf([vector_hits, words_hits])[:CANDIDATES]
    texts = await _texts(sb, t, keys, meta, timeout_s)
    keys = [k for k in keys if texts.get(k)]
    order = keys
    if semantic and keys:
        try:
            scores = await rerank(q, [texts[k] for k in keys])
            order = [k for _, k in sorted(zip(scores, keys, strict=True), key=lambda x: -x[0])]
            score_of = dict(zip(keys, scores, strict=True))
        except (httpx.HTTPError, OSError) as e:
            log.warning("semantic code search: reranker unavailable (%s)", e)
            notes.append("The reranker is unavailable; results are in fused order.")
            score_of = {}
    else:
        score_of = {}
    results = []
    for k in order[:limit]:
        m = meta[k]
        body = texts[k].split("\n", 1)[1] if "\n" in texts[k] else texts[k]
        snippet = "\n".join(body.split("\n")[:20])
        results.append(
            {**m, "score": round(float(score_of[k]), 4) if k in score_of else None, "snippet": snippet}
        )
    if state.pending:
        notes.append(
            f"{state.pending} of {state.files} files are not embedded yet; search again to continue."
        )
    if state.skipped_over_limit:
        notes.append(
            f"The project has more than {MAX_CHUNKS} chunks; some files are not searchable by meaning."
        )
    return {"query": q, "semantic": semantic, "results": results, "index": state.public(), "notes": notes}


async def _texts(
    sb: SandboxClient,
    t: Target,
    keys: list[tuple[str, int]],
    meta: dict[tuple[str, int], dict[str, Any]],
    timeout_s: int,
) -> dict[tuple[str, int], str]:
    """The current text of each candidate, read from the sandbox (the chunk that starts at, or contains, its line)."""
    paths = sorted({p for p, _ in keys})
    if not paths:
        return {}
    res = await sb.repoindex(t, "chunks", *[f"--path={p}" for p in paths], timeout_s=timeout_s)
    by_path: dict[str, list[dict[str, Any]]] = {
        f["path"]: f.get("chunks") or [] for f in res.get("files") or []
    }
    out: dict[tuple[str, int], str] = {}
    for path, line in keys:
        chunks = by_path.get(path) or []
        exact = [c for c in chunks if c["start_line"] == line]
        inside = [c for c in chunks if c["start_line"] <= line <= c["end_line"]]
        pick = (exact or inside or [None])[0]
        if pick:
            out[(path, line)] = pick["text"]
            meta[(path, line)]["end_line"] = max(meta[(path, line)]["end_line"], pick["end_line"])
    return out
