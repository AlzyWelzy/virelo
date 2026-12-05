# SPDX-License-Identifier: AGPL-3.0-or-later
"""Community Hub jobs (docs/COMMUNITY_HUB.md).

- hub.export: build a .vpkg from chosen workspace items, sign it with the installation key and save it to Files;
- hub.fetch: download a package from a Hub index (SSRF-safe, sha256-checked) and prepare its import preview;
- hub.import: apply a previewed import with the importer's decisions.

All three run as the user who started them (row-level security applies); only reading the installation's
signing key and import policy uses an administrative session. They are started by the Hub endpoints, never
through the generic jobs API.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import uuid
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import func

from virelo.config import get_settings
from virelo.db import db_session
from virelo.db.models_hub import HubImport
from virelo.hub import content
from virelo.hub.archive import Limits, PackageError, build_package, read_package
from virelo.hub.policy import get_policy
from virelo.jobs.base import JobContext, JobFailed, job_kind, owned_by_ending_job
from virelo.services import storage

log = logging.getLogger("virelo.hub")


def limits() -> Limits:
    return Limits(max_package_bytes=get_settings().hub_max_package_bytes)


def import_key(ws_id: uuid.UUID, import_id: uuid.UUID) -> str:
    return f"hub/{ws_id}/{import_id}.vpkg"


# ---------------------------------------------------------------------------- export


class ExportJobIn(BaseModel):
    request: content.ExportRequest


@job_kind(
    "hub.export",
    queue="cpu-default",
    input_model=ExportJobIn,
    timeout_s=900,
    max_attempts=2,
    about="Build a Community Hub package from workspace items",
    direct=False,
)
async def export_package(ctx: JobContext, inp: ExportJobIn) -> dict[str, Any]:
    from virelo.hub.signing import installation_signer, verify
    from virelo.services.assets import create_asset
    from virelo.services.audit import audit

    req = inp.request
    if ctx.user_id is None:
        raise JobFailed("Exports need a user.")
    await ctx.progress(0.05, "collecting items")

    async def read_bytes(key: str, cap: int) -> bytes:
        return await storage.get_bytes(key, max_bytes=cap)

    async with db_session(ctx.user_id) as s:
        try:
            col = await content.collect_export(s, ctx.workspace_id, req.items, read_bytes)
        except LookupError as e:
            raise JobFailed(str(e)) from e
    if not col.contents:
        raise JobFailed("Nothing to export: choose at least one item.")
    items = {(c["kind"], c["key"]): json.loads(col.files[c["path"]]) for c in col.contents}
    manifest = content.build_manifest(req, col, items)
    await ctx.progress(0.6, "signing")
    signer = None
    if req.sign:
        async with db_session(is_admin=True) as s:
            signer = await installation_signer(s)
    try:
        data, final = build_package(manifest, col.files, signer)
    except PackageError as e:
        raise JobFailed(f"The package is not valid: {e}") from e
    if len(data) > get_settings().hub_max_package_bytes:
        raise JobFailed(
            f"The package would be {len(data) // 1024**2} MiB, over the "
            f"{get_settings().hub_max_package_bytes // 1024**2} MiB limit. Leave out documents or files."
        )
    pkg = read_package(data, limits())  # what importers will see; catches any writer bug
    check = verify(pkg.manifest_bytes, pkg.signature)
    await ctx.progress(0.85, "saving to Files")
    async with db_session(ctx.user_id) as s:
        a = await create_asset(
            s,
            workspace_id=ctx.workspace_id,
            created_by=ctx.user_id,
            data=data,
            name=f"{req.name}-{req.version}.vpkg",
            source="generated",
            mime="application/zip",
            provenance={
                "hub_export": {
                    "name": req.name,
                    "version": req.version,
                    "licence": req.licence,
                    "items": [f"{c['kind']}:{c['key']}" for c in col.contents],
                    "signer": check.fingerprint,
                },
                "job_id": str(ctx.job_id),
            },
            job_id=ctx.job_id,
        )
        await audit(
            s,
            "hub.export",
            actor=ctx.user_id,
            target_type="asset",
            target_id=a.id,
            workspace_id=ctx.workspace_id,
            package=req.name,
            version=req.version,
            items=len(col.contents),
            signed=check.status == "valid",
            signer=check.fingerprint,
        )
        asset_id = a.id
    return {
        "asset_id": str(asset_id),
        "url": f"/api/assets/{asset_id}/content?download=true",
        "name": f"{req.name}-{req.version}.vpkg",
        "size": len(data),
        "sha256": pkg.sha256,
        "signed": check.status == "valid",
        "fingerprint": check.fingerprint,
        "items": len(col.contents),
        "permissions": final.get("permissions", {}),
        "warnings": col.warnings[:50],
    }


# ---------------------------------------------------------------------------- fetch from an index


class FetchJobIn(BaseModel):
    import_id: uuid.UUID
    url: str = Field(max_length=2000)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


async def _fetch_failed(inp: FetchJobIn, status: str, error: str) -> None:
    async with db_session(is_admin=True) as s:
        imp = await s.get(HubImport, inp.import_id)
        if imp is not None and imp.status == "fetching" and owned_by_ending_job(imp.workspace_id):
            imp.status = "failed"
            imp.error = "Cancelled." if status == "cancelled" else (error or "Download failed.")[:2000]


@job_kind(
    "hub.fetch",
    queue="cpu-default",
    input_model=FetchJobIn,
    timeout_s=600,
    max_attempts=2,
    about="Download a package from a Community Hub index",
    on_unsuccessful=_fetch_failed,
    direct=False,
)
async def fetch_package(ctx: JobContext, inp: FetchJobIn) -> dict[str, Any]:
    from virelo.hub import index

    await ctx.progress(0.1, "downloading")
    try:
        data = await index.fetch_package(inp.url, inp.sha256, max_bytes=get_settings().hub_max_package_bytes)
    except index.FetchError as e:
        raise JobFailed(str(e)) from e
    await ctx.progress(0.6, "checking")
    try:
        pkg = await asyncio.to_thread(read_package, data, limits())
    except PackageError as e:
        raise JobFailed("The package was refused: " + "; ".join(e.problems[:5])) from e
    policy = await get_policy()
    key = import_key(ctx.workspace_id, inp.import_id)
    await storage.put_bytes(key, data, "application/zip")
    async with db_session(ctx.user_id) as s:
        imp = await s.get(HubImport, inp.import_id)
        if imp is None or imp.status != "fetching":
            raise JobFailed("The import was discarded.")
        imp.analysis = await content.analyse(s, ctx.workspace_id, pkg, policy)
        imp.storage_key, imp.sha256, imp.size_bytes = key, pkg.sha256, pkg.size
        imp.package_name, imp.package_version = pkg.manifest.name, pkg.manifest.version
        imp.status, imp.error = "ready", ""
    return {"import_id": str(inp.import_id), "package": pkg.manifest.name, "version": pkg.manifest.version}


# ---------------------------------------------------------------------------- apply an import


class ImportJobIn(BaseModel):
    import_id: uuid.UUID
    decisions: content.ApplyIn


async def _import_failed(inp: ImportJobIn, status: str, error: str) -> None:
    # Back to the preview with the reason, so the importer can change the decisions and try again.
    async with db_session(is_admin=True) as s:
        imp = await s.get(HubImport, inp.import_id)
        if imp is not None and imp.status == "applying" and owned_by_ending_job(imp.workspace_id):
            imp.status = "ready"
            imp.error = "Cancelled." if status == "cancelled" else (error or "The import failed.")[:2000]


@job_kind(
    "hub.import",
    queue="cpu-default",
    input_model=ImportJobIn,
    timeout_s=900,
    max_attempts=1,
    about="Install a Community Hub package into a workspace",
    on_unsuccessful=_import_failed,
    direct=False,
)
async def import_package(ctx: JobContext, inp: ImportJobIn) -> dict[str, Any]:
    from virelo.jobs.handlers.collab import start_ingest_jobs
    from virelo.services.audit import audit
    from virelo.services.events import emit_event

    if ctx.user_id is None:
        raise JobFailed("Imports need a user.")
    async with db_session(ctx.user_id) as s:
        imp = await s.get(HubImport, inp.import_id)
        # The import must belong to the job's workspace: a job started elsewhere (an automation's job node)
        # must not install another workspace's package here.
        if imp is None or imp.status != "applying" or imp.workspace_id != ctx.workspace_id:
            raise JobFailed("This import is not waiting to be applied.")
        key, source_id = imp.storage_key, imp.source_id
    await ctx.progress(0.1, "checking the package again")
    try:
        data = await storage.get_bytes(key, max_bytes=get_settings().hub_max_package_bytes)
        pkg = await asyncio.to_thread(read_package, data, limits())
    except PackageError as e:
        raise JobFailed("The package was refused: " + "; ".join(e.problems[:5])) from e
    policy = await get_policy()
    await ctx.progress(0.3, "importing")
    async with db_session(ctx.user_id) as s:
        try:
            res = await content.apply(
                s,
                ws_id=ctx.workspace_id,
                user_id=ctx.user_id,
                pkg=pkg,
                policy=policy,
                decisions=inp.decisions,
                source_id=source_id,
            )
        except content.ImportRefused as e:
            raise JobFailed(str(e)) from e
        except ValueError as e:  # e.g. a font or timeline that fails the feature's own validation
            raise JobFailed(f"An item could not be imported: {e}") from e
        imp = await s.get(HubImport, inp.import_id)
        imp.status, imp.error, imp.applied_at = "applied", "", func.now()
        imp.decisions = inp.decisions.model_dump(mode="json")
        imp.result = res.public()
        imp.storage_key = ""
        await audit(
            s,
            "hub.import",
            actor=ctx.user_id,
            target_type="hub_package",
            target_id=res.installed_id or "",
            workspace_id=ctx.workspace_id,
            package=pkg.manifest.name,
            version=pkg.manifest.version,
            sha256=pkg.sha256,
            signature=imp.analysis.get("signature", {}).get("status"),
            signer=imp.analysis.get("signature", {}).get("fingerprint"),
            items=[{"ref": i["ref"], "action": i["action"]} for i in res.items],
        )
    await ctx.progress(0.8, "finishing")
    started = await start_ingest_jobs(ctx.user_id, ctx.workspace_id, res.document_ids)
    for aid in res.automation_ids:  # replaced workflows were disabled: drop their schedules
        with contextlib.suppress(Exception):
            from virelo.automation import schedules

            await schedules.sync_schedule(aid, False, None)
    with contextlib.suppress(Exception):
        await storage.delete(key)
    await emit_event(
        ctx.workspace_id,
        "hub.package.installed",
        {
            "package": pkg.manifest.name,
            "version": pkg.manifest.version,
            "sha256": pkg.sha256,
            "items": [{"ref": i["ref"], "action": i["action"], "id": i["target_id"]} for i in res.items],
        },
    )
    return {**res.public(), "indexing_jobs": started}
