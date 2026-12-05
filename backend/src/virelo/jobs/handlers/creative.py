# SPDX-License-Identifier: AGPL-3.0-or-later
"""Creative pipeline jobs on the `cpu-media` queue (FFmpeg and Pillow run inside the worker image).

- `video.render`: render a timeline to MP4 (see virelo.creative.render);
- `image.brand`: put a brand kit's logo on an existing image (new asset, lineage to the original).
"""

from __future__ import annotations

import uuid

from pydantic import BaseModel

from virelo.creative.brand import Corner
from virelo.creative.render import RenderIn, render
from virelo.creative.service import image_branding, load_assets
from virelo.db import db_session
from virelo.jobs.base import JobContext, JobFailed, job_kind
from virelo.services import storage
from virelo.services.assets import create_asset


@job_kind(
    "video.render",
    queue="cpu-media",
    input_model=RenderIn,
    timeout_s=3600,
    max_attempts=2,
    about="Render a video timeline (clips, transitions, audio, text, captions, brand) to MP4 with FFmpeg",
    quota="renders_per_day",
)
async def video_render(ctx: JobContext, inp: RenderIn) -> dict:
    return await render(ctx, inp)


class ImageBrandIn(BaseModel):
    image_asset_id: uuid.UUID
    brand_kit_id: uuid.UUID
    position: Corner | None = None  # default: the kit's watermark position


@job_kind(
    "image.brand",
    queue="cpu-media",
    input_model=ImageBrandIn,
    timeout_s=300,
    about="Put a brand kit's logo on an image",
)
async def image_brand(ctx: JobContext, inp: ImageBrandIn) -> dict:
    src = (await load_assets(ctx.workspace_id, [inp.image_asset_id]))[inp.image_asset_id]
    if src.kind != "image" or src.size_bytes > 30 * 1024**2:
        raise JobFailed("Choose an image of at most 30 MB.")
    branding = await image_branding(ctx.workspace_id, inp.brand_kit_id, True)
    if not (branding.light or branding.dark):
        raise JobFailed("The brand kit has no logo.")
    if inp.position:
        branding.brand.style.watermark.position = inp.position
    out = branding.stamp(await storage.get_bytes(src.storage_key, max_bytes=30 * 1024**2 + 1))
    async with db_session(is_admin=True) as s:
        a = await create_asset(
            s,
            workspace_id=ctx.workspace_id,
            created_by=ctx.user_id,
            data=out,
            name=f"{src.name.rsplit('.', 1)[0]}-branded.png",
            source="generated",
            mime="image/png",
            provenance={
                "generator": "pillow",
                "job_kind": "image.brand",
                "brand_kit_id": branding.brand.id,
                "source_asset": str(src.id),
                "watermark": branding.brand.style.watermark.model_dump(),
            },
            parent_id=src.id,
            job_id=ctx.job_id,
        )
    return {"asset_ids": [str(a.id)]}
