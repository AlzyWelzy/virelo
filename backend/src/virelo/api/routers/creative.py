# SPDX-License-Identifier: AGPL-3.0-or-later
"""Creative pipeline API: brand kits, video templates, video projects and rendering.

Everything is workspace data under row-level security: resources of workspaces the caller is not a member of
are 404, viewers can read but not change (403). Rendering starts `video.render` jobs (cpu-media queue); poll
or stream them with the jobs API.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select, update

from virelo.api.deps import Principal, current_principal
from virelo.api.routers.workspaces import WRITERS, my_role
from virelo.creative import timeline as tl
from virelo.creative.brand import BrandStyle, FontRef, validate_font
from virelo.creative.presets import PRESETS, QUALITY, PresetName, Quality
from virelo.creative.render import RenderIn
from virelo.creative.service import delete_objects, drop_unused_fonts, font_ids
from virelo.creative.templates import BUILTIN
from virelo.db import db_session
from virelo.db.models import Asset, Job
from virelo.db.models_creative import BrandKit, VideoProject, VideoTemplate
from virelo.jobs.service import create_job, job_out
from virelo.services.assets import asset_out, create_asset
from virelo.services.audit import audit

router = APIRouter(tags=["creative"])

MAX_FONTS = 12


def _now() -> datetime:
    return datetime.now(UTC)


async def _writable(s, ws_id: uuid.UUID, p: Principal) -> None:
    if await my_role(s, ws_id, p.user.id) not in WRITERS:
        raise HTTPException(403, "Viewers can't change creative projects or brand kits.")


async def _check_asset(
    s, ws_id: uuid.UUID, asset_id: uuid.UUID | None, kinds: tuple[str, ...], what: str
) -> None:
    if asset_id is None:
        return
    a = await s.get(Asset, asset_id)  # RLS: other workspaces' files are not found
    if a is None or a.workspace_id != ws_id:
        raise HTTPException(400, f"{what}: the file was not found in this workspace.")
    if a.kind not in kinds:
        raise HTTPException(400, f"{what} must be {' or '.join(kinds)} (got {a.kind}).")


async def _check_timeline(s, ws_id: uuid.UUID, t: tl.Timeline) -> None:
    for i, c in enumerate(t.clips, 1):
        await _check_asset(s, ws_id, c.asset_id, ("video", "image"), f"Clip {i}")
    for i, a in enumerate(t.audio, 1):
        await _check_asset(s, ws_id, a.asset_id, ("audio", "video"), f"Audio track {i}")
    if t.captions:
        await _check_asset(s, ws_id, t.captions.asset_id, ("document", "file"), "Captions")


@router.get("/creative/presets")
async def presets(p: Principal = Depends(current_principal)) -> dict:
    return {
        "presets": [x.public() for x in PRESETS.values()],
        "quality": list(QUALITY),
        "limits": {"clips": tl.MAX_CLIPS, "audio": tl.MAX_AUDIO, "overlays": tl.MAX_OVERLAYS},
    }


# ---------------------------------------------------------------------------- brand kits


def kit_out(k: BrandKit) -> dict[str, Any]:
    return {
        "id": str(k.id),
        "workspace_id": str(k.workspace_id),
        "name": k.name,
        "is_default": k.is_default,
        "style": BrandStyle.model_validate(k.style or {}).model_dump(mode="json"),
        "fonts": list(k.fonts or []),
        "logo_light_asset_id": str(k.logo_light_asset_id) if k.logo_light_asset_id else None,
        "logo_dark_asset_id": str(k.logo_dark_asset_id) if k.logo_dark_asset_id else None,
        "intro_asset_id": str(k.intro_asset_id) if k.intro_asset_id else None,
        "outro_asset_id": str(k.outro_asset_id) if k.outro_asset_id else None,
        "created_by": str(k.created_by) if k.created_by else None,
        "created_at": k.created_at.isoformat() if k.created_at else None,
        "updated_at": k.updated_at.isoformat() if k.updated_at else None,
    }


class BrandKitIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    is_default: bool = False
    style: BrandStyle = Field(default_factory=BrandStyle)
    logo_light_asset_id: uuid.UUID | None = None
    logo_dark_asset_id: uuid.UUID | None = None
    intro_asset_id: uuid.UUID | None = None
    outro_asset_id: uuid.UUID | None = None


class BrandKitPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    is_default: bool | None = None
    style: BrandStyle | None = None
    logo_light_asset_id: uuid.UUID | None = None
    logo_dark_asset_id: uuid.UUID | None = None
    intro_asset_id: uuid.UUID | None = None
    outro_asset_id: uuid.UUID | None = None


_KIT_FILES = {
    "logo_light_asset_id": (("image",), "The light logo"),
    "logo_dark_asset_id": (("image",), "The dark logo"),
    "intro_asset_id": (("video", "image"), "The intro"),
    "outro_asset_id": (("video", "image"), "The outro"),
}


async def _make_default(s, k: BrandKit) -> None:
    await s.execute(
        update(BrandKit)
        .where(BrandKit.workspace_id == k.workspace_id, BrandKit.id != k.id, BrandKit.is_default.is_(True))
        .values(is_default=False)
    )


async def _kit(s, kit_id: uuid.UUID) -> BrandKit:
    k = await s.get(BrandKit, kit_id)
    if k is None:
        raise HTTPException(404, "Brand kit not found")
    return k


@router.get("/workspaces/{ws_id}/brand-kits")
async def list_kits(ws_id: uuid.UUID, p: Principal = Depends(current_principal)) -> list[dict]:
    async with db_session(p.user.id) as s:
        await my_role(s, ws_id, p.user.id)
        rows = await s.scalars(
            select(BrandKit)
            .where(BrandKit.workspace_id == ws_id)
            .order_by(BrandKit.is_default.desc(), BrandKit.name)
        )
        return [kit_out(k) for k in rows]


@router.post("/workspaces/{ws_id}/brand-kits", status_code=201)
async def create_kit(ws_id: uuid.UUID, body: BrandKitIn, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        await _writable(s, ws_id, p)
        for field, (kinds, what) in _KIT_FILES.items():
            await _check_asset(s, ws_id, getattr(body, field), kinds, what)
        first = not await s.scalar(select(BrandKit.id).where(BrandKit.workspace_id == ws_id).limit(1))
        k = BrandKit(
            id=uuid.uuid4(),
            workspace_id=ws_id,
            name=body.name.strip(),
            is_default=body.is_default or first,
            style=body.style.model_dump(mode="json"),
            fonts=[],
            created_by=p.user.id,
            **{f: getattr(body, f) for f in _KIT_FILES},
        )
        if k.is_default:
            await _make_default(s, k)
        s.add(k)
        await s.flush()
        await s.refresh(k)
        await audit(
            s,
            "brand_kit.create",
            actor=p.user.id,
            workspace_id=ws_id,
            target_type="brand_kit",
            target_id=k.id,
        )
        return kit_out(k)


@router.get("/brand-kits/{kit_id}")
async def get_kit(kit_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        return kit_out(await _kit(s, kit_id))


@router.patch("/brand-kits/{kit_id}")
async def update_kit(
    kit_id: uuid.UUID, body: BrandKitPatch, p: Principal = Depends(current_principal)
) -> dict:
    async with db_session(p.user.id) as s:
        k = await _kit(s, kit_id)
        await _writable(s, k.workspace_id, p)
        sent = body.model_fields_set
        for field, (kinds, what) in _KIT_FILES.items():
            if field in sent:
                await _check_asset(s, k.workspace_id, getattr(body, field), kinds, what)
                setattr(k, field, getattr(body, field))
        if body.name is not None:
            k.name = body.name.strip()
        if body.style is not None:
            k.style = body.style.model_dump(mode="json")
        if body.is_default is not None:
            if body.is_default:
                await _make_default(s, k)
            k.is_default = body.is_default
        k.updated_at = _now()
        await s.flush()
        await audit(
            s,
            "brand_kit.update",
            actor=p.user.id,
            workspace_id=k.workspace_id,
            target_type="brand_kit",
            target_id=k.id,
            fields=sorted(sent),
        )
        return kit_out(k)


@router.delete("/brand-kits/{kit_id}", status_code=204)
async def delete_kit(kit_id: uuid.UUID, p: Principal = Depends(current_principal)) -> None:
    async with db_session(p.user.id) as s:
        k = await _kit(s, kit_id)
        await _writable(s, k.workspace_id, p)
        # The kit's font files go with it (its logos and clips are ordinary files and stay).
        keys = await drop_unused_fonts(s, k.workspace_id, font_ids(k.fonts), ignore_kit=k.id)
        await s.delete(k)
        await audit(
            s,
            "brand_kit.delete",
            actor=p.user.id,
            workspace_id=k.workspace_id,
            target_type="brand_kit",
            target_id=kit_id,
            name=k.name,
            fonts_deleted=len(keys),
        )
    await delete_objects(keys)


@router.post("/brand-kits/{kit_id}/fonts", status_code=201)
async def add_font(
    kit_id: uuid.UUID,
    file: UploadFile = File(...),
    role: Literal["heading", "body", "caption"] = Form("body"),
    p: Principal = Depends(current_principal),
) -> dict:
    data = await file.read(10 * 1024**2 + 1)
    try:
        font = validate_font(data)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    async with db_session(p.user.id) as s:
        k = await _kit(s, kit_id)
        await _writable(s, k.workspace_id, p)
        if len(k.fonts or []) >= MAX_FONTS:
            raise HTTPException(400, f"A brand kit can have at most {MAX_FONTS} fonts.")
        a = await create_asset(
            s,
            workspace_id=k.workspace_id,
            created_by=p.user.id,
            data=font.data,
            name=f"{font.family.replace(' ', '')}-{font.style.replace(' ', '') or 'Regular'}.{font.format}",
            source="upload",
            mime=f"font/{font.format}",
            provenance={
                "brand_kit_id": str(k.id),
                "original_name": (file.filename or "")[:200],
                "original_format": font.source_format,
            },
            meta={"font_family": font.family, "font_style": font.style},
        )
        ref = FontRef(asset_id=str(a.id), family=font.family, role=role, format=font.format)
        k.fonts = [*(k.fonts or []), ref.model_dump()]
        k.updated_at = _now()
        await s.flush()
        await audit(
            s,
            "brand_kit.font_add",
            actor=p.user.id,
            workspace_id=k.workspace_id,
            target_type="brand_kit",
            target_id=k.id,
            asset_id=str(a.id),
            family=font.family,
        )
        return {"kit": kit_out(k), "asset": asset_out(a)}


@router.delete("/brand-kits/{kit_id}/fonts/{asset_id}")
async def remove_font(
    kit_id: uuid.UUID, asset_id: uuid.UUID, p: Principal = Depends(current_principal)
) -> dict:
    async with db_session(p.user.id) as s:
        k = await _kit(s, kit_id)
        await _writable(s, k.workspace_id, p)
        fonts = [f for f in (k.fonts or []) if f.get("asset_id") != str(asset_id)]
        if len(fonts) == len(k.fonts or []):
            raise HTTPException(404, "Font not found in this brand kit")
        k.fonts = fonts
        k.updated_at = _now()
        await s.flush()
        keys = await drop_unused_fonts(s, k.workspace_id, {str(asset_id)})
        await audit(
            s,
            "brand_kit.font_remove",
            actor=p.user.id,
            workspace_id=k.workspace_id,
            target_type="brand_kit",
            target_id=k.id,
            asset_id=str(asset_id),
        )
        out = kit_out(k)
    await delete_objects(keys)
    return out


# ---------------------------------------------------------------------------- templates


def template_out(t: VideoTemplate) -> dict[str, Any]:
    timeline = tl.Timeline.model_validate(t.timeline or {})
    return {
        "id": str(t.id),
        "builtin": False,
        "workspace_id": str(t.workspace_id),
        "name": t.name,
        "description": t.description,
        "preset": t.preset,
        "timeline": timeline.model_dump(mode="json"),
        "placeholders": tl.placeholders(timeline),
        "variables": tl.text_variables(timeline),
        "tags": [],
        "created_at": t.created_at.isoformat() if t.created_at else None,
        "updated_at": t.updated_at.isoformat() if t.updated_at else None,
    }


class TemplateIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=2000)
    preset: PresetName = "landscape"
    timeline: tl.Timeline


class TemplatePatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    preset: PresetName | None = None
    timeline: tl.Timeline | None = None


async def _template(s, template_id: uuid.UUID) -> VideoTemplate:
    t = await s.get(VideoTemplate, template_id)
    if t is None:
        raise HTTPException(404, "Template not found")
    return t


@router.get("/workspaces/{ws_id}/video-templates")
async def list_templates(ws_id: uuid.UUID, p: Principal = Depends(current_principal)) -> list[dict]:
    async with db_session(p.user.id) as s:
        await my_role(s, ws_id, p.user.id)
        rows = await s.scalars(
            select(VideoTemplate).where(VideoTemplate.workspace_id == ws_id).order_by(VideoTemplate.name)
        )
        own = [template_out(t) for t in rows]
    return [b.public() for b in BUILTIN.values()] + own


@router.post("/workspaces/{ws_id}/video-templates", status_code=201)
async def create_template(
    ws_id: uuid.UUID, body: TemplateIn, p: Principal = Depends(current_principal)
) -> dict:
    async with db_session(p.user.id) as s:
        await _writable(s, ws_id, p)
        await _check_timeline(s, ws_id, body.timeline)
        t = VideoTemplate(
            id=uuid.uuid4(),
            workspace_id=ws_id,
            name=body.name.strip(),
            description=body.description.strip(),
            preset=body.preset,
            timeline=body.timeline.model_dump(mode="json"),
            created_by=p.user.id,
        )
        s.add(t)
        await s.flush()
        await s.refresh(t)
        await audit(
            s,
            "video_template.create",
            actor=p.user.id,
            workspace_id=ws_id,
            target_type="video_template",
            target_id=t.id,
        )
        return template_out(t)


@router.get("/video-templates/{template_id}")
async def get_template(template_id: str, p: Principal = Depends(current_principal)) -> dict:
    if template_id.startswith("builtin:"):
        b = BUILTIN.get(template_id.removeprefix("builtin:"))
        if b is None:
            raise HTTPException(404, "Template not found")
        return b.public()
    try:
        tid = uuid.UUID(template_id)
    except ValueError:
        raise HTTPException(404, "Template not found") from None
    async with db_session(p.user.id) as s:
        return template_out(await _template(s, tid))


@router.patch("/video-templates/{template_id}")
async def update_template(
    template_id: uuid.UUID, body: TemplatePatch, p: Principal = Depends(current_principal)
) -> dict:
    async with db_session(p.user.id) as s:
        t = await _template(s, template_id)
        await _writable(s, t.workspace_id, p)
        if body.timeline is not None:
            await _check_timeline(s, t.workspace_id, body.timeline)
            t.timeline = body.timeline.model_dump(mode="json")
        if body.name is not None:
            t.name = body.name.strip()
        if body.description is not None:
            t.description = body.description.strip()
        if body.preset is not None:
            t.preset = body.preset
        t.updated_at = _now()
        await s.flush()
        await audit(
            s,
            "video_template.update",
            actor=p.user.id,
            workspace_id=t.workspace_id,
            target_type="video_template",
            target_id=t.id,
        )
        return template_out(t)


@router.delete("/video-templates/{template_id}", status_code=204)
async def delete_template(template_id: uuid.UUID, p: Principal = Depends(current_principal)) -> None:
    async with db_session(p.user.id) as s:
        t = await _template(s, template_id)
        await _writable(s, t.workspace_id, p)
        await s.delete(t)
        await audit(
            s,
            "video_template.delete",
            actor=p.user.id,
            workspace_id=t.workspace_id,
            target_type="video_template",
            target_id=template_id,
        )


# ---------------------------------------------------------------------------- projects


def project_out(v: VideoProject) -> dict[str, Any]:
    timeline = tl.Timeline.model_validate(v.timeline or {})
    return {
        "id": str(v.id),
        "workspace_id": str(v.workspace_id),
        "name": v.name,
        "preset": v.preset,
        "brand_kit_id": str(v.brand_kit_id) if v.brand_kit_id else None,
        "template_ref": v.template_ref,
        "timeline": timeline.model_dump(mode="json"),
        "problems": tl.problems(timeline),
        "revision": v.revision,
        "created_by": str(v.created_by) if v.created_by else None,
        "created_at": v.created_at.isoformat() if v.created_at else None,
        "updated_at": v.updated_at.isoformat() if v.updated_at else None,
    }


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    preset: PresetName | None = None
    # A brand kit id, null for none, or "default" for the workspace's default kit (if it has one).
    brand_kit_id: uuid.UUID | Literal["default"] | None = "default"
    timeline: tl.Timeline | None = None
    template_id: str | None = Field(default=None, max_length=80)
    fills: dict[str, uuid.UUID] = Field(default_factory=dict, max_length=60)
    texts: dict[str, str] = Field(default_factory=dict, max_length=60)


class ProjectPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    preset: PresetName | None = None
    brand_kit_id: uuid.UUID | None = None
    timeline: tl.Timeline | None = None
    revision: int | None = None  # the revision this edit is based on; a newer saved revision means 409


async def _project(s, project_id: uuid.UUID) -> VideoProject:
    v = await s.get(VideoProject, project_id)
    if v is None:
        raise HTTPException(404, "Video project not found")
    return v


async def _brand_in_ws(s, ws_id: uuid.UUID, kit_id: uuid.UUID | None) -> None:
    if kit_id is None:
        return
    k = await s.get(BrandKit, kit_id)
    if k is None or k.workspace_id != ws_id:
        raise HTTPException(400, "The brand kit was not found in this workspace.")


@router.get("/workspaces/{ws_id}/video-projects")
async def list_projects(ws_id: uuid.UUID, p: Principal = Depends(current_principal)) -> list[dict]:
    async with db_session(p.user.id) as s:
        await my_role(s, ws_id, p.user.id)
        rows = await s.scalars(
            select(VideoProject)
            .where(VideoProject.workspace_id == ws_id)
            .order_by(VideoProject.updated_at.desc())
            .limit(200)
        )
        return [project_out(v) for v in rows]


@router.post("/workspaces/{ws_id}/video-projects", status_code=201)
async def create_project(
    ws_id: uuid.UUID, body: ProjectIn, p: Principal = Depends(current_principal)
) -> dict:
    async with db_session(p.user.id) as s:
        await _writable(s, ws_id, p)
        preset, ref = body.preset, ""
        timeline = body.timeline or tl.Timeline()
        if body.template_id:
            if body.template_id.startswith("builtin:"):
                builtin = BUILTIN.get(body.template_id.removeprefix("builtin:"))
                if builtin is None:
                    raise HTTPException(400, "Template not found.")
                tpl = builtin.public()
            else:
                try:
                    own = await s.get(VideoTemplate, uuid.UUID(body.template_id))
                except ValueError:
                    own = None
                if own is None or own.workspace_id != ws_id:
                    raise HTTPException(400, "Template not found in this workspace.")
                tpl = template_out(own)
            ref = tpl["id"]
            preset = preset or tpl["preset"]
            timeline = tl.Timeline.model_validate(tpl["timeline"])
        try:
            timeline = tl.fill(timeline, body.fills, body.texts)
        except ValidationError as e:  # e.g. a text fill that leaves an overlay empty
            msg = "; ".join(str(x.get("msg", "")).removeprefix("Value error, ") for x in e.errors()[:3])
            raise HTTPException(422, f"The template could not be filled in: {msg}") from None
        await _check_timeline(s, ws_id, timeline)
        kit_id = body.brand_kit_id
        if kit_id == "default":
            kit_id = await s.scalar(
                select(BrandKit.id).where(BrandKit.workspace_id == ws_id, BrandKit.is_default.is_(True))
            )
        await _brand_in_ws(s, ws_id, kit_id)  # type: ignore[arg-type]
        v = VideoProject(
            id=uuid.uuid4(),
            workspace_id=ws_id,
            name=body.name.strip(),
            timeline=timeline.model_dump(mode="json"),
            preset=preset or "landscape",
            brand_kit_id=kit_id,
            template_ref=ref,
            revision=1,
            created_by=p.user.id,
        )
        s.add(v)
        await s.flush()
        await s.refresh(v)
        return project_out(v)


@router.get("/video-projects/{project_id}")
async def get_project(project_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        return project_out(await _project(s, project_id))


@router.patch("/video-projects/{project_id}")
async def update_project(
    project_id: uuid.UUID, body: ProjectPatch, p: Principal = Depends(current_principal)
) -> dict:
    async with db_session(p.user.id) as s:
        v = await _project(s, project_id)
        await _writable(s, v.workspace_id, p)
        # Lock only after the role check: under RLS, FOR UPDATE hides rows a viewer may read but not change.
        await s.refresh(v, with_for_update=True)
        if body.revision is not None and body.revision != v.revision:
            raise HTTPException(
                409,
                {
                    "code": "revision_conflict",
                    "message": "Someone else saved this project in the meantime. "
                    "Reload it to see their changes.",
                    "revision": v.revision,
                },
            )
        sent = body.model_fields_set
        if body.timeline is not None:
            await _check_timeline(s, v.workspace_id, body.timeline)
            v.timeline = body.timeline.model_dump(mode="json")
        if "brand_kit_id" in sent:
            await _brand_in_ws(s, v.workspace_id, body.brand_kit_id)
            v.brand_kit_id = body.brand_kit_id
        if body.name is not None:
            v.name = body.name.strip()
        if body.preset is not None:
            v.preset = body.preset
        v.revision += 1
        v.updated_at = _now()
        await s.flush()
        return project_out(v)


@router.delete("/video-projects/{project_id}", status_code=204)
async def delete_project(project_id: uuid.UUID, p: Principal = Depends(current_principal)) -> None:
    async with db_session(p.user.id) as s:
        v = await _project(s, project_id)
        await _writable(s, v.workspace_id, p)
        await s.delete(v)
        await audit(
            s,
            "video_project.delete",
            actor=p.user.id,
            workspace_id=v.workspace_id,
            target_type="video_project",
            target_id=project_id,
            name=v.name,
        )


class RenderRequest(BaseModel):
    presets: list[PresetName] = Field(default_factory=list, max_length=4)  # empty: the project's preset
    quality: Quality = "standard"
    trim_to_max: bool = False


@router.post("/video-projects/{project_id}/render", status_code=201)
async def render_project(
    project_id: uuid.UUID, body: RenderRequest, p: Principal = Depends(current_principal)
) -> dict:
    async with db_session(p.user.id) as s:
        v = await _project(s, project_id)
        await _writable(s, v.workspace_id, p)
        timeline = tl.Timeline.model_validate(v.timeline or {})
        issues = tl.problems(timeline)
        if issues:
            raise HTTPException(400, " ".join(issues))
        await _check_timeline(s, v.workspace_id, timeline)
        ws_id, kit_id, name, preset = v.workspace_id, v.brand_kit_id, v.name, v.preset
    jobs = []
    for pr in dict.fromkeys(body.presets or [preset]):
        payload = RenderIn(
            timeline=timeline,
            preset=pr,
            quality=body.quality,
            brand_kit_id=kit_id,
            project_id=project_id,
            name=name[:120],
            trim_to_max=body.trim_to_max,
        ).model_dump(mode="json")
        jobs.append(job_out(await create_job(p.user, ws_id, "video.render", payload, 3)))
    return {"jobs": jobs}


@router.get("/video-projects/{project_id}/renders")
async def project_renders(project_id: uuid.UUID, p: Principal = Depends(current_principal)) -> list[dict]:
    async with db_session(p.user.id) as s:
        v = await _project(s, project_id)
        rows = await s.scalars(
            select(Job)
            .where(
                Job.workspace_id == v.workspace_id,
                Job.kind == "video.render",
                Job.input["project_id"].astext == str(project_id),
            )
            .order_by(Job.created_at.desc())
            .limit(50)
        )
        return [job_out(j) for j in rows]
