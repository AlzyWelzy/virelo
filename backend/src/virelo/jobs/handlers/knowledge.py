# SPDX-License-Identifier: AGPL-3.0-or-later
"""knowledge.ingest: parse a document (uploaded asset or URL), chunk, embed and index it."""

from __future__ import annotations

import asyncio
import uuid

import httpx
from pydantic import BaseModel
from sqlalchemy import delete, insert

from virelo.agents.tools import _public_transport, _resolve_public
from virelo.db import db_session
from virelo.db.models import Asset, KnowledgeChunk, KnowledgeDocument
from virelo.jobs.base import JobContext, JobFailed, job_kind, owned_by_ending_job
from virelo.knowledge.embed import embed
from virelo.knowledge.parse import UnsupportedDocument, chunk, parse
from virelo.services import storage
from virelo.services.assets import record_usage
from virelo.services.events import emit_on_commit
from virelo.services.files import sniff

MAX_DOC_BYTES = 200 * 1024**2
MAX_URL_BYTES = 20 * 1024**2


class IngestIn(BaseModel):
    document_id: uuid.UUID


async def _fetch(url: str) -> tuple[bytes, str, str]:
    await _resolve_public(httpx.URL(url).host)
    async with (
        httpx.AsyncClient(
            timeout=30,
            follow_redirects=True,
            max_redirects=5,
            trust_env=False,
            transport=_public_transport(),
            headers={"User-Agent": "VireloBot/0.1 (+self-hosted AI assistant)"},
        ) as c,
        c.stream("GET", url) as r,
    ):
        r.raise_for_status()
        body = bytearray()
        async for b in r.aiter_bytes():
            body += b
            if len(body) > MAX_URL_BYTES:
                raise JobFailed("The page is larger than 20 MB.")
        return bytes(body), r.headers.get("content-type", "").split(";")[0].strip(), str(r.url)


def _doc_event(doc: KnowledgeDocument) -> dict:
    return {
        "document_id": str(doc.id),
        "collection_id": str(doc.collection_id),
        "asset_id": str(doc.asset_id) if doc.asset_id else None,
        "title": doc.title,
        "source_url": doc.source_url,
        "status": doc.status,
        "chunk_count": doc.chunk_count,
        "version": doc.version,
        "error": doc.error,
    }


async def _on_unsuccessful(inp: IngestIn, status: str, error: str) -> None:
    async with db_session(is_admin=True) as s:
        doc = await s.get(KnowledgeDocument, inp.document_id)
        if doc and doc.status in ("pending", "processing") and owned_by_ending_job(doc.workspace_id):
            doc.status = "failed"
            doc.error = "Cancelled." if status == "cancelled" else (error or "Indexing failed.")[:2000]
            emit_on_commit(s, doc.workspace_id, "knowledge.document.failed", _doc_event(doc))


@job_kind(
    "knowledge.ingest",
    queue="cpu-default",
    input_model=IngestIn,
    timeout_s=3600,
    about="Index a document into a knowledge collection",
    quota="documents_per_day",
    on_unsuccessful=_on_unsuccessful,
    # Started by adding or reindexing a document (POST /knowledge/{id}/documents, /documents/{id}/reindex),
    # which check the document's workspace and that it is not already being indexed.
    direct=False,
)
async def ingest(ctx: JobContext, inp: IngestIn) -> dict:
    async with db_session(is_admin=True) as s:
        doc = await s.get(KnowledgeDocument, inp.document_id)
        if doc is None or doc.workspace_id != ctx.workspace_id:  # admin session: check the workspace here
            raise JobFailed("Document no longer exists.")
        doc.status = "processing"
        asset = await s.get(Asset, doc.asset_id) if doc.asset_id else None
        source_url, title = doc.source_url, doc.title
        if asset is not None and asset.size_bytes > MAX_DOC_BYTES:
            msg = f"Files larger than {MAX_DOC_BYTES // 1024**2} MB cannot be indexed."
            doc.status, doc.error = "failed", msg
            raise JobFailed(msg)
        key = asset.storage_key if asset else None
        mime, name = (asset.mime, asset.name) if asset else ("", title)
    await ctx.progress(0.05, "reading")
    try:
        if key:
            data = await storage.get_bytes(key, max_bytes=MAX_DOC_BYTES)
        elif source_url:
            try:
                data, ctype, final = await _fetch(source_url)
            except (httpx.HTTPError, ValueError, OSError) as e:  # 404, private address, unknown host, ...
                raise JobFailed(f"Could not fetch the page: {_fetch_error(e)}") from e
            mime = (
                ctype
                if ctype.startswith(("text/", "application/pdf", "application/json"))
                else sniff(data[:8192], final)
            )
            if ctype == "text/html" or mime == "text/html":
                mime = "text/html"
        else:
            raise JobFailed("Nothing to index.")
        sections = await asyncio.to_thread(parse, data, mime, name)
    except UnsupportedDocument as e:
        await _fail(inp.document_id, str(e))
        raise JobFailed(str(e)) from e
    except JobFailed as e:
        await _fail(inp.document_id, str(e))
        raise
    chunks = chunk(sections)
    if not chunks:
        await _fail(inp.document_id, "No text found.")
        raise JobFailed("No text found in the document.")
    await ctx.progress(0.15, f"{len(chunks)} chunks")
    vectors: list[list[float]] = []
    step = 64
    for i in range(0, len(chunks), step):
        vectors += await embed([c.text for c in chunks[i : i + step]])
        await ctx.progress(0.15 + 0.75 * min(1.0, (i + step) / len(chunks)), "embedding")
    async with db_session(is_admin=True) as s:
        # Locked: a document (or its file) deleted while this job was embedding must not get chunks back.
        doc = await s.get(KnowledgeDocument, inp.document_id, with_for_update=True)
        if doc is None:
            raise JobFailed("Document was deleted while indexing.")
        await s.execute(delete(KnowledgeChunk).where(KnowledgeChunk.document_id == doc.id))
        await s.execute(
            insert(KnowledgeChunk),
            [
                {
                    "workspace_id": doc.workspace_id,
                    "collection_id": doc.collection_id,
                    "document_id": doc.id,
                    "seq": i,
                    "text": c.text,
                    "meta": c.meta,
                    "embedding": v,
                }
                for i, (c, v) in enumerate(zip(chunks, vectors, strict=True))
            ],
        )
        doc.status, doc.error, doc.chunk_count = "ready", "", len(chunks)
        doc.meta = {**doc.meta, "chars": sum(len(c.text) for c in chunks), "mime": mime}
        emit_on_commit(s, doc.workspace_id, "knowledge.document.ready", _doc_event(doc))
        await record_usage(
            s,
            workspace_id=doc.workspace_id,
            user_id=ctx.user_id,
            kind="embedding_chars",
            quantity=sum(len(c.text) for c in chunks),
            unit="chars",
            model="bge-m3",
            job_id=ctx.job_id,
        )
    return {"document_id": str(inp.document_id), "chunks": len(chunks)}


def _fetch_error(e: Exception) -> str:
    if isinstance(e, httpx.HTTPStatusError):
        return f"the server answered HTTP {e.response.status_code}."
    if isinstance(e, ValueError):
        return str(e)[:300]
    return f"{type(e).__name__}."


async def _fail(doc_id: uuid.UUID, msg: str) -> None:
    async with db_session(is_admin=True) as s:
        doc = await s.get(KnowledgeDocument, doc_id)
        if doc:
            was = doc.status
            doc.status, doc.error = "failed", msg[:2000]
            if was != "failed":
                emit_on_commit(s, doc.workspace_id, "knowledge.document.failed", _doc_event(doc))
