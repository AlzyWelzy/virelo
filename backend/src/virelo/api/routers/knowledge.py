# SPDX-License-Identifier: AGPL-3.0-or-later
"""Knowledge base: collections of documents (uploaded assets or web pages), indexed for hybrid search."""

from __future__ import annotations

import time
import uuid

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from virelo.api.deps import Principal, current_principal
from virelo.api.routers.workspaces import WRITERS, my_role
from virelo.db import db_session
from virelo.db.models import Asset, Job, KnowledgeChunk, KnowledgeCollection, KnowledgeDocument
from virelo.jobs.service import ACTIVE, create_job
from virelo.knowledge.search import search

router = APIRouter(tags=["knowledge"])


class CollectionIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=4000)


class CollectionPatch(BaseModel):
    # Omitted fields keep their value (a rename used to erase the description).
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=4000)


class DocumentIn(BaseModel):
    asset_id: uuid.UUID | None = None
    url: str | None = Field(default=None, max_length=2000)
    title: str | None = Field(default=None, max_length=300)


class SearchIn(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    collection_ids: list[uuid.UUID] | None = None
    k: int = Field(default=8, ge=1, le=50)
    rerank: bool = True


def col_out(c: KnowledgeCollection, docs: int | None = None) -> dict:
    return {
        "id": str(c.id),
        "workspace_id": str(c.workspace_id),
        "name": c.name,
        "description": c.description,
        "documents": docs,
        "created_at": c.created_at.isoformat() if c.created_at else None,
    }


def doc_out(d: KnowledgeDocument) -> dict:
    return {
        "id": str(d.id),
        "collection_id": str(d.collection_id),
        "asset_id": str(d.asset_id) if d.asset_id else None,
        "title": d.title,
        "source_url": d.source_url,
        "status": d.status,
        "error": d.error,
        "chunk_count": d.chunk_count,
        "version": d.version,
        "meta": d.meta,
        "created_at": d.created_at.isoformat() if d.created_at else None,
    }


async def _writer(s, ws_id: uuid.UUID, p: Principal) -> None:
    if await my_role(s, ws_id, p.user.id) not in WRITERS:
        raise HTTPException(403, "Viewers can't change the knowledge base.")


async def _collection(s, col_id: uuid.UUID) -> KnowledgeCollection:
    c = await s.get(KnowledgeCollection, col_id)
    if not c:
        raise HTTPException(404, "Not found")
    return c


@router.get("/workspaces/{ws_id}/knowledge")
async def list_collections(ws_id: uuid.UUID, p: Principal = Depends(current_principal)) -> list[dict]:
    async with db_session(p.user.id) as s:
        await my_role(s, ws_id, p.user.id)
        counts = dict(
            (
                await s.execute(
                    select(KnowledgeDocument.collection_id, func.count())
                    .where(KnowledgeDocument.workspace_id == ws_id)
                    .group_by(KnowledgeDocument.collection_id)
                )
            ).all()
        )
        cols = (
            await s.scalars(
                select(KnowledgeCollection)
                .where(KnowledgeCollection.workspace_id == ws_id)
                .order_by(KnowledgeCollection.created_at)
            )
        ).all()
        return [col_out(c, counts.get(c.id, 0)) for c in cols]


@router.post("/workspaces/{ws_id}/knowledge", status_code=201)
async def create_collection(
    ws_id: uuid.UUID, body: CollectionIn, p: Principal = Depends(current_principal)
) -> dict:
    async with db_session(p.user.id) as s:
        await _writer(s, ws_id, p)
        c = KnowledgeCollection(
            workspace_id=ws_id, name=body.name, description=body.description, created_by=p.user.id
        )
        s.add(c)
        await s.flush()
        await s.refresh(c)
        return col_out(c, 0)


@router.patch("/knowledge/{col_id}")
async def update_collection(
    col_id: uuid.UUID, body: CollectionPatch, p: Principal = Depends(current_principal)
) -> dict:
    async with db_session(p.user.id) as s:
        c = await _collection(s, col_id)
        await _writer(s, c.workspace_id, p)
        if body.name is not None:
            c.name = body.name
        if body.description is not None:
            c.description = body.description
        return col_out(c)


@router.delete("/knowledge/{col_id}", status_code=204)
async def delete_collection(col_id: uuid.UUID, p: Principal = Depends(current_principal)) -> None:
    async with db_session(p.user.id) as s:
        c = await _collection(s, col_id)
        await _writer(s, c.workspace_id, p)
        await s.delete(c)


@router.get("/knowledge/{col_id}/documents")
async def list_documents(col_id: uuid.UUID, p: Principal = Depends(current_principal)) -> list[dict]:
    async with db_session(p.user.id) as s:
        await _collection(s, col_id)
        docs = (
            await s.scalars(
                select(KnowledgeDocument)
                .where(KnowledgeDocument.collection_id == col_id)
                .order_by(KnowledgeDocument.created_at.desc())
            )
        ).all()
        return [doc_out(d) for d in docs]


@router.post("/knowledge/{col_id}/documents", status_code=201)
async def add_document(
    col_id: uuid.UUID, body: DocumentIn, p: Principal = Depends(current_principal)
) -> dict:
    if bool(body.asset_id) == bool(body.url):
        raise HTTPException(422, "Give exactly one of asset_id or url.")
    if body.url:
        try:
            u = httpx.URL(body.url)
        except (httpx.InvalidURL, ValueError) as e:
            raise HTTPException(422, f"That URL is not valid: {e}") from e
        if u.scheme not in ("http", "https") or not u.host:
            raise HTTPException(422, "Only http(s) URLs can be indexed.")
    async with db_session(p.user.id) as s:
        c = await _collection(s, col_id)
        await _writer(s, c.workspace_id, p)
        title = body.title
        if body.asset_id:
            a = await s.get(Asset, body.asset_id)
            if not a or a.workspace_id != c.workspace_id:
                raise HTTPException(404, "Asset not found in this workspace.")
            title = title or a.name
        d = KnowledgeDocument(
            workspace_id=c.workspace_id,
            collection_id=c.id,
            asset_id=body.asset_id,
            source_url=body.url or "",
            title=(title or body.url or "Untitled")[:300],
            status="pending",
            created_by=p.user.id,
        )
        s.add(d)
        await s.flush()
        await s.refresh(d)
        ws_id, doc_id = c.workspace_id, d.id
    job = await _start_ingest(p, ws_id, doc_id)
    async with db_session(p.user.id) as s:
        d = await _document(s, doc_id)  # 404 if it was deleted meanwhile
        d.meta = {**d.meta, "job_id": str(job.id)}
        return {**doc_out(d), "job_id": str(job.id)}


async def _start_ingest(p: Principal, ws_id: uuid.UUID, doc_id: uuid.UUID):
    """Queue indexing. If it cannot start (an allowance used up, the job system down) the document is marked
    failed with the reason, instead of staying "pending" for ever."""
    try:
        return await create_job(p.user, ws_id, "knowledge.ingest", {"document_id": str(doc_id)})
    except Exception as e:
        reason = e.detail if isinstance(e, HTTPException) and isinstance(e.detail, str) else "try again later"
        async with db_session(p.user.id) as s:
            d = await s.get(KnowledgeDocument, doc_id)
            if d is not None and d.status == "pending":
                d.status, d.error = "failed", f"Indexing could not start: {reason}"[:2000]
        raise


async def _document(s, doc_id: uuid.UUID) -> KnowledgeDocument:
    d = await s.get(KnowledgeDocument, doc_id)
    if not d:
        raise HTTPException(404, "Not found")
    return d


@router.get("/knowledge/documents/{doc_id}")
async def get_document(doc_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        return doc_out(await _document(s, doc_id))


@router.get("/knowledge/documents/{doc_id}/chunks")
async def document_chunks(
    doc_id: uuid.UUID,
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    p: Principal = Depends(current_principal),
) -> list[dict]:
    async with db_session(p.user.id) as s:
        await _document(s, doc_id)
        rows = (
            await s.execute(
                select(KnowledgeChunk.id, KnowledgeChunk.seq, KnowledgeChunk.text, KnowledgeChunk.meta)
                .where(KnowledgeChunk.document_id == doc_id)
                .order_by(KnowledgeChunk.seq)
                .offset(offset)
                .limit(limit)
            )
        ).all()
        return [{"id": r[0], "seq": r[1], "text": r[2], "meta": r[3]} for r in rows]


@router.post("/knowledge/documents/{doc_id}/reindex")
async def reindex(doc_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        d = await _document(s, doc_id)
        await _writer(s, d.workspace_id, p)
        # Locked, and marked as starting before the job exists, so two requests at once cannot both start one.
        await s.refresh(d, with_for_update=True)
        meta = dict(d.meta or {})
        if d.status in ("pending", "processing"):
            if float(meta.get("ingest_starting_at") or 0) > time.time() - 60:
                raise HTTPException(409, "This document is already being indexed.")
            jid = meta.get("job_id")
            job = await s.get(Job, uuid.UUID(jid)) if jid else None
            if job is not None and job.status in ACTIVE:
                raise HTTPException(409, "This document is already being indexed.")
        d.status, d.error, d.version = "pending", "", d.version + 1
        d.meta = {**meta, "ingest_starting_at": time.time()}
        ws_id = d.workspace_id
    job = await _start_ingest(p, ws_id, doc_id)
    async with db_session(p.user.id) as s:
        d = await s.get(KnowledgeDocument, doc_id)
        if d:
            d.meta = {**{k: v for k, v in d.meta.items() if k != "ingest_starting_at"}, "job_id": str(job.id)}
    return {"ok": True, "job_id": str(job.id)}


@router.delete("/knowledge/documents/{doc_id}", status_code=204)
async def delete_document(doc_id: uuid.UUID, p: Principal = Depends(current_principal)) -> None:
    async with db_session(p.user.id) as s:
        d = await _document(s, doc_id)
        await _writer(s, d.workspace_id, p)
        await s.delete(d)


@router.post("/workspaces/{ws_id}/knowledge/search")
async def search_endpoint(
    ws_id: uuid.UUID, body: SearchIn, p: Principal = Depends(current_principal)
) -> dict:
    async with db_session(p.user.id) as s:
        await my_role(s, ws_id, p.user.id)
        try:
            hits = await search(
                s, ws_id, body.query, collection_ids=body.collection_ids, k=body.k, use_rerank=body.rerank
            )
        except httpx.HTTPError as e:
            raise HTTPException(503, "The embedding service is unavailable right now.") from e
    return {
        "query": body.query,
        "results": [
            {
                "chunk_id": h.chunk_id,
                "document_id": h.document_id,
                "document_title": h.document_title,
                "collection_id": h.collection_id,
                "text": h.text,
                "meta": h.meta,
                "score": h.score,
                "source_url": h.source_url,
                "citation": h.citation(),
            }
            for h in hits
        ],
    }
