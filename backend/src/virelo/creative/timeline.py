# SPDX-License-Identifier: AGPL-3.0-or-later
"""The timeline: what a video project is made of, and how it is validated.

A timeline has one video track (an ordered list of video and image clips with in/out points, durations and
the transition into each clip), any number of audio tracks (voice-over, music with ducking, sound effects),
text overlays and optional captions from a subtitle file. Times are in seconds. Audio, overlay and caption
times are relative to the start of the main content (a brand intro, if any, comes before it).

Clips, audio tracks and captions point at workspace assets, or, in a template, at a named placeholder that
is filled in when a project is created from it. Overlay text may contain `{{variables}}` filled the same way.
"""

from __future__ import annotations

import re
import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MAX_CLIPS = 60
MAX_AUDIO = 8
MAX_OVERLAYS = 30
MAX_SOURCE_S = 6 * 3600.0
IMAGE_DEFAULT_S = 4.0

SLUG = r"^[a-z][a-z0-9_]{0,39}$"
ITEM_ID = r"^[A-Za-z0-9_-]{1,40}$"
HEX = r"^#[0-9a-fA-F]{6}$"
VAR_RE = re.compile(r"\{\{\s*([a-z][a-z0-9_]{0,39})\s*\}\}")

Fit = Literal["crop", "pad", "smart"]
Position = Literal["top", "center", "bottom", "top-left", "top-right", "bottom-left", "bottom-right"]


def _new_id() -> str:
    return uuid.uuid4().hex[:10]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Source(_Strict):
    """Something that points at an asset, or at a template placeholder."""

    asset_id: uuid.UUID | None = None
    placeholder: str | None = Field(default=None, pattern=SLUG)
    label: str = Field(default="", max_length=200)

    @model_validator(mode="after")
    def _one_source(self):
        if self.asset_id is None and self.placeholder is None:
            raise ValueError("choose a file (asset_id) or name a placeholder")
        if self.asset_id is not None and self.placeholder is not None:
            self.placeholder = None  # a filled placeholder
        return self


class Transition(_Strict):
    type: Literal["cut", "crossfade"] = "cut"
    duration_s: float = Field(default=0.5, ge=0.1, le=3.0)


class Clip(_Source):
    id: str = Field(default_factory=_new_id, pattern=ITEM_ID)
    # Where to start and stop in the source (video). `out_s` empty: to the end of the source.
    in_s: float = Field(default=0.0, ge=0, le=MAX_SOURCE_S)
    out_s: float | None = Field(default=None, gt=0, le=MAX_SOURCE_S)
    # Images: how long to show them (default 4 s). Video: an optional cap on the clip's length.
    duration_s: float | None = Field(default=None, ge=0.2, le=600)
    transition: Transition = Field(default_factory=Transition)  # into this clip from the previous one
    fit: Fit | None = None  # None: the timeline's setting
    # Where to keep the picture when cropping (0 = left/top, 1 = right/bottom).
    focus_x: float = Field(default=0.5, ge=0, le=1)
    focus_y: float = Field(default=0.5, ge=0, le=1)
    volume: float = Field(default=1.0, ge=0, le=2)
    mute: bool = False

    @model_validator(mode="after")
    def _range(self):
        if self.out_s is not None and self.out_s <= self.in_s + 0.05:
            raise ValueError("the clip's out point must be after its in point")
        return self


class AudioTrack(_Source):
    id: str = Field(default_factory=_new_id, pattern=ITEM_ID)
    role: Literal["voiceover", "music", "sfx"] = "voiceover"
    start_s: float = Field(default=0.0, ge=0, le=MAX_SOURCE_S)  # position on the timeline
    in_s: float = Field(default=0.0, ge=0, le=MAX_SOURCE_S)
    out_s: float | None = Field(default=None, gt=0, le=MAX_SOURCE_S)
    volume: float = Field(default=1.0, ge=0, le=2)
    fade_in_s: float = Field(default=0.0, ge=0, le=10)
    fade_out_s: float = Field(default=0.0, ge=0, le=10)
    loop: bool = False  # repeat until the end of the video (music beds)
    duck: bool = True  # music only: lower it while a voice-over plays

    @model_validator(mode="after")
    def _range(self):
        if self.out_s is not None and self.out_s <= self.in_s + 0.05:
            raise ValueError("the audio track's out point must be after its in point")
        return self


class TextOverlay(_Strict):
    id: str = Field(default_factory=_new_id, pattern=ITEM_ID)
    text: str = Field(min_length=1, max_length=300)
    start_s: float = Field(default=0.0, ge=0, le=MAX_SOURCE_S)
    end_s: float = Field(default=3.0, gt=0, le=MAX_SOURCE_S)
    position: Position = "bottom"
    size: Literal["s", "m", "l", "xl"] = "m"
    color: str | None = Field(default=None, pattern=HEX)  # None: the brand's text colour, else white
    background: bool = False  # a box behind the text
    background_color: str | None = Field(default=None, pattern=HEX)
    font: Literal["heading", "body"] = "heading"

    @field_validator("text")
    @classmethod
    def _printable(cls, v: str) -> str:
        v = "".join(ch for ch in v if ch == "\n" or ch >= " ").strip()
        if not v:
            raise ValueError("text is empty")
        return v

    @model_validator(mode="after")
    def _range(self):
        if self.end_s <= self.start_s:
            raise ValueError("an overlay must end after it starts")
        return self


class Captions(_Source):
    mode: Literal["burn", "soft"] = "burn"  # burned into the picture, or a selectable subtitle track
    offset_s: float = Field(default=0.0, ge=-600, le=600)
    language: str = Field(default="und", pattern=r"^[a-z]{2,3}$")


class BrandUse(_Strict):
    """Which parts of the project's brand kit a render applies."""

    watermark: bool = True
    intro: bool = True
    outro: bool = True
    caption_style: bool = True
    fonts: bool = True


class Timeline(_Strict):
    version: Literal[1] = 1
    clips: list[Clip] = Field(default_factory=list, max_length=MAX_CLIPS)
    audio: list[AudioTrack] = Field(default_factory=list, max_length=MAX_AUDIO)
    overlays: list[TextOverlay] = Field(default_factory=list, max_length=MAX_OVERLAYS)
    captions: Captions | None = None
    fps: Literal[24, 25, 30] = 30
    fit: Fit = "smart"
    background: str = Field(default="#000000", pattern=HEX)
    brand: BrandUse = Field(default_factory=BrandUse)

    @model_validator(mode="after")
    def _unique_ids(self):
        ids = [c.id for c in self.clips] + [a.id for a in self.audio] + [o.id for o in self.overlays]
        if len(ids) != len(set(ids)):
            raise ValueError("timeline items need unique ids")
        return self


# ---------------------------------------------------------------------------- inspection


def asset_ids(t: Timeline) -> list[uuid.UUID]:
    """Every asset the timeline uses, in order, without duplicates."""
    out: list[uuid.UUID] = []
    for src in [*t.clips, *t.audio, *([t.captions] if t.captions else [])]:
        if src.asset_id and src.asset_id not in out:
            out.append(src.asset_id)
    return out


def placeholders(t: Timeline) -> dict[str, str]:
    """Unfilled asset placeholders: name -> what they expect (video, image, audio, subtitles)."""
    out: dict[str, str] = {}
    for c in t.clips:
        if c.asset_id is None and c.placeholder:
            out.setdefault(c.placeholder, "video or image")
    for a in t.audio:
        if a.asset_id is None and a.placeholder:
            out.setdefault(a.placeholder, "audio")
    if t.captions and t.captions.asset_id is None and t.captions.placeholder:
        out.setdefault(t.captions.placeholder, "subtitles (.srt or .vtt)")
    return out


def text_variables(t: Timeline) -> list[str]:
    seen: list[str] = []
    for o in t.overlays:
        for name in VAR_RE.findall(o.text):
            if name not in seen:
                seen.append(name)
    return seen


def problems(t: Timeline) -> list[str]:
    """What stops this timeline from rendering (structure only; durations need the files, see render)."""
    out = []
    if not t.clips:
        out.append("Add at least one video or image clip.")
    ph = placeholders(t)
    if ph:
        out.append("Fill in: " + ", ".join(f"{k} ({v})" for k, v in ph.items()) + ".")
    vars_ = text_variables(t)
    if vars_:
        out.append("Replace the text placeholders: " + ", ".join("{{" + v + "}}" for v in vars_) + ".")
    return out


def fill(t: Timeline, assets: dict[str, uuid.UUID], texts: dict[str, str]) -> Timeline:
    """Fill a template's placeholders. Unknown names are ignored; unfilled ones stay as placeholders."""
    data: dict[str, Any] = t.model_dump(mode="json")
    for item in [*data["clips"], *data["audio"], *([data["captions"]] if data["captions"] else [])]:
        name = item.get("placeholder")
        if name and name in assets:
            item["asset_id"] = str(assets[name])
            item["placeholder"] = None

    def sub(m: re.Match) -> str:
        v = texts.get(m.group(1))
        return v if v is not None else m.group(0)

    for o in data["overlays"]:
        o["text"] = VAR_RE.sub(sub, o["text"])[:300]
    return Timeline.model_validate(data)
