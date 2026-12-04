# SPDX-License-Identifier: AGPL-3.0-or-later
"""Agent tools that create images, video and speech.

They submit ordinary jobs as the calling user, so the same role check (viewers can't create), local quotas
and resource queues apply as for the API. Images and speech are awaited for a short while so the agent can
show the result; video and anything slower is reported as still rendering, with a link to Files.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Literal

from fastapi import HTTPException
from pydantic_ai import RunContext
from sqlalchemy import select

from virelo.agents.deps import ChatDeps
from virelo.db import db_session
from virelo.db.models import Asset, Job, User

# Tool activities time out after 3 minutes; stay well inside that.
WAIT_S = 120.0


async def _submit(ctx: RunContext[ChatDeps], kind: str, payload: dict) -> Job | str:
    from virelo.api.routers.workspaces import WRITERS, my_role
    from virelo.jobs.service import create_job

    uid, ws = uuid.UUID(ctx.deps.user_id), uuid.UUID(ctx.deps.workspace_id)
    async with db_session(uid) as s:
        try:
            if await my_role(s, ws, uid) not in WRITERS:
                return "The user is a viewer in this workspace and cannot create files."
        except HTTPException:
            return "Workspace not found."
        user = await s.get(User, uid)
        s.expunge(user)
    try:
        return await create_job(user, ws, kind, payload, 3)
    except HTTPException as e:
        return f"Could not start: {e.detail}"


async def _wait(ctx: RunContext[ChatDeps], job: Job, what: str, wait_s: float = WAIT_S) -> str:
    uid = uuid.UUID(ctx.deps.user_id)
    deadline = time.monotonic() + wait_s
    while True:
        async with db_session(uid) as s:
            j = await s.get(Job, job.id)
            status, output, error = j.status, dict(j.output or {}), j.error
        if status in ("succeeded", "failed", "cancelled") or time.monotonic() > deadline:
            break
        await asyncio.sleep(2)
    if status == "failed":
        return f"The {what} job failed: {error or 'unknown error'}"
    if status == "cancelled":
        return f"The {what} job was cancelled."
    if status != "succeeded":
        return (
            f"The {what} is still being created (job {job.id}). It will appear under Files when it is "
            "ready; tell the user so rather than waiting."
        )
    ids = [uuid.UUID(i) for i in output.get("asset_ids", [])]
    async with db_session(uid) as s:
        assets = list(await s.scalars(select(Asset).where(Asset.id.in_(ids))))
    lines = []
    for a in assets:
        url = f"/api/assets/{a.id}/content"
        lines.append(f"![{a.name}]({url})" if a.kind == "image" else f"[{a.name}]({url})")
    extra = {k: v for k, v in output.items() if k in ("seeds", "seed", "duration_s", "language")}
    return (
        f"Created {len(lines)} file(s), saved under Files:\n"
        + "\n".join(lines)
        + (f"\n{extra}" if extra else "")
    )


async def create_image(
    ctx: RunContext[ChatDeps],
    prompt: str,
    quality: bool = False,
    orientation: Literal["square", "landscape", "portrait"] = "square",
    count: int = 1,
) -> str:
    """Generate images from a detailed text description. Runs on this server's own image models.

    Args:
        prompt: A detailed description of the image: subject, setting, style, lighting, composition.
            Put any text that must appear in the image in quotes.
        quality: True for the slower, higher-quality model that also renders text in images well.
        orientation: square (1:1), landscape (16:9) or portrait (9:16).
        count: Number of variations, 1 to 4.
    """
    size = {"square": (1024, 1024), "landscape": (1344, 768), "portrait": (768, 1344)}[orientation]
    job = await _submit(
        ctx,
        "image.generate",
        {
            "prompt": prompt,
            "model": "quality" if quality else "fast",
            "width": size[0],
            "height": size[1],
            "count": max(1, min(4, count)),
        },
    )
    return job if isinstance(job, str) else await _wait(ctx, job, "image")


async def create_speech(
    ctx: RunContext[ChatDeps], text: str, voice: str = "af_heart", speed: float = 1.0
) -> str:
    """Turn text into a spoken audio file (WAV).

    Args:
        text: What to say, up to 5000 characters.
        voice: Kokoro voice id, for example af_heart, af_bella, am_michael (American) or bf_emma, bm_george (British).
        speed: 0.5 to 2.0.
    """
    job = await _submit(ctx, "speech.tts", {"text": text[:5000], "voice": voice, "speed": speed})
    return job if isinstance(job, str) else await _wait(ctx, job, "audio")


async def create_video(
    ctx: RunContext[ChatDeps],
    prompt: str,
    seconds: float = 3.0,
    orientation: Literal["landscape", "portrait", "square"] = "landscape",
) -> str:
    """Start generating a short video clip (up to 5 seconds) from a text description. Takes several minutes;
    the clip appears under Files when it is ready.

    Args:
        prompt: What happens in the clip: subject, action, camera movement, style.
        seconds: Length, 0.5 to 5.
        orientation: landscape, portrait or square.
    """
    job = await _submit(
        ctx,
        "video.generate",
        {"prompt": prompt, "seconds": max(0.5, min(5.0, seconds)), "orientation": orientation},
    )
    return job if isinstance(job, str) else await _wait(ctx, job, "video", wait_s=5)


MEDIA_TOOLS = [create_image, create_speech, create_video]
