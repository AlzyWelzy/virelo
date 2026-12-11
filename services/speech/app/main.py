# SPDX-License-Identifier: AGPL-3.0-or-later
"""Virelo speech service: Kokoro text to speech and Whisper speech to text, both resident on one GPU, and
Qwen3-TTS (preset speakers, voice design, voice cloning) and Qwen3-ASR (optional speech-to-text engine), loaded
on demand in a separate worker process.

Endpoints
  GET  /health         model readiness (200 when Kokoro and Whisper are loaded, 503 otherwise)
  GET  /v1/voices      available Kokoro voices
  GET  /v1/engines     the TTS and ASR engines and what Qwen3-TTS offers (speakers, languages, modes)
  POST /v1/tts         {text, engine: kokoro|qwen3, ...} -> audio/wav
  POST /v1/tts/clone   multipart `file` (reference recording), text, ref_text, lang -> audio/wav (Qwen3)
  POST /v1/asr         multipart `file` (+ optional `language`, `engine` whisper|qwen3), ?format=json|srt|vtt
"""

from __future__ import annotations

import logging
import threading
import time
from contextlib import asynccontextmanager
from typing import Literal

import numpy as np
from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field

from .asr import (
    SAMPLE_RATE,
    AudioInputError,
    AudioTooLong,
    Segment,
    Transcript,
    WhisperASR,
    decode_audio,
    load_audio,
    speech_regions,
    to_srt,
    to_vtt,
)
from .config import config
from .qwen import (
    ASR_VARIANT,
    REPOS,
    QwenBusy,
    QwenEngine,
    QwenInputError,
    QwenNotInstalled,
    QwenResult,
    VramShort,
)
from .segments import QWEN_ASR_LANGUAGES, join_texts, language_code, plan_segments, qwen_language
from .tts import KokoroTTS, TTSInputError, wav_bytes

log = logging.getLogger("virelo.speech")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

tts = KokoroTTS(config.kokoro_dir, config.device)
asr = WhisperASR(config.whisper_dir, config.device, config.asr_compute_type, config.asr_beam_size)
qwen = QwenEngine(config)
ASR_ENGINES = ("whisper", "qwen3")
if config.asr_engine not in ASR_ENGINES:
    log.warning("SPEECH_ASR_ENGINE=%r is not one of %s; using whisper", config.asr_engine, ASR_ENGINES)
DEFAULT_ASR = config.asr_engine if config.asr_engine in ASR_ENGINES else "whisper"
state: dict[str, dict] = {
    "tts": {"ready": False, "error": None, "load_seconds": None},
    "asr": {"ready": False, "error": None, "load_seconds": None},
}


def _load(name: str, fn) -> None:
    start = time.monotonic()
    try:
        fn()
        state[name].update(ready=True, load_seconds=round(time.monotonic() - start, 1))
        log.info("%s model loaded in %.1fs", name, time.monotonic() - start)
    except Exception as e:
        state[name]["error"] = f"{type(e).__name__}: {e}"
        log.exception("%s model failed to load", name)


def _load_all() -> None:
    _load("asr", asr.load)
    _load("tts", lambda: tts.load(config.preload_langs))


@asynccontextmanager
async def lifespan(_: FastAPI):
    # Load in the background so /health can report "loading" instead of refusing connections.
    threading.Thread(target=_load_all, name="model-loader", daemon=True).start()
    qwen.start_reaper()
    yield
    qwen.shutdown()


app = FastAPI(title="Virelo speech", version="0.5.0", lifespan=lifespan, docs_url="/docs", redoc_url=None)


class BodyTooLarge(Exception):
    pass


class LimitBodyMiddleware:
    """Refuse request bodies over the upload limit, by Content-Length or while streaming."""

    def __init__(self, app, limit: int) -> None:
        self.app = app
        self.limit = limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers") or [])
        length = headers.get(b"content-length")
        if length is not None and length.isdigit() and int(length) > self.limit:
            return await _too_large(send, self.limit)
        seen = 0

        async def limited_receive():
            nonlocal seen
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > self.limit:
                    raise BodyTooLarge
            return message

        try:
            await self.app(scope, limited_receive, send)
        except BodyTooLarge:
            await _too_large(send, self.limit)


async def _too_large(send, limit: int) -> None:
    resp = JSONResponse({"detail": f"request body exceeds {limit // (1024 * 1024)} MB"}, status_code=413)
    await send({"type": "http.response.start", "status": 413, "headers": resp.raw_headers})
    await send({"type": "http.response.body", "body": resp.body})


app.add_middleware(LimitBodyMiddleware, limit=config.max_upload_bytes + 64 * 1024)


def _gpu() -> dict:
    try:
        import torch

        free, total = torch.cuda.mem_get_info()
        return {"device_used_mb": (total - free) // 2**20, "device_total_mb": total // 2**20}
    except Exception as e:
        return {"error": str(e)}


@app.get("/health")
def health() -> JSONResponse:
    ready = all(s["ready"] for s in state.values())
    failed = any(s["error"] for s in state.values())
    body = {
        "status": "ok" if ready else ("error" if failed else "loading"),
        "models": {
            "tts": {**state["tts"], "model": "hexgrad/Kokoro-82M", "voices": len(tts.voices)},
            "asr": {
                **state["asr"],
                "model": "openai/whisper-large-v3-turbo (CTranslate2)",
                "compute_type": config.asr_compute_type,
                "default_engine": DEFAULT_ASR,
                "qwen3_available": qwen.asr_available(),
                "fallback": config.asr_fallback,
            },
        },
        "qwen3": qwen.status(),
        "limits": {
            "max_text_chars": config.max_text_chars,
            "qwen_max_text_chars": config.qwen_max_text_chars,
            "max_audio_seconds": config.max_audio_seconds,
            "max_upload_mb": config.max_upload_bytes // 2**20,
        },
        "gpu": _gpu(),
    }
    return JSONResponse(body, status_code=200 if ready else 503)


def _require(name: str) -> None:
    if not state[name]["ready"]:
        raise HTTPException(503, f"{name} model is {'unavailable' if state[name]['error'] else 'loading'}")


@app.get("/v1/voices")
def voices() -> dict:
    _require("tts")
    return {"voices": [v.public() for v in tts.voices.values()], "default": "af_heart"}


@app.get("/v1/engines")
def engines() -> dict:
    return {
        "kokoro": {
            "available": state["tts"]["ready"],
            "model": "hexgrad/Kokoro-82M",
            "voices": len(tts.voices),
        },
        "qwen3": qwen.public_info(),
        "asr": {
            "default": DEFAULT_ASR,
            "whisper": state["asr"]["ready"],
            "qwen3": qwen.asr_available(),
            "qwen3_languages": sorted(QWEN_ASR_LANGUAGES),
            "fallback": config.asr_fallback,
        },
    }


class TTSRequest(BaseModel):
    text: str = Field(min_length=1)
    engine: Literal["kokoro", "qwen3"] = "kokoro"
    voice: str = "af_heart"
    speed: float = Field(1.0, ge=0.5, le=2.0)
    lang: str | None = Field(
        None,
        description="Kokoro: en-us, en-gb, es, fr, hi, it, pt-br (default: from voice). "
        "Qwen3-TTS: auto, en, zh, ja, ko, de, fr, ru, pt, es, it (default: auto)",
    )
    # Qwen3-TTS only
    mode: Literal["preset", "design"] = "preset"
    speaker: str | None = Field(None, max_length=40)
    instruct: str | None = Field(
        None, max_length=1000, description="voice description (design) or style (preset)"
    )
    seed: int | None = Field(None, ge=0, le=2**31 - 1)


def _text(raw: str, limit: int) -> str:
    text = raw.strip()
    if not text:
        raise HTTPException(422, "text is empty")
    if len(text) > limit:
        raise HTTPException(413, f"text is {len(text)} characters; the limit is {limit}")
    return text


async def _qwen(fn, *args, **kw) -> Response:
    start = time.monotonic()
    try:
        r: QwenResult = await run_in_threadpool(fn, *args, **kw)
    except QwenInputError as e:
        raise HTTPException(422, str(e)) from e
    except QwenNotInstalled as e:
        raise HTTPException(409, str(e)) from e
    except VramShort as e:
        log.warning("qwen3: %s", e)
        raise HTTPException(
            503,
            {"code": "vram_short", "message": str(e), "need_mb": e.need_mb, "free_mb": e.free_mb},
            headers={"Retry-After": "30"},
        ) from e
    except QwenBusy as e:
        log.warning("qwen3: %s", e)
        raise HTTPException(503, {"code": "busy", "message": str(e)}, headers={"Retry-After": "10"}) from e
    return Response(
        r.wav,
        media_type="audio/wav",
        headers={
            "X-Audio-Duration": f"{r.seconds:.3f}",
            "X-Processing-Time": f"{time.monotonic() - start:.3f}",
            "X-Engine": "qwen3",
            "X-Model": r.repo,
            "X-Model-Revision": r.revision or "",
            "X-Model-Variant": r.variant,
        },
    )


@app.post("/v1/tts", response_class=Response, responses={200: {"content": {"audio/wav": {}}}})
async def synthesize(req: TTSRequest) -> Response:
    if req.engine == "qwen3":
        if req.speed != 1.0:
            raise HTTPException(
                422, "speed is a Kokoro option; describe the pace in the instructions instead"
            )
        text = _text(req.text, config.qwen_max_text_chars)
        return await _qwen(
            qwen.synthesize,
            req.mode,
            text,
            language=req.lang,
            speaker=req.speaker,
            instruct=req.instruct,
            seed=req.seed,
        )
    _require("tts")
    text = _text(req.text, config.max_text_chars)
    start = time.monotonic()
    try:
        audio, seconds = await run_in_threadpool(tts.synthesize, text, req.voice, req.speed, req.lang)
    except TTSInputError as e:
        raise HTTPException(422, str(e)) from e
    elapsed = time.monotonic() - start
    return Response(
        audio,
        media_type="audio/wav",
        headers={
            "X-Audio-Duration": f"{seconds:.3f}",
            "X-Processing-Time": f"{elapsed:.3f}",
            "X-Engine": "kokoro",
            "X-Model": "hexgrad/Kokoro-82M",
        },
    )


@app.post("/v1/tts/clone", response_class=Response, responses={200: {"content": {"audio/wav": {}}}})
async def clone(
    file: UploadFile = File(..., description="reference recording of the voice (any format FFmpeg reads)"),
    text: str = Form(..., min_length=1),
    ref_text: str = Form("", max_length=2000, description="what the reference says (better cloning)"),
    lang: str | None = Form(None, max_length=10),
    seed: int | None = Form(None, ge=0, le=2**31 - 1),
) -> Response:
    """Speak `text` in the voice of the reference recording (Qwen3-TTS Base model).

    The platform only calls this for a voice profile whose owner recorded consent; the service itself does
    not store the recording.
    """
    body = _text(text, config.qwen_max_text_chars)

    def prepare() -> bytes:
        audio = decode_audio(file.file, config.clone_ref_max_seconds, rate=24_000)
        seconds = len(audio) / 24_000
        if seconds < config.clone_ref_min_seconds:
            raise AudioInputError(
                f"the reference recording is {seconds:.1f}s; "
                f"it must be at least {config.clone_ref_min_seconds:.0f}s"
            )
        return wav_bytes(audio, 24_000)

    try:
        ref = await run_in_threadpool(prepare)
    except AudioTooLong as e:
        raise HTTPException(
            413, f"the reference recording is longer than {config.clone_ref_max_seconds:.0f}s"
        ) from e
    except AudioInputError as e:
        raise HTTPException(422, str(e)) from e
    return await _qwen(
        qwen.synthesize, "clone", body, language=lang, ref_wav=ref, ref_text=ref_text, seed=seed
    )


class UnsupportedLanguage(ValueError):
    pass


def qwen_transcribe(f, language: str | None, vad: bool) -> Transcript:
    """Qwen3-ASR over voice-activity segments (one subtitle cue each). Blocking: call from a worker thread."""
    try:
        name = qwen_language(language)
    except KeyError:
        raise UnsupportedLanguage(f"Qwen3-ASR does not support the language {language!r}") from None
    if not qwen.asr_available():
        raise QwenNotInstalled(f"Qwen3-ASR ({REPOS[ASR_VARIANT]}) is not installed or is disabled")
    audio = load_audio(f, config.max_audio_seconds)
    duration = len(audio) / SAMPLE_RATE
    max_s = config.qwen_asr_segment_seconds
    spans = plan_segments(speech_regions(audio, vad, max_s), len(audio), SAMPLE_RATE, max_s)
    code = language_code(name) if name else ""
    out: list[dict[str, str]] = []
    if spans:
        pcm = (np.clip(audio, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
        out = qwen.transcribe(pcm, spans, name, audio_seconds=duration)
    if not code:  # detected: the language of most of the text
        weight: dict[str, int] = {}
        for o in out:
            c = language_code(o["language"])
            if c and o["text"].strip():
                weight[c] = weight.get(c, 0) + len(o["text"])
        code = max(weight, key=lambda k: weight[k]) if weight else ""
    segs = [
        Segment(round(a / SAMPLE_RATE, 3), round(b / SAMPLE_RATE, 3), o["text"].strip())
        for (a, b), o in zip(spans, out, strict=True)
        if o["text"].strip()
    ]
    return Transcript(
        text=join_texts([x.text for x in segs], code),
        language=code,
        language_probability=None,
        duration=duration,
        segments=segs,
        engine="qwen3",
        model=REPOS[ASR_VARIANT],
    )


@app.post("/v1/asr")
async def transcribe(
    file: UploadFile = File(...),
    language: str | None = Form(None, max_length=8),
    vad: bool = Form(True),
    engine: Literal["whisper", "qwen3"] | None = Form(None),
    format: Literal["json", "srt", "vtt"] = Query("json"),
):
    use = engine or DEFAULT_ASR
    start = time.monotonic()
    fallback = ""
    result: Transcript | None = None
    if use == "qwen3":
        try:
            result = await run_in_threadpool(qwen_transcribe, file.file, language, vad)
        except AudioTooLong as e:
            raise HTTPException(413, str(e)) from e
        except AudioInputError as e:
            raise HTTPException(422, str(e)) from e
        except (UnsupportedLanguage, QwenNotInstalled, VramShort, QwenBusy, QwenInputError) as e:
            if not config.asr_fallback:
                if isinstance(e, VramShort | QwenBusy):
                    raise HTTPException(503, str(e), headers={"Retry-After": "30"}) from e
                raise HTTPException(409 if isinstance(e, QwenNotInstalled) else 422, str(e)) from e
            fallback = f"{type(e).__name__}: {e}"[:300]
            log.warning("asr: Qwen3-ASR unavailable, using Whisper (%s)", fallback)
            file.file.seek(0)
    if result is None:
        _require("asr")
        try:
            result = await run_in_threadpool(
                asr.transcribe, file.file, language, config.max_audio_seconds, vad
            )
        except AudioTooLong as e:
            raise HTTPException(413, str(e)) from e
        except AudioInputError as e:
            raise HTTPException(422, str(e)) from e
        except ValueError as e:  # e.g. an unknown language code
            raise HTTPException(422, str(e)) from e
    headers = {
        "X-Processing-Time": f"{time.monotonic() - start:.3f}",
        "X-Engine": result.engine,
        "X-Model": result.model,
    }
    if fallback:
        headers["X-ASR-Fallback"] = " ".join(fallback.split()).encode("ascii", "replace").decode()
    if format == "srt":
        return PlainTextResponse(to_srt(result.segments), media_type="application/x-subrip", headers=headers)
    if format == "vtt":
        return PlainTextResponse(to_vtt(result.segments), media_type="text/vtt", headers=headers)
    body = result.public()
    if fallback:
        body["fallback"] = fallback
    return JSONResponse(body, headers=headers)
