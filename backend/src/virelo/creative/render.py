# SPDX-License-Identifier: AGPL-3.0-or-later
"""The `video.render` job: timeline + preset + brand kit -> one MP4 (H.264/AAC) stored as an asset.

Steps: check the timeline, load the brand kit and every input file (same workspace only), copy the files
into a private scratch directory, probe them, build the render plan (`build_plan`, which also writes the
overlay PNGs and the cleaned subtitle file), run FFmpeg with limits while reporting progress, and store the
result with provenance that lists every input file and its role.
"""

from __future__ import annotations

import contextlib
import shutil
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from virelo.creative import brand as brand_mod
from virelo.creative import ffmpeg as ff
from virelo.creative import subtitles as subs
from virelo.creative.brand import BrandView, CaptionStyle
from virelo.creative.presets import PRESETS, QUALITY, Preset, PresetName, Quality
from virelo.creative.service import InputAsset, download, load_assets, load_brand
from virelo.creative.settings import CreativeSettings, get_creative_settings
from virelo.creative.timeline import IMAGE_DEFAULT_S, Timeline, problems
from virelo.jobs.base import JobContext, JobFailed

_EXT = {
    "video/mp4": "mp4",
    "video/webm": "webm",
    "video/quicktime": "mov",
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/webp": "webp",
    "image/gif": "gif",
    "audio/wav": "wav",
    "audio/mpeg": "mp3",
    "audio/ogg": "ogg",
    "audio/flac": "flac",
    "audio/mp4": "m4a",
}


class RenderIn(BaseModel):
    timeline: Timeline
    preset: PresetName = "landscape"
    quality: Quality = "standard"
    brand_kit_id: uuid.UUID | None = None
    project_id: uuid.UUID | None = None
    name: str = Field(default="video", max_length=120)
    trim_to_max: bool = False  # cut at the preset's limit instead of failing


@dataclass
class Media:
    """An input file copied into the scratch directory and probed."""

    name: str  # file name in the scratch directory
    asset: InputAsset
    probe: ff.Probe


@dataclass
class Built:
    plan: ff.RenderPlan
    notes: list[str] = field(default_factory=list)
    roles: list[dict[str, Any]] = field(default_factory=list)  # provenance: every input and its role
    main_start: float = 0.0
    main_end: float = 0.0
    total: float = 0.0


def _role(built: Built, m: Media, role: str) -> None:
    built.roles.append(
        {"asset_id": str(m.asset.id), "role": role, "name": m.asset.name, "sha256": m.asset.sha256}
    )


def _visual(m: Media, what: str) -> None:
    if m.asset.kind not in ("video", "image") or not m.probe.has_video:
        raise JobFailed(f"{what} must be a video or an image ('{m.asset.name}' is not).")
    if not (m.probe.width and m.probe.height):
        raise JobFailed(f"{what}: could not read the picture size of '{m.asset.name}'.")


def _segment(m: Media, plan: ff.RenderPlan, *, clip=None, role: str, fit: str, what: str) -> ff.Segment:
    _visual(m, what)
    p = m.probe
    still = m.asset.kind == "image" or p.is_still
    if still:
        dur = (clip.duration_s if clip and clip.duration_s else None) or IMAGE_DEFAULT_S
        src_in, audio = 0.0, False
    else:
        src_in = clip.in_s if clip else 0.0
        end = clip.out_s if clip and clip.out_s else p.duration
        if end is None:
            raise JobFailed(f"{what}: the length of '{m.asset.name}' could not be read.")
        if p.duration:
            end = min(end, p.duration)
        dur = end - src_in
        if clip and clip.duration_s:
            dur = min(dur, clip.duration_s)
        if dur < 0.1:
            raise JobFailed(f"{what}: the in point is at or past the end of '{m.asset.name}'.")
        audio = p.has_audio and not (clip.mute if clip else False)
    return ff.Segment(
        input=plan.add_input(m.name),
        still=still,
        src_in=src_in,
        duration=round(dur, 3),
        src_w=p.width or 1,
        src_h=p.height or 1,
        fit=(clip.fit if clip and clip.fit else fit),
        focus_x=clip.focus_x if clip else 0.5,
        focus_y=clip.focus_y if clip else 0.5,
        transition=clip.transition.type if clip else "cut",
        xfade=clip.transition.duration_s if clip else 0.0,
        audio=audio,
        volume=clip.volume if clip else 1.0,
        role=role,
    )


def build_plan(
    t: Timeline,
    preset: Preset,
    quality: str,
    media: dict[uuid.UUID, Media],
    work: Path,
    st: CreativeSettings,
    *,
    brand: BrandView | None = None,
    trim_to_max: bool = False,
    has_libass: bool = True,
) -> Built:
    """Resolve the timeline against probed inputs. Writes overlay PNGs and subtitles into `work`."""
    x264, crf = QUALITY[quality]
    plan = ff.RenderPlan(
        width=preset.width,
        height=preset.height,
        fps=t.fps,
        background=t.background,
        x264_preset=x264,
        crf=crf,
        threads=st.threads,
    )
    built = Built(plan)
    use = t.brand if brand else None

    def m_of(aid) -> Media:
        return media[uuid.UUID(str(aid))]

    # --- the video track: intro, clips, outro
    if use and use.intro and brand and brand.intro_asset_id:
        m = m_of(brand.intro_asset_id)
        plan.segments.append(_segment(m, plan, role="intro", fit=t.fit, what="The brand intro"))
        _role(built, m, "intro")
    for i, c in enumerate(t.clips, 1):
        m = m_of(c.asset_id)
        seg = _segment(m, plan, clip=c, role="clip", fit=t.fit, what=f"Clip {i}")
        if plan.segments and plan.segments[-1].role == "intro":
            seg.transition, seg.xfade = "cut", 0.0
        plan.segments.append(seg)
        _role(built, m, "clip")
    if use and use.outro and brand and brand.outro_asset_id:
        m = m_of(brand.outro_asset_id)
        plan.segments.append(_segment(m, plan, role="outro", fit=t.fit, what="The brand outro"))
        _role(built, m, "outro")
    built.notes += ff.clamp_transitions(plan.segments)

    starts = ff.segment_starts(plan.segments)
    mains = [i for i, s in enumerate(plan.segments) if s.role == "clip"]
    main_start = starts[mains[0]]
    main_end = starts[mains[-1]] + plan.segments[mains[-1]].duration
    total = ff.timeline_length(plan.segments)

    limit = st.max_output_seconds
    if preset.max_seconds:
        limit = min(limit, preset.max_seconds)
    if total > limit + 0.01:
        if not trim_to_max:
            raise JobFailed(
                f"The video is {total:.1f} s long, but {preset.label} allows at most {limit:g} s. "
                "Shorten it, or allow trimming to the limit."
            )
        built.notes.append(f"trimmed from {total:.1f} s to {limit:g} s ({preset.label} limit)")
        total = limit
        main_end = min(main_end, limit)
    plan.duration = round(total, 3)
    built.main_start, built.main_end, built.total = main_start, main_end, plan.duration

    # --- audio tracks (times relative to the main content)
    for i, a in enumerate(t.audio, 1):
        m = m_of(a.asset_id)
        if m.asset.kind not in ("audio", "video") or not m.probe.has_audio:
            raise JobFailed(f"Audio track {i}: '{m.asset.name}' has no sound.")
        at = main_start + a.start_s
        room = main_end - at
        if room <= 0.05:
            built.notes.append(f"audio track {i} starts after the end of the video and was left out")
            continue
        if a.loop:
            dur, loop = room, True
        else:
            end = a.out_s or m.probe.duration
            if end is None:
                raise JobFailed(f"Audio track {i}: the length of '{m.asset.name}' could not be read.")
            if m.probe.duration:
                end = min(end, m.probe.duration)
            dur, loop = min(end - a.in_s, room), False
        if dur <= 0.05:
            built.notes.append(f"audio track {i} is empty after trimming and was left out")
            continue
        plan.audio.append(
            ff.AudioPlacement(
                input=plan.add_input(m.name, loop=loop),
                role=a.role,
                at=round(at, 3),
                src_in=a.in_s,
                duration=round(dur, 3),
                volume=a.volume,
                fade_in=a.fade_in_s,
                fade_out=a.fade_out_s,
                duck=a.role == "music" and a.duck,
            )
        )
        _role(built, m, a.role)

    # --- fonts from the brand kit (Pillow overlays and libass captions)
    font_files: dict[str, Path] = {}
    if use and use.fonts and brand and brand.fonts:
        (work / "fonts").mkdir(exist_ok=True)
        for k, f in enumerate(brand.fonts):
            m = media.get(uuid.UUID(f.asset_id))
            if m is None:
                continue
            target = work / "fonts" / f"f{k}.{f.format}"
            shutil.copyfile(work / m.name, target)
            font_files.setdefault(f.role, target)
            _role(built, m, f"font:{f.role}")

    def font_path(role: str) -> Path | None:
        ref = brand.font_for(role) if brand and use and use.fonts else None
        return font_files.get(ref.role) if ref and ref.role in font_files else st.font

    # --- text overlays, rendered by Pillow
    text_default = brand.color("text", "#FFFFFF") if brand else "#FFFFFF"
    box_default = brand.color("primary", "#000000") if brand else "#000000"
    for k, o in enumerate(t.overlays):
        start, end = main_start + o.start_s, min(main_start + o.end_s, main_end)
        if start >= main_end:
            built.notes.append(f"text overlay {k + 1} starts after the end of the video and was left out")
            continue
        png = brand_mod.render_text_frame(
            preset.width,
            preset.height,
            o.text,
            position=o.position,
            size=o.size,
            color=o.color or text_default,
            background=(o.background_color or box_default) if o.background else None,
            font_path=font_path(o.font),
        )
        name = f"ov{k:02d}.png"
        (work / name).write_bytes(png)
        plan.overlays.append(ff.OverlayPlacement(plan.add_input(name), round(start, 3), round(end, 3)))

    # --- watermark (the brand logo over the main content)
    if use and use.watermark and brand and brand.style.watermark.enabled:
        wm = brand.style.watermark
        light, dark = brand.logo_light_asset_id, brand.logo_dark_asset_id
        pick = (dark or light) if wm.variant == "dark" else (light or dark)
        if pick:
            m = m_of(pick)
            try:
                png = brand_mod.render_watermark_frame(
                    preset.width, preset.height, (work / m.name).read_bytes(), wm
                )
            except ValueError as e:
                raise JobFailed(f"The brand logo: {e}") from e
            (work / "wm.png").write_bytes(png)
            plan.overlays.append(
                ff.OverlayPlacement(plan.add_input("wm.png"), round(main_start, 3), round(main_end, 3))
            )
            _role(built, m, "watermark")

    # --- captions
    if t.captions:
        m = m_of(t.captions.asset_id)
        if m.asset.kind not in ("document", "file"):
            raise JobFailed(f"Captions: '{m.asset.name}' is not a subtitle file (.srt or .vtt).")
        try:
            cues = subs.parse((work / m.name).read_bytes())
        except subs.SubtitleError as e:
            raise JobFailed(f"Captions: {e}") from e
        cues = subs.shift(cues, main_start + t.captions.offset_s, until=main_end)
        if not cues:
            built.notes.append("no caption falls inside the video; captions were left out")
        else:
            (work / "subs.srt").write_text(subs.to_srt(cues), encoding="utf-8")
            if t.captions.mode == "burn":
                if not has_libass:
                    raise JobFailed(
                        "This FFmpeg build cannot burn in subtitles (no libass); use soft subtitles."
                    )
                style = brand.style.caption_style if brand and use and use.caption_style else CaptionStyle()
                ref = brand.font_for(style.font) if brand and use and use.fonts else None
                plan.subtitles = ff.SubtitlePlan(
                    name="subs.srt",
                    mode="burn",
                    force_style=brand_mod.caption_force_style(style, ref.family if ref else None),
                    fonts_dir="fonts" if font_files else None,
                    language=t.captions.language,
                )
            else:
                plan.subtitles = ff.SubtitlePlan(
                    name="subs.srt",
                    mode="soft",
                    language=t.captions.language,
                    input=plan.add_input("subs.srt"),
                )
        _role(built, m, f"captions:{t.captions.mode}")
    return built


# ---------------------------------------------------------------------------- the job

_filters: dict[str, bool] = {}


async def has_filter(ffmpeg_bin: str, name: str) -> bool:
    key = f"{ffmpeg_bin}:{name}"
    if key not in _filters:
        import asyncio

        try:
            proc = await asyncio.create_subprocess_exec(
                ffmpeg_bin,
                "-hide_banner",
                "-filters",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            out, _ = await asyncio.wait_for(proc.communicate(), 15)
            _filters[key] = any(
                ln.split()[1:2] == [name] for ln in out.decode("utf-8", "replace").splitlines() if ln.strip()
            )
        except (OSError, TimeoutError):
            _filters[key] = False
    return _filters[key]


def media_ids(t: Timeline, brand: BrandView | None) -> list[uuid.UUID]:
    ids: list[uuid.UUID] = []

    def add(x) -> None:
        if x:
            u = uuid.UUID(str(x))
            if u not in ids:
                ids.append(u)

    use = t.brand
    if brand:
        if use.intro:
            add(brand.intro_asset_id)
        if use.outro:
            add(brand.outro_asset_id)
        if use.watermark and brand.style.watermark.enabled:
            add(brand.logo_light_asset_id)
            add(brand.logo_dark_asset_id)
        if use.fonts:
            for f in brand.fonts:
                add(f.asset_id)
    for c in t.clips:
        add(c.asset_id)
    for a in t.audio:
        add(a.asset_id)
    if t.captions:
        add(t.captions.asset_id)
    return ids


async def render(ctx: JobContext, inp: RenderIn) -> dict[str, Any]:
    st = get_creative_settings()
    # Problems the user can fix come first, before anything about this worker.
    issues = problems(inp.timeline)
    if issues:
        raise JobFailed(" ".join(issues))
    ffmpeg_bin, ffprobe_bin = st.ffmpeg_path(), st.ffprobe_path()
    if not ffmpeg_bin or not ffprobe_bin:
        raise JobFailed("FFmpeg is not installed on this worker.")
    preset = PRESETS[inp.preset]
    brand = await load_brand(ctx.workspace_id, inp.brand_kit_id) if inp.brand_kit_id else None
    ids = media_ids(inp.timeline, brand)
    assets = await load_assets(ctx.workspace_id, ids)
    font_ids = {uuid.UUID(f.asset_id) for f in brand.fonts} if brand else set()
    if sum(a.size_bytes for a in assets.values()) > st.max_total_input_bytes:
        raise JobFailed(
            f"The files in this video add up to more than {st.max_total_input_bytes // 1024**3} GB."
        )
    await ctx.progress(0.01, "copying files")

    if st.work_dir:
        st.work_dir.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="virelo-render-", dir=str(st.work_dir) if st.work_dir else None))
    try:
        media: dict[uuid.UUID, Media] = {}
        for n, (aid, a) in enumerate(assets.items()):
            name = f"in{n:02d}.{_EXT.get(a.mime, 'bin')}"
            await download(a, work / name, st.max_input_bytes)
            ctx.heartbeat(f"copied {n + 1} of {len(assets)}")
            if aid in font_ids or a.kind in ("document", "file"):
                probe = ff.Probe(format="", duration=None)  # fonts and subtitles are not media
            else:
                try:
                    probe = await ff.probe(ffprobe_bin, work, name, st.probe_timeout_s)
                except ff.FFmpegError as e:
                    raise JobFailed(f"'{a.name}': {e}") from e
            media[aid] = Media(name, a, probe)
        await ctx.progress(0.08, "preparing")

        built = build_plan(
            inp.timeline,
            preset,
            inp.quality,
            media,
            work,
            st,
            brand=brand,
            trim_to_max=inp.trim_to_max,
            has_libass=await has_filter(ffmpeg_bin, "subtitles"),
        )
        argv = ff.build_argv(built.plan, ffmpeg_bin)
        total = max(0.1, built.total)

        async def on_progress(sec: float) -> None:
            await ctx.progress(
                0.1 + 0.85 * min(1.0, sec / total), f"rendering {min(sec, total):.0f} of {total:.0f} s"
            )

        started = time.monotonic()
        try:
            await ff.run(
                argv,
                work,
                timeout=st.render_timeout_s,
                cpu_s=int(st.render_timeout_s * max(1, st.threads)) + 60,
                max_file_bytes=st.max_output_bytes,
                max_memory_bytes=st.max_memory_bytes,
                on_progress=on_progress,
            )
        except ff.FFmpegError as e:
            raise JobFailed(str(e)) from e
        render_s = time.monotonic() - started
        out = work / built.plan.output
        if not out.is_file() or out.stat().st_size == 0:
            raise JobFailed("FFmpeg produced no output.")
        await ctx.progress(0.97, "saving")
        version = await ff.version(ffmpeg_bin)
        asset_id = await store_output(ctx, inp, preset, built, out, version, render_s)
    finally:
        with contextlib.suppress(OSError):
            shutil.rmtree(work)
    return {
        "asset_ids": [str(asset_id)],
        "preset": preset.key,
        "width": preset.width,
        "height": preset.height,
        "duration_s": built.total,
        "notes": built.notes,
        "project_id": str(inp.project_id) if inp.project_id else None,
    }


async def store_output(
    ctx: JobContext, inp: RenderIn, preset: Preset, built: Built, out: Path, version: str, render_s: float
) -> uuid.UUID:
    from virelo.db import db_session
    from virelo.db.models import Asset
    from virelo.services import storage
    from virelo.services.assets import emit_asset_created, record_usage, storage_key
    from virelo.services.files import safe_name

    aid = uuid.uuid4()
    stem = "".join(ch if ch.isalnum() or ch in "-_ " else " " for ch in inp.name).split()
    name = safe_name(f"{'-'.join(stem)[:80] or 'video'}-{preset.key}.mp4")
    key = storage_key(ctx.workspace_id, aid, name)
    digest, size = await storage.put_file(key, str(out), "video/mp4")
    first_clip = next((r["asset_id"] for r in built.roles if r["role"] == "clip"), None)
    provenance = {
        "generator": "ffmpeg",
        "job_kind": "video.render",
        "ffmpeg": version,
        "preset": preset.key,
        "quality": inp.quality,
        "encoder": {
            "video": "libx264",
            "x264_preset": built.plan.x264_preset,
            "crf": built.plan.crf,
            "audio": "aac 192k",
        },
        "inputs": built.roles,
        "brand_kit_id": str(inp.brand_kit_id) if inp.brand_kit_id else None,
        "project_id": str(inp.project_id) if inp.project_id else None,
        "timeline": inp.timeline.model_dump(mode="json"),
        "notes": built.notes,
        "render_seconds": round(render_s, 2),
    }
    async with db_session(is_admin=True) as s:
        a = Asset(
            id=aid,
            workspace_id=ctx.workspace_id,
            created_by=ctx.user_id,
            kind="video",
            name=name,
            mime="video/mp4",
            size_bytes=size,
            sha256=digest,
            storage_key=key,
            source="generated",
            provenance=provenance,
            meta={
                "duration_s": built.total,
                "width": preset.width,
                "height": preset.height,
                "preset": preset.key,
            },
            parent_id=uuid.UUID(first_clip) if first_clip else None,
            job_id=ctx.job_id,
        )
        s.add(a)
        await s.flush()
        emit_asset_created(s, a)
        await record_usage(
            s,
            workspace_id=ctx.workspace_id,
            user_id=ctx.user_id,
            kind="render_seconds",
            quantity=built.total,
            unit="seconds",
            model="ffmpeg",
            job_id=ctx.job_id,
        )
    return aid
