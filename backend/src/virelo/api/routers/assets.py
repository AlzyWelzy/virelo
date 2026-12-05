# SPDX-License-Identifier: AGPL-3.0-or-later
"""Assets: upload (direct or chunked/resumable), list, download (with Range), delete.

Every file lives in private object storage and is only reachable through these endpoints, which check
workspace membership (and RLS checks it again in the database).
"""

from __future__ import annotations

import contextlib
import math
import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from virelo.api.deps import Principal, current_principal
from virelo.api.routers.workspaces import WRITERS, my_role
from virelo.api.routers.workspaceui import like_pattern
from virelo.config import get_settings
from virelo.db import db_session
from virelo.db.models import Asset, Upload
from virelo.services import storage
from virelo.services.assets import (
    asset_out,
    create_asset,
    emit_asset_created,
    storage_key,
    storage_used_bytes,
)
from virelo.services.audit import audit
from virelo.services.files import content_disposition, kind_of, safe_name, serve_type, sniff
from virelo.services.quotas import effective_quotas

router = APIRouter(tags=["assets"])
DIRECT_MAX = 64 * 1024**2  # larger files use chunked uploads


async def _check_quota(s, p: Principal, adding: int, *, include_uploads: bool = True) -> None:
    limit_gb = float((await effective_quotas(s, p.user)).get("max_storage_gb", 50))
    used = await storage_used_bytes(s, p.user.id, include_uploads=include_uploads)
    if used + adding > limit_gb * 1024**3:
        raise HTTPException(
            413, f"Storage allowance of {limit_gb:g} GB on this installation would be exceeded."
        )


async def _writable(s, ws_id: uuid.UUID, p: Principal) -> None:
    if await my_role(s, ws_id, p.user.id) not in WRITERS:
        raise HTTPException(403, "Viewers can't add or change files.")


@router.post("/workspaces/{ws_id}/assets", status_code=201)
async def upload_asset(
    ws_id: uuid.UUID,
    file: UploadFile = File(...),
    name: str | None = Form(None),
    p: Principal = Depends(current_principal),
) -> dict:
    data = await file.read(DIRECT_MAX + 1)
    if len(data) > DIRECT_MAX:
        raise HTTPException(413, "File too large for a direct upload; use chunked uploads (/uploads).")
    if not data:
        raise HTTPException(400, "Empty file")
    async with db_session(p.user.id) as s:
        await _writable(s, ws_id, p)
        await _check_quota(s, p, len(data))
        a = await create_asset(
            s,
            workspace_id=ws_id,
            created_by=p.user.id,
            data=data,
            name=name or file.filename or "file",
            source="upload",
        )
        await audit(
            s, "asset.upload", actor=p.user.id, workspace_id=ws_id, target_type="asset", target_id=str(a.id)
        )
        return asset_out(a)


@router.get("/workspaces/{ws_id}/assets")
async def list_assets(
    ws_id: uuid.UUID,
    kind: str | None = None,
    q: str | None = Query(None, max_length=200),
    limit: int = Query(50, ge=1, le=200),
    before: datetime | None = None,
    p: Principal = Depends(current_principal),
) -> list[dict]:
    async with db_session(p.user.id) as s:
        await my_role(s, ws_id, p.user.id)
        stmt = select(Asset).where(Asset.workspace_id == ws_id)
        if kind:
            stmt = stmt.where(Asset.kind == kind)
        if q:
            stmt = stmt.where(Asset.name.ilike(like_pattern(q), escape="\\"))
        if before:
            stmt = stmt.where(Asset.created_at < before)
        rows = (await s.scalars(stmt.order_by(Asset.created_at.desc()).limit(limit))).all()
        return [asset_out(a) for a in rows]


async def _get(s, asset_id: uuid.UUID) -> Asset:
    a = await s.get(Asset, asset_id)
    if not a:  # RLS: other workspaces' assets look exactly like missing ones
        raise HTTPException(404, "Not found")
    return a


@router.get("/assets/{asset_id}")
async def get_asset(asset_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        return asset_out(await _get(s, asset_id))


@router.get("/assets/{asset_id}/content")
async def asset_content(
    asset_id: uuid.UUID, request: Request, download: bool = False, p: Principal = Depends(current_principal)
) -> Response:
    async with db_session(p.user.id) as s:
        a = await _get(s, asset_id)
    headers = {
        "Content-Disposition": content_disposition(a.name, a.mime, download),
        "Accept-Ranges": "bytes",
        "Cache-Control": "private, max-age=3600",
        "Content-Security-Policy": "sandbox; default-src 'none'; img-src 'self'; media-src 'self'",
        "X-Content-Type-Options": "nosniff",
    }
    rng = request.headers.get("range", "")
    status = 200
    byte_range = None
    if rng.startswith("bytes=") and "," not in rng:
        start_s, _, end_s = rng[6:].partition("-")
        try:
            start = int(start_s) if start_s else max(a.size_bytes - int(end_s), 0)
            end = int(end_s) if (end_s and start_s) else a.size_bytes - 1
        except ValueError:
            raise HTTPException(416, "Bad range") from None
        if start >= a.size_bytes or start > end:
            raise HTTPException(416, "Range not satisfiable")
        end = min(end, a.size_bytes - 1)
        byte_range = f"bytes={start}-{end}"
        headers["Content-Range"] = f"bytes {start}-{end}/{a.size_bytes}"
        headers["Content-Length"] = str(end - start + 1)
        status = 206
    else:
        headers["Content-Length"] = str(a.size_bytes)
    return StreamingResponse(
        storage.stream(a.storage_key, byte_range=byte_range),
        status_code=status,
        media_type=serve_type(a.mime),
        headers=headers,
    )


class AssetPatch(BaseModel):
    name: str = Field(min_length=1, max_length=300)


@router.patch("/assets/{asset_id}")
async def rename_asset(
    asset_id: uuid.UUID, body: AssetPatch, p: Principal = Depends(current_principal)
) -> dict:
    async with db_session(p.user.id) as s:
        a = await _get(s, asset_id)
        await _writable(s, a.workspace_id, p)
        a.name = safe_name(body.name)
        return asset_out(a)


async def _forget_font(s, a: Asset) -> None:
    """A deleted font file leaves the brand kits that listed it."""
    from virelo.db.models_creative import BrandKit

    for k in (await s.scalars(select(BrandKit).where(BrandKit.workspace_id == a.workspace_id))).all():
        fonts = [f for f in k.fonts or [] if not (isinstance(f, dict) and f.get("asset_id") == str(a.id))]
        if len(fonts) != len(k.fonts or []):
            k.fonts = fonts


@router.delete("/assets/{asset_id}", status_code=204)
async def delete_asset(asset_id: uuid.UUID, p: Principal = Depends(current_principal)) -> None:
    async with db_session(p.user.id) as s:
        a = await _get(s, asset_id)
        await _writable(s, a.workspace_id, p)
        key = a.storage_key
        if (a.mime or "").startswith("font/"):
            await _forget_font(s, a)
        await s.delete(a)
        await audit(
            s,
            "asset.delete",
            actor=p.user.id,
            workspace_id=a.workspace_id,
            target_type="asset",
            target_id=str(asset_id),
        )
    await storage.delete(key)


# ---------------------------------------------------------------------------- chunked uploads


class UploadIn(BaseModel):
    name: str = Field(min_length=1, max_length=300)
    size_bytes: int = Field(gt=0)
    mime: str = Field(default="application/octet-stream", max_length=120)


def upload_out(u: Upload) -> dict:
    part = get_settings().upload_part_bytes
    return {
        "id": str(u.id),
        "name": u.name,
        "size_bytes": u.size_bytes,
        "part_size": part,
        "part_count": max(1, math.ceil(u.size_bytes / part)),
        "parts_received": sorted(int(n) for n in u.parts),
    }


@router.post("/workspaces/{ws_id}/uploads", status_code=201)
async def start_upload(ws_id: uuid.UUID, body: UploadIn, p: Principal = Depends(current_principal)) -> dict:
    st = get_settings()
    if body.size_bytes > st.max_upload_bytes:
        raise HTTPException(
            413, f"Files are limited to {st.max_upload_bytes // 1024**3} GB on this installation."
        )
    async with db_session(p.user.id) as s:
        await _writable(s, ws_id, p)
        await _check_quota(s, p, body.size_bytes)
        uid = uuid.uuid4()
        key = storage_key(ws_id, uid, body.name)
        upload_id = await storage.multipart_start(key, "application/octet-stream")
        u = Upload(
            id=uid,
            workspace_id=ws_id,
            created_by=p.user.id,
            name=safe_name(body.name),
            mime=body.mime,
            size_bytes=body.size_bytes,
            storage_key=key,
            s3_upload_id=upload_id,
            parts={},
        )
        s.add(u)
        try:
            await s.flush()
        except Exception:
            # Not recorded (the workspace or account was deleted at this moment): release the stored upload.
            with contextlib.suppress(Exception):
                await storage.multipart_abort(key, upload_id)
            raise
        return upload_out(u)


async def _get_upload(s, upload_id: uuid.UUID, p: Principal) -> Upload:
    u = await s.get(Upload, upload_id, with_for_update=True)
    if not u or u.created_by != p.user.id:
        raise HTTPException(404, "Upload not found")
    return u


@router.get("/uploads/{upload_id}")
async def upload_status(upload_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        return upload_out(await _get_upload(s, upload_id, p))


@router.put("/uploads/{upload_id}/parts/{part}")
async def upload_part(
    upload_id: uuid.UUID, part: int, request: Request, p: Principal = Depends(current_principal)
) -> dict:
    size = get_settings().upload_part_bytes
    async with db_session(p.user.id) as s:
        u = await _get_upload(s, upload_id, p)
        count = max(1, math.ceil(u.size_bytes / size))
        if not 1 <= part <= count:
            raise HTTPException(400, f"Part must be between 1 and {count}")
        expected = size if part < count else u.size_bytes - size * (count - 1)
        key, s3id = u.storage_key, u.s3_upload_id
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > expected:
            raise HTTPException(413, "Part larger than expected")
    if len(body) != expected:
        raise HTTPException(400, f"Part {part} must be exactly {expected} bytes (got {len(body)})")
    try:
        etag = await storage.multipart_put(key, s3id, part, bytes(body))
    except storage.IntegrityError as e:
        raise HTTPException(502, f"Part {part} was damaged on its way to storage; send it again.") from e
    except storage.ClientError as e:
        if e.response.get("Error", {}).get("Code") == "NoSuchUpload":  # cleaned up as abandoned meanwhile
            raise HTTPException(404, "Upload not found") from e
        raise
    async with db_session(p.user.id) as s:
        u = await _get_upload(s, upload_id, p)
        u.parts = {**u.parts, str(part): etag}
        return upload_out(u)


@router.post("/uploads/{upload_id}/complete", status_code=201)
async def complete_upload(upload_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    size = get_settings().upload_part_bytes
    async with db_session(p.user.id) as s:
        u = await _get_upload(s, upload_id, p)
        count = max(1, math.ceil(u.size_bytes / size))
        missing = [n for n in range(1, count + 1) if str(n) not in u.parts]
        if missing:
            raise HTTPException(409, {"code": "parts_missing", "missing": missing[:50]})
        # Again at the end: files added since this upload started (or an upload older than its reservation).
        await _check_quota(s, p, u.size_bytes, include_uploads=False)
        await storage.multipart_complete(
            u.storage_key, u.s3_upload_id, {int(k): v for k, v in u.parts.items()}
        )
        # Each part's checksum was verified as it arrived (storage.multipart_put) and storage checked the
        # part list; the size is checked here. The SHA-256 of the whole file is computed in the background
        # (collab AssetDigest workflow): reading a multi-gigabyte file again would hold this request for minutes.
        n = await storage.object_size(u.storage_key)
        if n != u.size_bytes:
            # The multipart upload is closed now: remove the object and the upload (committed), then report.
            await storage.delete(u.storage_key)
            await s.delete(u)
            out = None
        else:
            out = await _store_completed(s, u, p, n)
    if out is None:
        raise HTTPException(409, "The stored file does not have the announced size; upload it again.")
    from virelo.collab.activities import start_asset_digest

    await start_asset_digest(uuid.UUID(out["id"]))  # never raises; nightly maintenance catches up on misses
    return out


async def _store_completed(s, u: Upload, p: Principal, n: int) -> dict:
    """The asset row for a completed chunked upload (its SHA-256 is filled in later, in the background)."""
    head = await storage.get_bytes(u.storage_key, max_bytes=8192)
    mime = sniff(head, u.name)
    a = Asset(
        id=u.id,
        workspace_id=u.workspace_id,
        created_by=p.user.id,
        kind=kind_of(mime),
        name=u.name,
        mime=mime,
        size_bytes=n,
        sha256="",
        storage_key=u.storage_key,
        source="upload",
        provenance={},
        meta={},
    )
    s.add(a)
    await s.delete(u)
    await s.flush()
    emit_asset_created(s, a)
    await audit(
        s,
        "asset.upload",
        actor=p.user.id,
        workspace_id=a.workspace_id,
        target_type="asset",
        target_id=str(a.id),
    )
    return asset_out(a)


@router.delete("/uploads/{upload_id}", status_code=204)
async def abort_upload(upload_id: uuid.UUID, p: Principal = Depends(current_principal)) -> None:
    async with db_session(p.user.id) as s:
        u = await _get_upload(s, upload_id, p)
        key, s3id = u.storage_key, u.s3_upload_id
        await s.delete(u)
    await storage.multipart_abort(key, s3id)
