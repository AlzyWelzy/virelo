# SPDX-License-Identifier: AGPL-3.0-or-later
"""Image, video and speech generation jobs on the media GPU.

Each job reads its inputs from object storage, runs one ComfyUI template or one speech call, and stores
every output as a new asset with full provenance (model files, template, parameters, seed, timings) and
lineage (`parent_id` = the input asset for edits, upscales, image-to-video and transcripts).
ComfyUI runs one job at a time, which is why these kinds live on the `gpu1-media` queue (concurrency 1);
speech has its own queue.
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import select
from temporalio.exceptions import ApplicationError

from virelo.db import db_session
from virelo.db.models import Asset
from virelo.jobs.base import JobContext, JobFailed, job_kind
from virelo.media.comfy import ComfyClient, ComfyResult
from virelo.media.errors import MediaError
from virelo.media.speech import SpeechClient, Transcript, to_srt, to_vtt
from virelo.services import storage
from virelo.services.assets import create_asset, record_usage

MAX_INPUT_IMAGE = 30 * 1024**2
MAX_INPUT_AUDIO = 100 * 1024**2  # the speech service refuses larger uploads
# The upscaler always runs its 4x model first: a 2048x2048 input is already 67 megapixels in GPU memory and
# in ComfyUI's RAM. Larger inputs could exhaust the media GPU that every user shares.
MAX_UPSCALE_PIXELS = 2048 * 2048


# ---------------------------------------------------------------------------- helpers


async def _input_asset(
    ctx: JobContext, asset_id: uuid.UUID, kinds: tuple[str, ...], limit: int
) -> tuple[Asset, bytes]:
    """Load an input asset. Jobs run with an administrative session, so the workspace check is explicit."""
    async with db_session(is_admin=True) as s:
        a = await s.get(Asset, asset_id)
        if a is None or a.workspace_id != ctx.workspace_id:
            raise JobFailed("The input file does not exist in this workspace.")
        if a.kind not in kinds:
            raise JobFailed(f"The input file must be {' or '.join(kinds)} (got {a.kind}).")
        if a.size_bytes > limit:
            raise JobFailed(f"The input file is larger than {limit // 1024**2} MB.")
        key = a.storage_key
        s.expunge(a)
    data = await storage.get_bytes(key, max_bytes=limit + 1)  # never more than the limit in memory
    if len(data) > limit:
        raise JobFailed(f"The input file is larger than {limit // 1024**2} MB.")
    return a, data


def _image_size(data: bytes) -> tuple[int, int]:
    """Width and height from the image header (nothing is decoded); a file that is not a readable image
    fails the job with a clear reason instead of an error deep inside ComfyUI."""
    import io
    import warnings

    from PIL import Image

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as im:
                return im.size
    except Exception:
        raise JobFailed("The input file could not be read as an image (PNG, JPEG or WebP).") from None


def _media_error(e: MediaError) -> Exception:
    if e.retryable:
        return e  # Temporal retries the activity
    return ApplicationError(str(e), non_retryable=True)


def _stem(text: str, fallback: str) -> str:
    words = "".join(ch if ch.isalnum() or ch in " -_" else " " for ch in text).split()
    return ("-".join(words[:6]) or fallback)[:60]


async def _stored(ctx: JobContext, slot: int) -> dict[str, Any] | None:
    """What an earlier attempt of this job already stored for this output slot (None: nothing).

    A job attempt can fail after some outputs were saved (the third of four images, a lost worker after the
    save): the retry reuses them instead of generating and storing them again."""
    async with db_session(is_admin=True) as s:
        rows = (
            await s.scalars(
                select(Asset)
                .where(Asset.job_id == ctx.job_id, Asset.provenance["job_slot"].astext == str(slot))
                .order_by(Asset.name)
            )
        ).all()
    if not rows:
        return None
    p = rows[0].provenance or {}
    return {
        "asset_ids": [str(a.id) for a in rows],
        "seed": p.get("seed"),
        "models": p.get("models") or [],
        "timings": p.get("timings") or {},
    }


async def _job_files(ctx: JobContext) -> list[dict[str, Any]]:
    """The files an earlier attempt of this job stored. Speech jobs store all their outputs and the usage in
    one transaction, so any file means the work is done: a retry after a lost worker returns these instead of
    generating, storing and counting them again."""
    async with db_session(is_admin=True) as s:
        rows = (await s.scalars(select(Asset).where(Asset.job_id == ctx.job_id).order_by(Asset.name))).all()
        return [
            {
                "id": str(a.id),
                "name": a.name,
                "meta": dict(a.meta or {}),
                "provenance": dict(a.provenance or {}),
                "storage_key": a.storage_key,
            }
            for a in rows
        ]


async def _store_comfy(
    ctx: JobContext,
    result: ComfyResult,
    *,
    kind: str,
    name: str,
    parent: Asset | None,
    usage_kind: str,
    quantity: float,
    unit: str,
    slot: int = 0,
) -> dict[str, Any]:
    """Store every output and the usage in one transaction, tagged with the job's output slot (see `_stored`)."""
    provenance = {
        "generator": "comfyui",
        "job_kind": kind,
        "template": result.workflow,
        "models": result.models,
        "params": {k: v for k, v in result.params.items() if not isinstance(v, bytes | bytearray)},
        "seed": result.seed,
        "timings": result.timings,
        "source_asset": str(parent.id) if parent else None,
        "job_slot": slot,
    }
    ids = []
    async with db_session(is_admin=True) as s:
        for i, out in enumerate(result.outputs):
            ext = out.filename.rsplit(".", 1)[-1] if "." in out.filename else "bin"
            suffix = f"-{i + 1}" if len(result.outputs) > 1 else ""
            a = await create_asset(
                s,
                workspace_id=ctx.workspace_id,
                created_by=ctx.user_id,
                data=out.data,
                name=f"{name}{suffix}.{ext}",
                source="generated",
                provenance=provenance,
                parent_id=parent.id if parent else None,
                job_id=ctx.job_id,
                mime=out.content_type or None,
            )
            ids.append(str(a.id))
        gpu_s = float(result.timings.get("execution_s") or result.timings.get("total_s") or 0.0)
        await record_usage(
            s,
            workspace_id=ctx.workspace_id,
            user_id=ctx.user_id,
            kind=usage_kind,
            quantity=quantity,
            unit=unit,
            gpu_seconds=gpu_s,
            model=",".join(result.models)[:200],
            job_id=ctx.job_id,
        )
    if not ids:
        raise JobFailed("The model produced no output.")
    return {"asset_ids": ids, "seed": result.seed, "models": result.models, "timings": result.timings}


async def _comfy(ctx: JobContext, template: str, params: dict[str, Any]) -> ComfyResult:
    try:
        async with ComfyClient() as c:
            return await c.run(template, params, heartbeat=lambda d: ctx.heartbeat(str(d.get("state", ""))))
    except MediaError as e:
        raise _media_error(e) from e


# ---------------------------------------------------------------------------- images

ImageModel = Literal["fast", "quality"]


class ImageGenerateIn(BaseModel):
    prompt: str = Field(min_length=1, max_length=4000)
    model: ImageModel = "fast"  # fast: FLUX.1-schnell; quality: Qwen-Image (best for text in images)
    negative: str = Field(default="", max_length=2000)
    width: int = Field(default=1024, ge=256, le=2048)
    height: int = Field(default=1024, ge=256, le=2048)
    seed: int | None = Field(default=None, ge=0, le=2**32 - 1)
    count: int = Field(default=1, ge=1, le=4)
    # A brand kit of this workspace: its visual style and palette are added to the prompt, and its logo is
    # put on every image (post-processing step, Pillow) unless brand_logo is false.
    brand_kit_id: uuid.UUID | None = None
    brand_logo: bool = True

    @field_validator("width", "height")
    @classmethod
    def _multiple_of_16(cls, v: int) -> int:
        # Both image models work in 16-pixel blocks (their templates refuse anything else): round down.
        return v - v % 16


@job_kind(
    "image.generate",
    queue="gpu1-media",
    input_model=ImageGenerateIn,
    timeout_s=1800,
    about="Generate images from a text prompt (FLUX.1-schnell or Qwen-Image)",
    quota="images_per_day",
    cost=lambda i: float(i.count),
)
async def image_generate(ctx: JobContext, inp: ImageGenerateIn) -> dict:
    template = "flux_schnell_t2i" if inp.model == "fast" else "qwen_image_t2i"
    w, h = inp.width, inp.height
    if inp.model == "quality":
        w, h = max(512, min(w, 1664)), max(512, min(h, 1664))
    outs: list[str] = []
    seeds: list[int | None] = []
    branding = None
    if inp.brand_kit_id:
        from virelo.creative.service import image_branding

        branding = await image_branding(ctx.workspace_id, inp.brand_kit_id, inp.brand_logo)
    for i in range(inp.count):
        done = await _stored(ctx, i)
        if done:  # stored by an earlier attempt of this job
            outs += done["asset_ids"]
            seeds.append(done["seed"])
            continue
        prompt = branding.prompt(inp.prompt) if branding else inp.prompt
        params: dict[str, Any] = {"prompt": prompt, "width": w, "height": h}
        if inp.model == "quality" and inp.negative:
            params["negative"] = inp.negative
        if inp.seed is not None:
            params["seed"] = inp.seed + i
        await ctx.progress(i / inp.count, f"image {i + 1} of {inp.count}")
        res = await _comfy(ctx, template, params)
        if branding:
            res.params["brand_kit_id"] = branding.brand.id
            if inp.brand_logo and (branding.light or branding.dark):
                res.outputs = [
                    replace(
                        o,
                        data=branding.stamp(o.data),
                        content_type="image/png",
                        filename=o.filename.rsplit(".", 1)[0] + ".png",
                    )
                    for o in res.outputs
                ]
                res.params["brand_logo"] = True
        stored = await _store_comfy(
            ctx,
            res,
            kind="image.generate",
            name=_stem(inp.prompt, "image"),
            parent=None,
            usage_kind="images",
            quantity=1,
            unit="images",
            slot=i,
        )
        outs += stored["asset_ids"]
        seeds.append(stored["seed"])
    return {"asset_ids": outs, "seeds": seeds, "model": inp.model}


class ImageEditIn(BaseModel):
    image_asset_id: uuid.UUID
    prompt: str = Field(min_length=1, max_length=4000)
    megapixels: float = Field(default=1.0, ge=0.25, le=2.0)
    seed: int | None = Field(default=None, ge=0, le=2**32 - 1)


@job_kind(
    "image.edit",
    queue="gpu1-media",
    input_model=ImageEditIn,
    timeout_s=1800,
    about="Edit an image with an instruction (FLUX.2 klein)",
    quota="images_per_day",
)
async def image_edit(ctx: JobContext, inp: ImageEditIn) -> dict:
    src, data = await _input_asset(ctx, inp.image_asset_id, ("image",), MAX_INPUT_IMAGE)
    _image_size(data)
    if done := await _stored(ctx, 0):
        return done
    params: dict[str, Any] = {"prompt": inp.prompt, "image": data, "megapixels": inp.megapixels}
    if inp.seed is not None:
        params["seed"] = inp.seed
    res = await _comfy(ctx, "flux2_klein_edit", params)
    return await _store_comfy(
        ctx,
        res,
        kind="image.edit",
        name=f"{src.name.rsplit('.', 1)[0]}-edit",
        parent=src,
        usage_kind="images",
        quantity=1,
        unit="images",
    )


class ImageUpscaleIn(BaseModel):
    image_asset_id: uuid.UUID
    factor: Literal[2, 4] = 2


@job_kind(
    "image.upscale",
    queue="gpu1-media",
    input_model=ImageUpscaleIn,
    timeout_s=900,
    about="Upscale an image 2x or 4x (Real-ESRGAN)",
    quota="images_per_day",
)
async def image_upscale(ctx: JobContext, inp: ImageUpscaleIn) -> dict:
    src, data = await _input_asset(ctx, inp.image_asset_id, ("image",), MAX_INPUT_IMAGE)
    w, h = _image_size(data)
    if w * h > MAX_UPSCALE_PIXELS:
        raise JobFailed(
            f"The image is too large to upscale ({w}x{h}); images up to 4 megapixels (2048x2048) can be upscaled."
        )
    if done := await _stored(ctx, 0):
        return done
    # The model always upscales 4x; scale_by brings it back to the requested factor.
    res = await _comfy(ctx, "upscale_realesrgan", {"image": data, "scale_by": inp.factor / 4})
    return await _store_comfy(
        ctx,
        res,
        kind="image.upscale",
        name=f"{src.name.rsplit('.', 1)[0]}-x{inp.factor}",
        parent=src,
        usage_kind="images",
        quantity=1,
        unit="images",
    )


# ---------------------------------------------------------------------------- video


class VideoGenerateIn(BaseModel):
    prompt: str = Field(min_length=1, max_length=4000)
    negative: str = Field(default="", max_length=2000)
    image_asset_id: uuid.UUID | None = None  # set: animate this image (image-to-video)
    seconds: float = Field(default=2.0, ge=0.5, le=5.0)
    fps: int = Field(default=24, ge=8, le=30)
    orientation: Literal["landscape", "portrait", "square"] = "landscape"
    steps: int = Field(default=20, ge=8, le=40)
    seed: int | None = Field(default=None, ge=0, le=2**32 - 1)


_SIZES = {"landscape": (1280, 704), "portrait": (704, 1280), "square": (960, 960)}


def _frames(seconds: float, fps: int) -> int:
    # Wan 2.2 expects 4n+1 frames.
    n = max(5, min(121, round(seconds * fps)))
    return n - ((n - 1) % 4)


@job_kind(
    "video.generate",
    queue="gpu1-media",
    input_model=VideoGenerateIn,
    timeout_s=3600,
    about="Generate a short video clip from text, or animate an image (Wan 2.2 TI2V-5B)",
    quota="video_seconds_per_day",
    cost=lambda i: float(i.seconds),
)
async def video_generate(ctx: JobContext, inp: VideoGenerateIn) -> dict:
    w, h = _SIZES[inp.orientation]
    params: dict[str, Any] = {
        "prompt": inp.prompt,
        "width": w,
        "height": h,
        "frames": _frames(inp.seconds, inp.fps),
        "fps": float(inp.fps),
        "steps": inp.steps,
    }
    if inp.negative:
        params["negative"] = inp.negative
    if inp.seed is not None:
        params["seed"] = inp.seed
    parent = None
    template = "wan22_ti2v_t2v"
    if inp.image_asset_id:
        parent, data = await _input_asset(ctx, inp.image_asset_id, ("image",), MAX_INPUT_IMAGE)
        _image_size(data)
        params["image"] = data
        template = "wan22_ti2v_i2v"
    if done := await _stored(ctx, 0):
        return done
    await ctx.progress(0.02, "rendering video")
    res = await _comfy(ctx, template, params)
    return await _store_comfy(
        ctx,
        res,
        kind="video.generate",
        name=_stem(inp.prompt, "video"),
        parent=parent,
        usage_kind="video_seconds",
        quantity=params["frames"] / inp.fps,
        unit="seconds",
    )


# ---------------------------------------------------------------------------- speech


class TTSIn(BaseModel):
    text: str = Field(min_length=1, max_length=5000)  # the speech service limit (Qwen3-TTS: 2000)
    # kokoro: fast preset voices. qwen3: Qwen3-TTS preset speakers (+ style), voice design, or cloning of a
    # voice profile (never of a raw audio file).
    engine: Literal["kokoro", "qwen3"] = "kokoro"
    voice: str = Field(default="af_heart", max_length=40)  # Kokoro voice
    speed: float = Field(default=1.0, ge=0.5, le=2.0)  # Kokoro only
    lang: str | None = Field(default=None, max_length=10)
    name: str | None = Field(default=None, max_length=200)
    # Qwen3-TTS: choose at most one of speaker (preset, the default), voice_description, voice_profile_id.
    speaker: str | None = Field(default=None, max_length=40)
    style: str | None = Field(default=None, max_length=500)  # preset speakers on the 1.7B model
    voice_description: str | None = Field(default=None, max_length=1000)
    voice_profile_id: uuid.UUID | None = None
    seed: int | None = Field(default=None, ge=0, le=2**31 - 1)

    @model_validator(mode="after")
    def _check_engine(self) -> TTSIn:
        from virelo.media.voice import QWEN_LANGUAGES, QWEN_MAX_TEXT, QWEN_SPEAKERS

        qwen_fields = [
            f
            for f in ("speaker", "style", "voice_description", "voice_profile_id", "seed")
            if getattr(self, f) is not None
        ]
        if not self.text.strip():
            raise ValueError("text is empty")
        if self.engine == "kokoro":
            if qwen_fields:
                raise ValueError(f"{', '.join(qwen_fields)} need engine 'qwen3'")
            return self
        if self.speed != 1.0:
            raise ValueError("speed is a Kokoro option; describe the pace in the style or voice description")
        if len(self.text.strip()) > QWEN_MAX_TEXT:
            raise ValueError(f"Qwen3-TTS takes at most {QWEN_MAX_TEXT} characters per request")
        if self.voice_description is not None and not self.voice_description.strip():
            raise ValueError("voice_description is empty")
        chosen = [
            f for f in ("speaker", "voice_description", "voice_profile_id") if getattr(self, f) is not None
        ]
        if len(chosen) > 1:
            raise ValueError(f"choose one of speaker, voice_description or voice_profile_id (got {chosen})")
        if self.style is not None and (self.voice_description is not None or self.voice_profile_id):
            raise ValueError("style applies to preset speakers only")
        if self.speaker is not None and self.speaker.lower() not in QWEN_SPEAKERS:
            raise ValueError(f"unknown Qwen3-TTS speaker {self.speaker!r}; use one of {list(QWEN_SPEAKERS)}")
        if self.lang is not None:
            # The speech service takes the base code ("de"), not a regional one ("de-DE", "es_MX").
            base = self.lang.strip().lower().replace("_", "-").split("-")[0]
            if base not in QWEN_LANGUAGES:
                raise ValueError(f"Qwen3-TTS languages: {list(QWEN_LANGUAGES)}")
            self.lang = base
        return self

    @property
    def qwen_mode(self) -> str | None:
        if self.engine != "qwen3":
            return None
        if self.voice_profile_id:
            return "clone"
        return "design" if self.voice_description else "preset"


@job_kind(
    "speech.tts",
    queue="gpu1-speech",
    input_model=TTSIn,
    timeout_s=900,
    about="Turn text into speech (Kokoro, or Qwen3-TTS: preset speakers, voice design, consented cloning)",
    quota="speech_seconds_per_day",
    cost=lambda i: max(1.0, len(i.text) / 15.0),  # ~15 characters per spoken second
)
async def speech_tts(ctx: JobContext, inp: TTSIn) -> dict:
    if files := await _job_files(ctx):
        f, p = files[0], files[0]["provenance"]
        out: dict[str, Any] = {"asset_ids": [f["id"]], "duration_s": f["meta"].get("duration_s")}
        if p.get("engine") == "qwen3":
            out |= {"engine": "qwen3", "mode": p.get("mode"), "model": p.get("model"),
                    "model_revision": p.get("model_revision")}  # fmt: skip
        return out
    if inp.engine == "qwen3":
        from virelo.jobs.handlers.voice import qwen_tts

        return await qwen_tts(ctx, inp)
    try:
        async with SpeechClient() as c:
            r = await c.tts(inp.text, voice=inp.voice, speed=inp.speed, lang=inp.lang)
    except MediaError as e:
        raise _media_error(e) from e
    async with db_session(is_admin=True) as s:
        a = await create_asset(
            s,
            workspace_id=ctx.workspace_id,
            created_by=ctx.user_id,
            data=r.audio,
            name=f"{inp.name or _stem(inp.text, 'speech')}.wav",
            source="generated",
            mime=r.content_type,
            provenance={
                "generator": "speech",
                "job_kind": "speech.tts",
                "engine": "kokoro",
                "model": "hexgrad/Kokoro-82M",
                "voice": inp.voice,
                "speed": inp.speed,
                "lang": inp.lang,
                "text_chars": len(inp.text),
            },
            meta={"duration_s": r.duration},
            job_id=ctx.job_id,
        )
        await record_usage(
            s,
            workspace_id=ctx.workspace_id,
            user_id=ctx.user_id,
            kind="speech_seconds",
            quantity=float(r.duration or 0),
            unit="seconds",
            gpu_seconds=float(r.processing_s or 0),
            model="kokoro-82m",
            job_id=ctx.job_id,
        )
    return {"asset_ids": [str(a.id)], "duration_s": r.duration}


class TranscribeIn(BaseModel):
    audio_asset_id: uuid.UUID
    language: str | None = Field(default=None, max_length=10)
    subtitles: bool = True  # also store .srt and .vtt files
    # None: the server's default (VIRELO_ASR_ENGINE). qwen3 falls back to Whisper when it cannot run.
    engine: Literal["whisper", "qwen3"] | None = None


@job_kind(
    "speech.transcribe",
    queue="gpu1-speech",
    input_model=TranscribeIn,
    timeout_s=1800,
    about="Transcribe audio or video to text and subtitles (Whisper large-v3-turbo or Qwen3-ASR)",
    quota="speech_seconds_per_day",
    cost=lambda _i: 60.0,
)
async def speech_transcribe(ctx: JobContext, inp: TranscribeIn) -> dict:
    src, data = await _input_asset(ctx, inp.audio_asset_id, ("audio", "video"), MAX_INPUT_AUDIO)
    if files := await _job_files(ctx):
        meta = files[0]["meta"]
        txt = next((f for f in files if f["name"].endswith(".txt")), None)
        text = ""
        if txt is not None:
            text = (await storage.get_bytes(txt["storage_key"], max_bytes=8000)).decode("utf-8", "ignore")
        return {"asset_ids": [f["id"] for f in files], "language": meta.get("language"),
                "duration_s": meta.get("duration_s"), "text": text[:2000]}  # fmt: skip
    try:
        async with SpeechClient() as c:
            t = await c.asr(data, filename=src.name, language=inp.language, engine=inp.engine)
            assert isinstance(t, Transcript)
    except MediaError as e:
        raise _media_error(e) from e
    # Subtitles from the same transcript's segments: one transcription, not three.
    subs = {"srt": to_srt(t.segments), "vtt": to_vtt(t.segments)} if inp.subtitles else {}
    base = src.name.rsplit(".", 1)[0]
    prov = {
        "generator": "speech",
        "job_kind": "speech.transcribe",
        "model": t.catalog_id,
        "language": t.language,
        "source_asset": str(src.id),
    }
    if t.fallback:
        prov["fallback"] = t.fallback
    ids = []
    async with db_session(is_admin=True) as s:
        files = {"txt": t.text.encode()} | {k: str(v).encode() for k, v in subs.items()}
        mimes = {"txt": "text/plain", "srt": "application/x-subrip", "vtt": "text/vtt"}
        for ext, body in files.items():
            a = await create_asset(
                s,
                workspace_id=ctx.workspace_id,
                created_by=ctx.user_id,
                data=body,
                name=f"{base}.{ext}",
                source="generated",
                provenance=prov,
                parent_id=src.id,
                job_id=ctx.job_id,
                mime=mimes[ext],
                meta={"duration_s": t.duration, "language": t.language},
            )
            ids.append(str(a.id))
        await record_usage(
            s,
            workspace_id=ctx.workspace_id,
            user_id=ctx.user_id,
            kind="speech_seconds",
            quantity=float(t.duration),
            unit="seconds",
            gpu_seconds=float(t.processing_s or 0),
            model=t.catalog_id,
            job_id=ctx.job_id,
        )
    return {"asset_ids": ids, "language": t.language, "duration_s": t.duration, "text": t.text[:2000]}
