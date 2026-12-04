# SPDX-License-Identifier: AGPL-3.0-or-later
"""Virelo speech service: Kokoro text to speech and Whisper speech to text, both resident on one GPU.

Endpoints
  GET  /health      model readiness (200 when both models are loaded, 503 otherwise)
  GET  /v1/voices   available Kokoro voices
  POST /v1/tts      {text, voice, speed, lang} -> audio/wav
  POST /v1/asr      multipart `file` (+ optional `language`), ?format=json|srt|vtt
"""

from __future__ import annotations

import logging
import threading
import time
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field

from .asr import AudioInputError, AudioTooLong, WhisperASR, to_srt, to_vtt
from .config import config
from .tts import KokoroTTS, TTSInputError

log = logging.getLogger("virelo.speech")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

tts = KokoroTTS(config.kokoro_dir, config.device)
asr = WhisperASR(config.whisper_dir, config.device, config.asr_compute_type, config.asr_beam_size)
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
    yield


app = FastAPI(title="Virelo speech", version="0.1.0", lifespan=lifespan, docs_url="/docs", redoc_url=None)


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
            },
        },
        "limits": {
            "max_text_chars": config.max_text_chars,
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


class TTSRequest(BaseModel):
    text: str = Field(min_length=1)
    voice: str = "af_heart"
    speed: float = Field(1.0, ge=0.5, le=2.0)
    lang: str | None = Field(None, description="en-us, en-gb, es, fr, hi, it, pt-br (default: from voice)")


@app.post("/v1/tts", response_class=Response, responses={200: {"content": {"audio/wav": {}}}})
async def synthesize(req: TTSRequest) -> Response:
    _require("tts")
    text = req.text.strip()
    if not text:
        raise HTTPException(422, "text is empty")
    if len(text) > config.max_text_chars:
        raise HTTPException(413, f"text is {len(text)} characters; the limit is {config.max_text_chars}")
    start = time.monotonic()
    try:
        audio, seconds = await run_in_threadpool(tts.synthesize, text, req.voice, req.speed, req.lang)
    except TTSInputError as e:
        raise HTTPException(422, str(e)) from e
    elapsed = time.monotonic() - start
    return Response(
        audio,
        media_type="audio/wav",
        headers={"X-Audio-Duration": f"{seconds:.3f}", "X-Processing-Time": f"{elapsed:.3f}"},
    )


@app.post("/v1/asr")
async def transcribe(
    file: UploadFile = File(...),
    language: str | None = Form(None, max_length=8),
    vad: bool = Form(True),
    format: Literal["json", "srt", "vtt"] = Query("json"),
):
    _require("asr")
    start = time.monotonic()
    try:
        result = await run_in_threadpool(asr.transcribe, file.file, language, config.max_audio_seconds, vad)
    except AudioTooLong as e:
        raise HTTPException(413, str(e)) from e
    except AudioInputError as e:
        raise HTTPException(422, str(e)) from e
    except ValueError as e:  # e.g. an unknown language code
        raise HTTPException(422, str(e)) from e
    headers = {"X-Processing-Time": f"{time.monotonic() - start:.3f}"}
    if format == "srt":
        return PlainTextResponse(to_srt(result.segments), media_type="application/x-subrip", headers=headers)
    if format == "vtt":
        return PlainTextResponse(to_vtt(result.segments), media_type="text/vtt", headers=headers)
    return JSONResponse(result.public(), headers=headers)
