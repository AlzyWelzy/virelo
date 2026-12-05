# SPDX-License-Identifier: AGPL-3.0-or-later
"""Community Hub, workspace side: installed packages, browsing Hub indexes, export, import (preview, decisions,
apply) and the workspace's Studio templates and prompt libraries.

Every query runs with the caller's row-level security; resources of workspaces the caller is not a member of are
reported as 404. Viewers can browse and read but not export, import or change anything.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select

from virelo.api.deps import Principal, client_ip, current_principal, rate_limit
from virelo.api.routers.workspaces import WRITERS, my_role
from virelo.config import get_settings
from virelo.db import db_session
from virelo.db.models import Asset, Job, KnowledgeCollection
from virelo.db.models_agents import Agent
from virelo.db.models_automation import Automation
from virelo.db.models_creative import BrandKit, VideoTemplate
from virelo.db.models_hub import HubImport, HubInstalledPackage, HubLibraryItem, HubPublisher, HubSource
from virelo.hub import content, index
from virelo.hub import manifest as M
from virelo.hub.archive import PackageError, read_package
from virelo.hub.policy import get_policy
from virelo.hub.sources import source_out
from virelo.jobs.handlers.hub import import_key, limits
from virelo.jobs.service import create_job, job_out
from virelo.services import storage
from virelo.services.audit import audit

router = APIRouter(tags=["hub"])


def _iso(d) -> str | None:
    return d.isoformat() if d else None


async def _writer(s, ws_id: uuid.UUID, p: Principal, what: str = "export or import packages") -> None:
    if await my_role(s, ws_id, p.user.id) not in WRITERS:
        raise HTTPException(403, f"Viewers can't {what}.")


def installed_out(
    r: HubInstalledPackage, update: dict | None = None, trust: str | None = None
) -> dict[str, Any]:
    return {
        "id": str(r.id),
        "workspace_id": str(r.workspace_id),
        "name": r.name,
        "version": r.version,
        "licence": r.licence,
        "author": r.author,
        "description": r.description,
        "kinds": r.kinds,
        "sha256": r.sha256,
        "signer_fingerprint": r.signer_fingerprint,
        "signer_name": r.signer_name,
        "signer_trust": trust,
        "signature_status": r.signature_status,
        "source_id": str(r.source_id) if r.source_id else None,
        "items": r.items,
        "installed_at": _iso(r.installed_at),
        "updated_at": _iso(r.updated_at),
        "update": update,
    }


def import_out(r: HubImport, job: Job | None = None) -> dict[str, Any]:
    return {
        "id": str(r.id),
        "workspace_id": str(r.workspace_id),
        "status": r.status,
        "origin": r.origin,
        "source_id": str(r.source_id) if r.source_id else None,
        "source_url": r.source_url,
        "filename": r.filename,
        "package_name": r.package_name,
        "package_version": r.package_version,
        "sha256": r.sha256,
        "size_bytes": r.size_bytes,
        "analysis": r.analysis,
        "decisions": r.decisions,
        "result": r.result,
        "error": r.error,
        "job_id": str(r.job_id) if r.job_id else None,
        "job": job_out(job) if job else None,
        "created_at": _iso(r.created_at),
        "applied_at": _iso(r.applied_at),
    }


def library_out(li: HubLibraryItem) -> dict[str, Any]:
    return {
        "id": str(li.id),
        "workspace_id": str(li.workspace_id),
        "kind": li.kind,
        "slug": li.slug,
        "name": li.name,
        "description": li.description,
        "data": li.data,
        "package_name": li.package_name,
        "created_at": _iso(li.created_at),
        "updated_at": _iso(li.updated_at),
    }


async def _enabled_sources(s) -> list[HubSource]:
    return list(
        (
            await s.scalars(
                select(HubSource).where(HubSource.enabled.is_(True)).order_by(HubSource.created_at)
            )
        ).all()
    )


def _latest_by_name(sources: list[HubSource]) -> dict[str, dict[str, Any]]:
    """Newest listed version of each package across all enabled sources."""
    best: dict[str, dict[str, Any]] = {}
    for src in sources:
        for p in src.packages or []:
            name, latest = p.get("name"), p.get("latest")
            if not name or not latest:
                continue
            cur = best.get(name)
            try:
                newer = cur is None or M.compare_versions(latest, cur["version"]) > 0
            except ValueError:
                continue
            if newer:
                best[name] = {"version": latest, "source_id": str(src.id), "source_name": src.name or src.url}
    return best


# ---------------------------------------------------------------------------- installed packages


@router.get("/workspaces/{ws_id}/hub/installed")
async def list_installed(ws_id: uuid.UUID, p: Principal = Depends(current_principal)) -> list[dict]:
    async with db_session(p.user.id) as s:
        await my_role(s, ws_id, p.user.id)
        rows = (
            await s.scalars(
                select(HubInstalledPackage)
                .where(HubInstalledPackage.workspace_id == ws_id)
                .order_by(HubInstalledPackage.name)
            )
        ).all()
        latest = _latest_by_name(await _enabled_sources(s))
        fps = {r.signer_fingerprint for r in rows if r.signer_fingerprint}
        trust = (
            dict(
                (
                    await s.execute(
                        select(HubPublisher.fingerprint, HubPublisher.trust).where(
                            HubPublisher.fingerprint.in_(fps)
                        )
                    )
                ).all()
            )
            if fps
            else {}
        )
    out = []
    for r in rows:
        upd = latest.get(r.name)
        try:
            has_update = upd is not None and M.compare_versions(upd["version"], r.version) > 0
        except ValueError:
            has_update = False
        out.append(installed_out(r, upd if has_update else None, trust.get(r.signer_fingerprint)))
    return out


@router.delete("/hub/installed/{installed_id}", status_code=200)
async def uninstall(
    installed_id: uuid.UUID,
    request: Request,
    remove_items: bool = False,
    p: Principal = Depends(current_principal),
) -> dict:
    """Forget an installed package. With remove_items, also delete what it created (not what it replaced)."""
    removed, kept = [], []
    async with db_session(p.user.id) as s:
        r = await s.get(HubInstalledPackage, installed_id)
        if r is None:
            raise HTTPException(404, "Package not found")
        await _writer(s, r.workspace_id, p, "remove packages")
        if remove_items:
            models = {
                "agent": Agent,
                "automation": Automation,
                "video_template": VideoTemplate,
                "brand_kit": BrandKit,
                "studio_template": HubLibraryItem,
                "prompt_library": HubLibraryItem,
                "knowledge": KnowledgeCollection,
            }
            for it in r.items or []:
                model = models.get(it.get("kind"))
                tid = content._uuid(it.get("target_id"))
                if model is None or tid is None or it.get("action") not in ("create", "rename"):
                    kept.append(it.get("name"))
                    continue
                row = await s.get(model, tid)
                if row is None or row.workspace_id != r.workspace_id:
                    continue
                if model is Agent:
                    from virelo.db.models_agents import Department

                    if await s.scalar(select(Department.id).where(Department.lead_agent_id == tid).limit(1)):
                        kept.append(it.get("name"))
                        continue
                await s.delete(row)
                removed.append(it.get("name"))
        await audit(
            s,
            "hub.uninstall",
            actor=p.user.id,
            target_type="hub_package",
            target_id=r.id,
            workspace_id=r.workspace_id,
            ip=client_ip(request),
            package=r.name,
            version=r.version,
            removed=removed,
        )
        await s.delete(r)
    return {"removed": removed, "kept": kept}


# ---------------------------------------------------------------------------- browsing indexes


@router.get("/hub/sources")
async def list_sources(p: Principal = Depends(current_principal)) -> list[dict]:
    async with db_session(p.user.id) as s:
        return [source_out(x) for x in await _enabled_sources(s)]


@router.get("/workspaces/{ws_id}/hub/browse")
async def browse(
    ws_id: uuid.UUID,
    q: str = Query(default="", max_length=200),
    kind: str = Query(default="", max_length=40),
    source_id: uuid.UUID | None = None,
    p: Principal = Depends(current_principal),
) -> dict:
    async with db_session(p.user.id) as s:
        await my_role(s, ws_id, p.user.id)
        sources = await _enabled_sources(s)
        installed = {
            r.name: r.version
            for r in (
                await s.scalars(select(HubInstalledPackage).where(HubInstalledPackage.workspace_id == ws_id))
            ).all()
        }
    terms = [t for t in q.lower().split() if t]
    out = []
    for src in sources:
        if source_id and src.id != source_id:
            continue
        for pkg in src.packages or []:
            if kind and kind not in (pkg.get("kinds") or []):
                continue
            hay = " ".join(
                [
                    pkg.get("name", ""),
                    pkg.get("description", ""),
                    pkg.get("author", ""),
                    *pkg.get("keywords", []),
                ]
            ).lower()
            if terms and not all(t in hay for t in terms):
                continue
            inst = installed.get(pkg["name"])
            try:
                upd = inst is not None and M.compare_versions(pkg["latest"], inst) > 0
            except ValueError:
                upd = False
            out.append(
                {
                    **{k: v for k, v in pkg.items() if k != "versions"},
                    "versions": [
                        {k: v[k] for k in ("version", "size", "min_virelo_version", "signer", "published_at")}
                        for v in pkg.get("versions", [])[:20]
                    ],
                    "source_id": str(src.id),
                    "source_name": src.name or src.url,
                    "installed_version": inst,
                    "update_available": bool(upd),
                }
            )
    out.sort(key=lambda x: (x["name"], x["source_name"]))
    return {"sources": [source_out(x) for x in sources], "packages": out[:500], "total": len(out)}


# ---------------------------------------------------------------------------- export


@router.get("/workspaces/{ws_id}/hub/exportable")
async def exportable(ws_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    """What can go into a package, grouped by kind."""
    async with db_session(p.user.id) as s:
        await my_role(s, ws_id, p.user.id)

        async def named(model, extra=None):
            rows = (
                await s.scalars(select(model).where(model.workspace_id == ws_id).order_by(model.name))
            ).all()
            return [{"id": str(r.id), "name": r.name, **(extra(r) if extra else {})} for r in rows]

        lib = (
            await s.scalars(
                select(HubLibraryItem)
                .where(HubLibraryItem.workspace_id == ws_id)
                .order_by(HubLibraryItem.name)
            )
        ).all()
        return {
            "agents": await named(Agent, lambda a: {"detail": f"@{a.slug}"}),
            "automations": await named(
                Automation, lambda a: {"detail": "enabled" if a.enabled else "disabled"}
            ),
            "video_templates": await named(VideoTemplate, lambda t: {"detail": t.preset}),
            "brand_kits": await named(BrandKit, lambda k: {"detail": f"{len(k.fonts or [])} fonts"}),
            "library_items": [
                {"id": str(li.id), "name": li.name, "detail": M.KIND_LABELS[li.kind], "kind": li.kind}
                for li in lib
            ],
            "knowledge": await named(KnowledgeCollection),
        }


@router.post("/workspaces/{ws_id}/hub/exports", status_code=202)
async def start_export(
    ws_id: uuid.UUID, body: content.ExportRequest, p: Principal = Depends(current_principal)
) -> dict:
    if body.items.empty():
        raise HTTPException(422, "Choose at least one item to export.")
    m = {
        "format": M.FORMAT,
        "name": body.name,
        "version": body.version,
        "licence": body.licence,
        "author": body.author,
        "description": body.description,
        "homepage": body.homepage,
        "keywords": body.keywords,
        "min_virelo_version": body.min_virelo_version,
        "kinds": ["agent"],
        "contents": [{"kind": "agent", "key": "x", "name": "x", "path": "items/agents/x.json"}],
        "files": [{"path": "items/agents/x.json", "sha256": "0" * 64, "size": 0}],
    }
    _, errs = M.validate_manifest(m)  # check the package details before starting a job
    if errs:
        raise HTTPException(422, errs[0])
    async with db_session(p.user.id) as s:
        await _writer(s, ws_id, p)
    job = await create_job(p.user, ws_id, "hub.export", {"request": body.model_dump(mode="json")})
    return {"job_id": str(job.id), "job": job_out(job)}


@router.get("/workspaces/{ws_id}/hub/exports")
async def list_exports(ws_id: uuid.UUID, p: Principal = Depends(current_principal)) -> list[dict]:
    async with db_session(p.user.id) as s:
        await my_role(s, ws_id, p.user.id)
        jobs = (
            await s.scalars(
                select(Job)
                .where(Job.workspace_id == ws_id, Job.kind == "hub.export")
                .order_by(Job.created_at.desc())
                .limit(20)
            )
        ).all()
        alive = set(
            await s.scalars(
                select(Asset.id).where(
                    Asset.workspace_id == ws_id,
                    Asset.id.in_([content._uuid(j.output.get("asset_id")) for j in jobs if j.output]),
                )
            )
        )
    out = []
    for j in jobs:
        o = job_out(j)
        aid = content._uuid((j.output or {}).get("asset_id"))
        o["asset_exists"] = aid in alive
        out.append(o)
    return out


# ---------------------------------------------------------------------------- import


async def _import(s, import_id: uuid.UUID) -> HubImport:
    r = await s.get(HubImport, import_id)
    if r is None:
        raise HTTPException(404, "Import not found")
    return r


async def _writable_import(s, import_id: uuid.UUID, p: Principal) -> HubImport:
    """The import, locked so a double-click on "apply" (or "discard") can't start two jobs for it. The role
    is checked before locking: under row security a locking read also needs the update policy, so a viewer
    would otherwise get "not found" instead of "not allowed"."""
    r = await _import(s, import_id)
    await _writer(s, r.workspace_id, p)
    await s.refresh(r, with_for_update=True)
    return r


@router.post("/workspaces/{ws_id}/hub/imports", status_code=201)
async def upload_import(
    ws_id: uuid.UUID,
    request: Request,
    file: UploadFile = File(...),
    p: Principal = Depends(current_principal),
) -> dict:
    """Upload a .vpkg: it is checked (structure, limits, manifest, hashes, signature) and analysed for the
    preview. Nothing is imported until POST /hub/imports/{id}/apply."""
    await rate_limit(f"hub-import:{p.user.id}", 30, 600)
    policy = await get_policy()
    async with db_session(p.user.id) as s:
        await _writer(s, ws_id, p)
    if not policy.allow_imports:
        raise HTTPException(403, "An administrator has turned off package imports on this installation.")
    cap = get_settings().hub_max_package_bytes
    data = await file.read(cap + 1)
    if len(data) > cap:
        raise HTTPException(413, f"Packages can be at most {cap // 1024**2} MiB.")
    try:
        # Checking up to 200 MiB of decompressed data takes seconds: off the event loop.
        pkg = await asyncio.to_thread(read_package, data, limits())
    except PackageError as e:
        raise HTTPException(
            422, {"code": "invalid_package", "message": e.problems[0], "problems": e.problems[:20]}
        ) from e
    imp_id = uuid.uuid4()
    key = import_key(ws_id, imp_id)
    await storage.put_bytes(key, data, "application/zip")
    async with db_session(p.user.id) as s:
        await _writer(s, ws_id, p)
        analysis = await content.analyse(s, ws_id, pkg, policy)
        r = HubImport(
            id=imp_id,
            workspace_id=ws_id,
            status="ready",
            origin="upload",
            filename=(file.filename or "package.vpkg")[:300],
            package_name=pkg.manifest.name,
            package_version=pkg.manifest.version,
            sha256=pkg.sha256,
            size_bytes=pkg.size,
            storage_key=key,
            analysis=analysis,
            created_by=p.user.id,
        )
        s.add(r)
        await audit(
            s,
            "hub.import_preview",
            actor=p.user.id,
            target_type="hub_import",
            target_id=imp_id,
            workspace_id=ws_id,
            ip=client_ip(request),
            package=pkg.manifest.name,
            version=pkg.manifest.version,
            sha256=pkg.sha256,
            signature=analysis["signature"]["status"],
            signer=analysis["signature"]["fingerprint"],
        )
        await s.flush()
        await s.refresh(r)
        return import_out(r)


class FromIndexIn(BaseModel):
    source_id: uuid.UUID
    name: str = Field(min_length=1, max_length=64)
    version: str | None = Field(default=None, max_length=64)


@router.post("/workspaces/{ws_id}/hub/imports/from-index", status_code=201)
async def import_from_index(
    ws_id: uuid.UUID, body: FromIndexIn, p: Principal = Depends(current_principal)
) -> dict:
    """Download a package listed by an enabled Hub index (a background job), then show its preview."""
    policy = await get_policy()
    if not policy.allow_imports or not policy.allow_index_installs:
        raise HTTPException(403, "An administrator has turned off installing packages from Hub indexes.")
    async with db_session(p.user.id) as s:
        await _writer(s, ws_id, p)
        src = await s.get(HubSource, body.source_id)
        if src is None or not src.enabled:
            raise HTTPException(404, "Hub source not found")
        found = index.find_version(src.packages or [], body.name, body.version)
        if found is None:
            raise HTTPException(404, "That package version is not listed by this source.")
        v = found["version"]
        if err := index.check_index_url(v["url"]):
            raise HTTPException(422, err)
        r = HubImport(
            workspace_id=ws_id,
            status="fetching",
            origin="index",
            source_id=src.id,
            source_url=v["url"],
            filename=v["url"].rsplit("/", 1)[-1][:300],
            package_name=body.name,
            package_version=v["version"],
            sha256=v["sha256"],
            created_by=p.user.id,
        )
        s.add(r)
        await s.flush()
        imp_id = r.id
    try:
        job = await create_job(
            p.user, ws_id, "hub.fetch", {"import_id": str(imp_id), "url": v["url"], "sha256": v["sha256"]}
        )
    except HTTPException:
        async with db_session(p.user.id) as s:
            r = await s.get(HubImport, imp_id)
            r.status, r.error = "failed", "Could not start the download."
        raise
    async with db_session(p.user.id) as s:
        r = await s.get(HubImport, imp_id)
        r.job_id = job.id
        await s.flush()
        return import_out(r, job)


@router.get("/workspaces/{ws_id}/hub/imports")
async def list_imports(ws_id: uuid.UUID, p: Principal = Depends(current_principal)) -> list[dict]:
    async with db_session(p.user.id) as s:
        await my_role(s, ws_id, p.user.id)
        rows = (
            await s.scalars(
                select(HubImport)
                .where(HubImport.workspace_id == ws_id, HubImport.status != "discarded")
                .order_by(HubImport.created_at.desc())
                .limit(30)
            )
        ).all()
        out = []
        for r in rows:
            o = import_out(r)
            o["analysis"] = {}  # the list stays small; GET /hub/imports/{id} has the full preview
            out.append(o)
        return out


@router.get("/hub/imports/{import_id}")
async def get_import(import_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        r = await _import(s, import_id)
        job = await s.get(Job, r.job_id) if r.job_id else None
        return import_out(r, job)


@router.post("/hub/imports/{import_id}/apply", status_code=202)
async def apply_import(
    import_id: uuid.UUID, body: content.ApplyIn, p: Principal = Depends(current_principal)
) -> dict:
    async with db_session(p.user.id) as s:
        r = await _writable_import(s, import_id, p)
        if r.status != "ready":
            raise HTTPException(409, f"This import is {r.status}.")
        analysis = r.analysis or {}
        if not analysis.get("policy", {}).get("allowed", True):
            raise HTTPException(403, " ".join(analysis["policy"]["problems"]))
        req = analysis.get("requires", {})
        if req.get("accept_signer_change") and not body.accept_signer_change:
            raise HTTPException(
                409,
                {
                    "code": "signer_changed",
                    "message": "This package is signed by a different key than the installed version.",
                },
            )
        if req.get("acknowledge_unverified") and not body.acknowledge_unverified:
            raise HTTPException(
                409,
                {
                    "code": "unverified",
                    "message": "The package is not from a trusted publisher. Confirm that you want to import it.",
                },
            )
        r.status, r.error = "applying", ""
        ws_id = r.workspace_id
    try:
        job = await create_job(
            p.user,
            ws_id,
            "hub.import",
            {"import_id": str(import_id), "decisions": body.model_dump(mode="json")},
        )
    except HTTPException:
        async with db_session(p.user.id) as s:
            r = await s.get(HubImport, import_id)
            r.status = "ready"
        raise
    async with db_session(p.user.id) as s:
        r = await s.get(HubImport, import_id)
        r.job_id = job.id
        await s.flush()
        return import_out(r, job)


@router.delete("/hub/imports/{import_id}", status_code=204)
async def discard_import(import_id: uuid.UUID, p: Principal = Depends(current_principal)) -> None:
    async with db_session(p.user.id) as s:
        r = await _writable_import(s, import_id, p)
        if r.status in ("applying", "fetching"):
            raise HTTPException(409, f"This import is {r.status}; wait for it to finish.")
        key = r.storage_key
        r.status, r.storage_key = "discarded", ""
    if key:
        with contextlib.suppress(Exception):
            await storage.delete(key)


# ---------------------------------------------------------------------------- library


class LibraryIn(BaseModel):
    kind: Literal["studio_template", "prompt_library"]
    name: str = Field(min_length=1, max_length=200)
    slug: str | None = Field(default=None, max_length=60)
    description: str = Field(default="", max_length=2000)
    # studio_template: {"media": "image|video|speech", "params": {...}}; prompt_library: {"prompts": [...]}
    data: dict[str, Any]

    @field_validator("slug")
    @classmethod
    def _slug(cls, v: str | None) -> str | None:
        if v is not None and not M.KEY_RE.match(v):
            raise ValueError("use lower-case letters, digits, '-' or '_'")
        return v


class LibraryPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    data: dict[str, Any] | None = None


def _check_library(kind: str, name: str, slug: str, description: str, data: dict[str, Any]) -> dict[str, Any]:
    raw = {"name": name, "slug": slug, "description": description, **data}
    it, errs = M.validate_item(kind, raw)
    if it is None:
        raise HTTPException(422, errs[0])
    return it.model_dump(mode="json", exclude={"name", "slug", "description"})


@router.get("/workspaces/{ws_id}/hub/library")
async def list_library(
    ws_id: uuid.UUID, kind: str | None = None, p: Principal = Depends(current_principal)
) -> list[dict]:
    async with db_session(p.user.id) as s:
        await my_role(s, ws_id, p.user.id)
        q = select(HubLibraryItem).where(HubLibraryItem.workspace_id == ws_id)
        if kind:
            q = q.where(HubLibraryItem.kind == kind)
        return [library_out(x) for x in (await s.scalars(q.order_by(HubLibraryItem.name))).all()]


@router.post("/workspaces/{ws_id}/hub/library", status_code=201)
async def create_library(
    ws_id: uuid.UUID, body: LibraryIn, p: Principal = Depends(current_principal)
) -> dict:
    async with db_session(p.user.id) as s:
        await _writer(s, ws_id, p, "change the library")
        taken = set(
            await s.scalars(
                select(HubLibraryItem.slug).where(
                    HubLibraryItem.workspace_id == ws_id, HubLibraryItem.kind == body.kind
                )
            )
        )
        slug = body.slug or content._unique(content._slug(body.name, body.kind.replace("_", "-")), taken)
        if slug in taken:
            raise HTTPException(409, f"'{slug}' is already used in this workspace.")
        data = _check_library(body.kind, body.name, slug, body.description, body.data)
        li = HubLibraryItem(
            workspace_id=ws_id,
            kind=body.kind,
            slug=slug,
            name=body.name.strip(),
            description=body.description.strip(),
            data=data,
            created_by=p.user.id,
        )
        s.add(li)
        await s.flush()
        await s.refresh(li)
        return library_out(li)


@router.patch("/hub/library/{item_id}")
async def update_library(
    item_id: uuid.UUID, body: LibraryPatch, p: Principal = Depends(current_principal)
) -> dict:
    async with db_session(p.user.id) as s:
        li = await s.get(HubLibraryItem, item_id)
        if li is None:
            raise HTTPException(404, "Not found")
        await _writer(s, li.workspace_id, p, "change the library")
        name = body.name.strip() if body.name is not None else li.name
        desc = body.description.strip() if body.description is not None else li.description
        data = _check_library(li.kind, name, li.slug, desc, body.data if body.data is not None else li.data)
        li.name, li.description, li.data = name, desc, data
        li.updated_at = func.now()
        await s.flush()
        await s.refresh(li)
        return library_out(li)


@router.delete("/hub/library/{item_id}", status_code=204)
async def delete_library(item_id: uuid.UUID, p: Principal = Depends(current_principal)) -> None:
    async with db_session(p.user.id) as s:
        li = await s.get(HubLibraryItem, item_id)
        if li is None:
            raise HTTPException(404, "Not found")
        await _writer(s, li.workspace_id, p, "change the library")
        await s.delete(li)


@router.get("/hub/format")
async def package_format(p: Principal = Depends(current_principal)) -> dict:
    """Package kinds and accepted licences, for the export form."""
    return {
        "format": M.FORMAT,
        "kinds": [{"kind": k, "label": M.KIND_LABELS[k]} for k in M.KINDS],
        "licences": sorted(M.OSI_FSF_LICENCES)
        + ["CC0-1.0", "CC-BY-4.0", "CC-BY-SA-4.0", "CC-BY-NC-4.0", "CC-BY-ND-4.0", "CC-BY-NC-SA-4.0"],
        "max_package_bytes": get_settings().hub_max_package_bytes,
    }
