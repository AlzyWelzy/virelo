# SPDX-License-Identifier: AGPL-3.0-or-later
"""Community Hub administration: import policy, the installation's publisher key, Hub sources (indexes) and
trusted publishers. Superadmin with MFA only; every change is audited. The publisher key's private half is
never returned."""

from __future__ import annotations

import base64
import binascii
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from virelo.api.deps import Principal, client_ip, superadmin
from virelo.config import get_settings
from virelo.db import db_session
from virelo.db.models_hub import HubInstalledPackage, HubPublisher, HubSource
from virelo.hub import index, signing
from virelo.hub.policy import SETTING_KEY as POLICY_KEY
from virelo.hub.policy import HubPolicy, load_policy
from virelo.hub.sources import source_out
from virelo.services.audit import audit
from virelo.services.settings_store import put_setting

router = APIRouter(prefix="/admin/hub", tags=["admin"], dependencies=[Depends(superadmin)])


def publisher_out(r: HubPublisher) -> dict:
    return {
        "fingerprint": r.fingerprint,
        "short_fingerprint": signing.short_fingerprint(r.fingerprint),
        "public_key": r.public_key,
        "name": r.name,
        "trust": r.trust,
        "note": r.note,
        "first_package": r.first_package,
        "first_seen_at": r.first_seen_at.isoformat() if r.first_seen_at else None,
        "updated_at": r.updated_at.isoformat() if r.updated_at else None,
    }


@router.get("")
async def overview(p: Principal = Depends(superadmin)) -> dict:
    async with db_session(p.user.id, is_admin=True) as s:
        policy = await load_policy(s)
        key = await signing.publisher_info(s)
        installed = await s.scalar(select(func.count()).select_from(HubInstalledPackage))
        sources = await s.scalar(select(func.count()).select_from(HubSource))
    return {
        "policy": policy.model_dump(),
        "publisher_key": key,
        "installed_packages": installed,
        "sources": sources,
        "default_index_url": get_settings().hub_default_index_url,
        "max_package_bytes": get_settings().hub_max_package_bytes,
        "refresh_hours": get_settings().hub_refresh_hours,
    }


@router.put("/policy")
async def set_policy(body: HubPolicy, request: Request, p: Principal = Depends(superadmin)) -> dict:
    async with db_session(p.user.id, is_admin=True) as s:
        await put_setting(s, POLICY_KEY, body.model_dump(), None, actor=p.user.id)
        await audit(
            s,
            "hub.policy",
            actor=p.user.id,
            target_type="setting",
            target_id=POLICY_KEY,
            ip=client_ip(request),
            **body.model_dump(),
        )
    return body.model_dump()


class KeyIn(BaseModel):
    action: Literal["create", "rotate", "rename"]
    name: str | None = Field(default=None, min_length=1, max_length=200)


@router.post("/publisher-key")
async def publisher_key(body: KeyIn, request: Request, p: Principal = Depends(superadmin)) -> dict:
    async with db_session(p.user.id, is_admin=True) as s:
        if body.action == "create":
            info = await signing.ensure_publisher_key(s, actor=p.user.id, name=body.name or "")
        elif body.action == "rotate":
            info = await signing.rotate_publisher_key(s, actor=p.user.id, name=body.name)
        else:
            if not body.name:
                raise HTTPException(422, "Give the new publisher name.")
            info = await signing.rename_publisher(s, actor=p.user.id, name=body.name)
            if info is None:
                raise HTTPException(404, "There is no publisher key yet.")
        await audit(
            s,
            f"hub.publisher_key_{body.action}",
            actor=p.user.id,
            target_type="hub_publisher",
            target_id=info["fingerprint"],
            ip=client_ip(request),
            name=info.get("name"),
        )
    return info


# ---------------------------------------------------------------------------- sources


class SourceIn(BaseModel):
    url: str = Field(min_length=1, max_length=2000)
    name: str = Field(default="", max_length=200)
    enabled: bool = True


class SourcePatch(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    enabled: bool | None = None


async def _refresh(ids: list[str]) -> bool:
    from virelo.hub.workflows import start_refresh

    try:
        await start_refresh(ids)
        return True
    except Exception:
        return False


@router.get("/sources")
async def list_sources(p: Principal = Depends(superadmin)) -> list[dict]:
    async with db_session(p.user.id, is_admin=True) as s:
        rows = (await s.scalars(select(HubSource).order_by(HubSource.created_at))).all()
        return [source_out(r, admin=True) for r in rows]


@router.post("/sources", status_code=201)
async def add_source(body: SourceIn, request: Request, p: Principal = Depends(superadmin)) -> dict:
    url = body.url.strip()
    if err := index.check_index_url(url):
        raise HTTPException(422, err)
    async with db_session(p.user.id, is_admin=True) as s:
        src = HubSource(
            url=url, name=body.name.strip(), enabled=body.enabled, status="pending", created_by=p.user.id
        )
        s.add(src)
        try:
            await s.flush()
        except IntegrityError as e:
            raise HTTPException(409, "This index is already a source.") from e
        await audit(
            s,
            "hub.source_add",
            actor=p.user.id,
            target_type="hub_source",
            target_id=src.id,
            ip=client_ip(request),
            url=url,
        )
        await s.refresh(src)
        out = source_out(src, admin=True)
    out["refresh_started"] = await _refresh([out["id"]]) if body.enabled else False
    return out


@router.patch("/sources/{source_id}")
async def update_source(
    source_id: uuid.UUID, body: SourcePatch, request: Request, p: Principal = Depends(superadmin)
) -> dict:
    async with db_session(p.user.id, is_admin=True) as s:
        src = await s.get(HubSource, source_id)
        if src is None:
            raise HTTPException(404, "Source not found")
        if body.name is not None:
            src.name = body.name.strip()
        if body.enabled is not None:
            src.enabled = body.enabled
        await audit(
            s,
            "hub.source_update",
            actor=p.user.id,
            target_type="hub_source",
            target_id=src.id,
            ip=client_ip(request),
            enabled=src.enabled,
        )
        return source_out(src, admin=True)


@router.delete("/sources/{source_id}", status_code=204)
async def delete_source(source_id: uuid.UUID, request: Request, p: Principal = Depends(superadmin)) -> None:
    async with db_session(p.user.id, is_admin=True) as s:
        src = await s.get(HubSource, source_id)
        if src is None:
            raise HTTPException(404, "Source not found")
        await audit(
            s,
            "hub.source_delete",
            actor=p.user.id,
            target_type="hub_source",
            target_id=src.id,
            ip=client_ip(request),
            url=src.url,
        )
        await s.delete(src)


@router.post("/sources/{source_id}/refresh", status_code=202)
async def refresh_source(source_id: uuid.UUID, p: Principal = Depends(superadmin)) -> dict:
    async with db_session(p.user.id, is_admin=True) as s:
        src = await s.get(HubSource, source_id)
        if src is None:
            raise HTTPException(404, "Source not found")
    if not await _refresh([str(source_id)]):
        raise HTTPException(503, "The job system is unavailable right now; try again shortly.")
    return {"started": True}


# ---------------------------------------------------------------------------- publishers


class PublisherIn(BaseModel):
    public_key: str = Field(min_length=40, max_length=100)  # base64 of the raw 32-byte ed25519 key
    name: str = Field(default="", max_length=200)
    trust: Literal["trusted", "blocked"] = "trusted"
    note: str = Field(default="", max_length=500)


class PublisherPatch(BaseModel):
    trust: Literal["trusted", "tofu", "blocked"] | None = None
    name: str | None = Field(default=None, max_length=200)
    note: str | None = Field(default=None, max_length=500)


@router.get("/publishers")
async def list_publishers(p: Principal = Depends(superadmin)) -> list[dict]:
    async with db_session(p.user.id, is_admin=True) as s:
        rows = (await s.scalars(select(HubPublisher).order_by(HubPublisher.first_seen_at))).all()
        return [publisher_out(r) for r in rows]


@router.post("/publishers", status_code=201)
async def add_publisher(body: PublisherIn, request: Request, p: Principal = Depends(superadmin)) -> dict:
    try:
        raw = base64.b64decode(body.public_key.strip(), validate=True)
    except (binascii.Error, ValueError) as e:
        raise HTTPException(422, "The public key must be base64.") from e
    if len(raw) != 32:
        raise HTTPException(422, "An ed25519 public key is 32 bytes.")
    fp = signing.fingerprint(raw)
    async with db_session(p.user.id, is_admin=True) as s:
        row = await s.get(HubPublisher, fp)
        if row is not None and row.trust == "own":
            raise HTTPException(409, "That is this installation's own key.")
        if row is None:
            row = HubPublisher(fingerprint=fp, public_key=base64.b64encode(raw).decode())
            s.add(row)
        row.trust, row.decided_by, row.updated_at = body.trust, p.user.id, func.now()
        row.name = body.name.strip() or row.name or ""
        row.note = body.note.strip()
        await audit(
            s,
            "hub.publisher_trust",
            actor=p.user.id,
            target_type="hub_publisher",
            target_id=fp,
            ip=client_ip(request),
            trust=body.trust,
        )
        await s.flush()
        await s.refresh(row)
        return publisher_out(row)


@router.patch("/publishers/{fingerprint}")
async def update_publisher(
    fingerprint: str, body: PublisherPatch, request: Request, p: Principal = Depends(superadmin)
) -> dict:
    async with db_session(p.user.id, is_admin=True) as s:
        row = await s.get(HubPublisher, fingerprint.lower())
        if row is None:
            raise HTTPException(404, "Publisher not found")
        if row.trust == "own" and body.trust is not None:
            raise HTTPException(409, "Rotate the installation key instead of changing its trust.")
        if body.trust is not None:
            row.trust = body.trust
        if body.name is not None:
            row.name = body.name.strip()
        if body.note is not None:
            row.note = body.note.strip()
        row.decided_by, row.updated_at = p.user.id, func.now()
        await audit(
            s,
            "hub.publisher_trust",
            actor=p.user.id,
            target_type="hub_publisher",
            target_id=row.fingerprint,
            ip=client_ip(request),
            trust=row.trust,
        )
        await s.flush()
        await s.refresh(row)
        return publisher_out(row)


@router.delete("/publishers/{fingerprint}", status_code=204)
async def delete_publisher(fingerprint: str, request: Request, p: Principal = Depends(superadmin)) -> None:
    async with db_session(p.user.id, is_admin=True) as s:
        row = await s.get(HubPublisher, fingerprint.lower())
        if row is None:
            raise HTTPException(404, "Publisher not found")
        if row.trust == "own":
            raise HTTPException(409, "This installation's own key can't be removed.")
        await audit(
            s,
            "hub.publisher_delete",
            actor=p.user.id,
            target_type="hub_publisher",
            target_id=row.fingerprint,
            ip=client_ip(request),
        )
        await s.delete(row)
