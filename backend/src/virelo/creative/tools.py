# SPDX-License-Identifier: AGPL-3.0-or-later
"""Agent tool: `create_video_edit` builds a video project from existing files and starts rendering it.

It acts as the user who started the run: viewers are refused, every file must be visible to the user in the
run's workspace (row-level security), local quotas apply through the job system. If no brand kit is named,
the workspace's default kit is used, so an agent picks the brand of the workspace it works in and never
another workspace's. Register it in agents/registry.py with:

    ToolInfo("create_video_edit", "Video editor", "Edit existing clips, images, voice-overs, music and
             subtitles into a finished MP4 (FFmpeg, on this server).", "low", "media", create_video_edit)
"""

from __future__ import annotations

import uuid
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field, ValidationError
from pydantic_ai import RunContext
from sqlalchemy import select

from virelo.agents.deps import ChatDeps
from virelo.creative import timeline as tl
from virelo.creative.presets import PresetName
from virelo.creative.render import RenderIn


class EditClip(BaseModel):
    asset_id: str = Field(description="Id of a video or image file in the workspace")
    start_s: float = Field(default=0.0, ge=0, description="Video: where to start in the source")
    end_s: float | None = Field(
        default=None, description="Video: where to stop in the source (default: its end)"
    )
    seconds: float | None = Field(default=None, description="Images: how long to show it (default 4)")
    crossfade: bool = Field(default=False, description="Crossfade from the previous clip instead of a cut")


class EditText(BaseModel):
    text: str = Field(max_length=300)
    start_s: float = 0.0
    end_s: float = 3.0
    position: Literal["top", "center", "bottom"] = "bottom"


class VideoEditSpec(BaseModel):
    title: str = Field(default="Video", max_length=120)
    clips: list[EditClip] = Field(min_length=1, max_length=30)
    voiceover_asset_id: str | None = Field(default=None, description="Audio file to play over the video")
    music_asset_id: str | None = Field(
        default=None, description="Music bed; it loops and ducks under the voice"
    )
    subtitles_asset_id: str | None = Field(
        default=None, description=".srt or .vtt file, e.g. from a transcript"
    )
    burn_subtitles: bool = Field(
        default=True, description="Burn captions into the picture (else a subtitle track)"
    )
    texts: list[EditText] = Field(default_factory=list, max_length=10)
    presets: list[PresetName] = Field(
        default_factory=lambda: ["landscape"],
        max_length=3,
        description="Export formats, e.g. landscape, vertical, square, portrait, youtube_shorts, instagram_reels",
    )
    brand_kit_id: str | None = Field(
        default=None, description="Brand kit id; default: the workspace's default kit"
    )


def spec_to_timeline(spec: VideoEditSpec) -> tl.Timeline:
    return tl.Timeline.model_validate(
        {
            "clips": [
                {
                    "asset_id": c.asset_id,
                    "in_s": c.start_s,
                    "out_s": c.end_s,
                    "duration_s": c.seconds,
                    "transition": {"type": "crossfade" if c.crossfade else "cut", "duration_s": 0.5},
                }
                for c in spec.clips
            ],
            "audio": (
                [{"asset_id": spec.voiceover_asset_id, "role": "voiceover"}]
                if spec.voiceover_asset_id
                else []
            )
            + (
                [
                    {
                        "asset_id": spec.music_asset_id,
                        "role": "music",
                        "loop": True,
                        "volume": 0.5,
                        "fade_out_s": 1.5,
                    }
                ]
                if spec.music_asset_id
                else []
            ),
            "overlays": [t.model_dump() for t in spec.texts],
            "captions": (
                {"asset_id": spec.subtitles_asset_id, "mode": "burn" if spec.burn_subtitles else "soft"}
                if spec.subtitles_asset_id
                else None
            ),
        }
    )


async def create_video_edit(ctx: RunContext[ChatDeps], spec: VideoEditSpec) -> str:
    """Edit existing workspace files into a finished video (MP4) and start rendering it on this server.

    Use file ids from the workspace (for example from earlier create_image, create_video or create_speech
    results). Rendering takes a while; the video appears under Files and in the Video editor when it is done.
    """
    from virelo.api.routers.creative import _check_timeline
    from virelo.api.routers.workspaces import WRITERS, my_role
    from virelo.db import db_session
    from virelo.db.models import User
    from virelo.db.models_creative import BrandKit, VideoProject
    from virelo.jobs.service import create_job

    uid, ws = uuid.UUID(ctx.deps.user_id), uuid.UUID(ctx.deps.workspace_id)
    try:
        timeline = spec_to_timeline(spec)
    except ValidationError as e:
        return f"The video spec is invalid: {e.errors()[0].get('msg', 'invalid value')}"
    async with db_session(uid) as s:
        try:
            if await my_role(s, ws, uid) not in WRITERS:
                return "The user is a viewer in this workspace and cannot create videos."
            await _check_timeline(s, ws, timeline)
        except HTTPException as e:
            return f"Cannot edit this video: {e.detail}"
        kit_id = None
        if spec.brand_kit_id:
            try:
                k = await s.get(BrandKit, uuid.UUID(spec.brand_kit_id))
            except ValueError:
                k = None
            if k is None or k.workspace_id != ws:
                return "That brand kit does not exist in this workspace."
            kit_id = k.id
        else:
            kit_id = await s.scalar(
                select(BrandKit.id).where(BrandKit.workspace_id == ws, BrandKit.is_default.is_(True))
            )
        project = VideoProject(
            id=uuid.uuid4(),
            workspace_id=ws,
            name=spec.title.strip() or "Video",
            timeline=timeline.model_dump(mode="json"),
            preset=spec.presets[0] if spec.presets else "landscape",
            brand_kit_id=kit_id,
            template_ref="agent",
            revision=1,
            created_by=uid,
        )
        s.add(project)
        user = await s.get(User, uid)
        s.expunge(user)
    jobs = []
    for preset in dict.fromkeys(spec.presets or ["landscape"]):
        payload = RenderIn(
            timeline=timeline, preset=preset, brand_kit_id=kit_id, project_id=project.id, name=project.name
        ).model_dump(mode="json")
        try:
            jobs.append(await create_job(user, ws, "video.render", payload, 3))
        except HTTPException as e:
            return f"The project was saved, but rendering could not start: {e.detail}"
    link = f"/w/{ws}/studio/video/{project.id}"
    return (
        f"Started rendering '{project.name}' in {len(jobs)} format(s) "
        f"({', '.join(dict.fromkeys(spec.presets))}; jobs {', '.join(str(j.id) for j in jobs)}). "
        f"It will appear under Files when done; the project can be edited at {link}. "
        "Tell the user it is rendering rather than waiting."
    )


CREATIVE_TOOLS = [create_video_edit]
