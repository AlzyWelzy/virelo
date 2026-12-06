# SPDX-License-Identifier: AGPL-3.0-or-later
"""Semantic code search: ranking fusion, reranking and the fallbacks, with the sandbox, database and model
services faked. The real thing runs in tests/e2e/test_code_index.py."""

from __future__ import annotations

import uuid

import httpx

from virelo.services import code_search as cs
from virelo.services.sandbox import Target

T = Target(uuid.uuid4(), uuid.uuid4())
UID = uuid.uuid4()


class FakeSandbox:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    async def repoindex(self, t, *args, timeout_s=120):
        self.calls.append(args)
        if args[0] == "search":
            return {
                "results": [{"path": "b.py", "line": 1, "end_line": 3, "kind": "function", "name": "words"}]
            }
        if args[0] == "chunks":
            paths = [a.split("=", 1)[1] for a in args[1:]]
            return {"files": [{"path": p, "sha": "s", "chunks": [
                {"path": p, "start_line": 1, "end_line": 3, "kind": "function", "name": p[0],
                 "text": f"{p}: function\ndef body_of_{p[0]}():\n    pass", "hash": "h"}]} for p in paths]}  # fmt: skip
        raise AssertionError(args)


def test_rrf_and_order():
    fused = cs._rrf([[("a", 1), ("b", 1)], [("b", 1), ("c", 1)]])
    assert fused[0] == ("b", 1) and set(fused) == {("a", 1), ("b", 1), ("c", 1)}
    paths = ["docs/x.md", "tests/test_a.py", "src/a.py", "src/a.test.ts"]
    assert sorted(paths, key=cs._order) == ["src/a.py", "src/a.test.ts", "tests/test_a.py", "docs/x.md"]


async def test_without_embedding_service_the_name_search_answers(monkeypatch):
    async def no_sync(*a, **k):
        raise httpx.ConnectError("embedding service down")

    monkeypatch.setattr(cs, "sync", no_sync)
    sb = FakeSandbox()
    res = await cs.search(sb, T, UID, "words please")
    assert not res["semantic"] and res["results"][0]["name"] == "words"
    assert res["results"][0]["score"] is None and "unavailable" in res["notes"][0]
    assert res["results"][0]["snippet"] == "def body_of_b():\n    pass"


async def test_vectors_and_names_are_fused_then_reranked(monkeypatch):
    async def fake_sync(*a, **k):
        return cs.SyncState(files=2, pending=1)

    async def fake_embed(texts):
        return [[0.0] * 1024 for _ in texts]

    async def fake_rerank(query, texts):
        return [0.9 if "body_of_a" in t else 0.1 for t in texts]

    class Rows:
        def all(self):
            return [("a.py", 1, 3, "function", "vec")]

    class Session:
        async def execute(self, *_):
            return Rows()

    class Ctx:
        async def __aenter__(self):
            return Session()

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(cs, "sync", fake_sync)
    monkeypatch.setattr(cs, "embed", fake_embed)
    monkeypatch.setattr(cs, "rerank", fake_rerank)
    monkeypatch.setattr(cs, "db_session", lambda uid: Ctx())
    res = await cs.search(FakeSandbox(), T, UID, "find it", limit=5)
    assert res["semantic"]
    assert [(r["path"], r["score"]) for r in res["results"]] == [("a.py", 0.9), ("b.py", 0.1)]
    assert "1 of 2 files are not embedded yet" in res["notes"][0]
