# SPDX-License-Identifier: AGPL-3.0-or-later
"""Async client for the speech service (services/speech): Kokoro and Qwen3-TTS text to speech, Whisper and
Qwen3-ASR speech to text.

    async with SpeechClient() as speech:
        clip = await speech.tts("Hello there.", voice="af_heart")
        text = await speech.asr(clip.audio, filename="hello.wav")

The module-level tts() and asr() open a client for a single call.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Self

import httpx

from virelo.media.errors import MediaError, MediaUnavailable, is_retryable_status
from virelo.media.settings import get_media_settings


class SpeechError(MediaError):
    """The speech service refused the request (bad input, over a limit)."""


class SpeechVramShort(MediaUnavailable):
    """Qwen3-TTS could not be loaded: the GPU does not have enough free memory right now (retryable)."""

    def __init__(self, message: str, *, need_mb: int = 0, free_mb: int = 0, **kw: Any) -> None:
        super().__init__(message, **kw)
        self.need_mb, self.free_mb = need_mb, free_mb


@dataclass
class TTSResult:
    audio: bytes
    content_type: str
    duration: float | None
    processing_s: float | None
    engine: str = "kokoro"
    model: str = "hexgrad/Kokoro-82M"
    revision: str | None = None
    variant: str | None = None


@dataclass
class Segment:
    start: float
    end: float
    text: str


@dataclass
class Transcript:
    text: str
    language: str
    duration: float
    segments: list[Segment] = field(default_factory=list)
    language_probability: float | None = None
    processing_s: float | None = None
    engine: str = "whisper"  # the engine that transcribed it (Whisper when Qwen3-ASR fell back)
    model: str = ""
    fallback: str | None = None  # why the requested Qwen3-ASR was not used

    @property
    def catalog_id(self) -> str:
        """The model catalog id, for provenance and usage attribution."""
        return ASR_CATALOG_IDS.get(self.engine, ASR_CATALOG_IDS["whisper"])


ASR_CATALOG_IDS = {"whisper": "whisper-large-v3-turbo", "qwen3": "qwen3-asr-1.7b"}


def _ts(seconds: float, sep: str) -> str:
    ms = round(seconds * 1000)
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{ms:03d}"


def to_srt(segments: list[Segment]) -> str:
    """SubRip subtitles, the same as the speech service's ?format=srt."""
    cues = [s for s in segments if s.text]
    return "\n".join(
        f"{i}\n{_ts(s.start, ',')} --> {_ts(s.end, ',')}\n{s.text}\n" for i, s in enumerate(cues, 1)
    )


def to_vtt(segments: list[Segment]) -> str:
    """WebVTT subtitles, the same as the speech service's ?format=vtt."""
    blocks = [f"{_ts(s.start, '.')} --> {_ts(s.end, '.')}\n{s.text}\n" for s in segments if s.text]
    return "WEBVTT\n\n" + "\n".join(blocks)


def _float_header(r: httpx.Response, name: str) -> float | None:
    try:
        return float(r.headers[name])
    except (KeyError, ValueError):
        return None


def _tts_result(r: httpx.Response) -> TTSResult:
    return TTSResult(
        audio=r.content,
        content_type=r.headers.get("content-type", "audio/wav"),
        duration=_float_header(r, "x-audio-duration"),
        processing_s=_float_header(r, "x-processing-time"),
        engine=r.headers.get("x-engine", "kokoro"),
        model=r.headers.get("x-model", "hexgrad/Kokoro-82M"),
        revision=r.headers.get("x-model-revision") or None,
        variant=r.headers.get("x-model-variant") or None,
    )


class SpeechClient:
    def __init__(
        self,
        base_url: str | None = None,
        *,
        client: httpx.AsyncClient | None = None,
        timeout: float | None = None,
    ) -> None:
        s = get_media_settings()
        self.base_url = (base_url or s.speech_url).rstrip("/")
        self._own = client is None
        t = timeout if timeout is not None else s.speech_timeout
        self._http = client or httpx.AsyncClient(timeout=httpx.Timeout(t, connect=10.0))

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._own:
            await self._http.aclose()

    async def _request(self, method: str, path: str, **kw: Any) -> httpx.Response:
        try:
            r = await self._http.request(method, f"{self.base_url}{path}", **kw)
        except httpx.TimeoutException as e:
            raise MediaUnavailable(f"speech service timed out on {path}: {e}") from e
        except httpx.TransportError as e:
            raise MediaUnavailable(f"speech service is unreachable: {e}") from e
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail", r.text)
            except ValueError:
                detail = r.text[:500]
            if isinstance(detail, dict):
                if detail.get("code") == "vram_short":
                    raise SpeechVramShort(
                        str(detail.get("message", "not enough free GPU memory")),
                        need_mb=int(detail.get("need_mb") or 0),
                        free_mb=int(detail.get("free_mb") or 0),
                        status=r.status_code,
                    )
                detail = detail.get("message", detail)
            msg = f"speech {method} {path} returned {r.status_code}: {detail}"
            if is_retryable_status(r.status_code):
                raise MediaUnavailable(msg, status=r.status_code)
            raise SpeechError(msg, status=r.status_code)
        return r

    async def health(self) -> dict[str, Any]:
        """The service's /health body. Does not raise while models are still loading (503)."""
        try:
            r = await self._http.get(f"{self.base_url}/health")
        except httpx.TransportError as e:
            raise MediaUnavailable(f"speech service is unreachable: {e}") from e
        return r.json()

    async def voices(self) -> list[dict[str, Any]]:
        return (await self._request("GET", "/v1/voices")).json()["voices"]

    async def engines(self) -> dict[str, Any]:
        """What each TTS engine offers (Qwen3-TTS speakers, languages, installed modes)."""
        return (await self._request("GET", "/v1/engines")).json()

    async def tts(
        self,
        text: str,
        *,
        voice: str = "af_heart",
        speed: float = 1.0,
        lang: str | None = None,
        engine: Literal["kokoro", "qwen3"] = "kokoro",
        mode: Literal["preset", "design"] = "preset",
        speaker: str | None = None,
        instruct: str | None = None,
        seed: int | None = None,
    ) -> TTSResult:
        """Kokoro (voice, speed, lang) or Qwen3-TTS (mode preset: speaker + optional style instruct; mode
        design: instruct is the voice description)."""
        body: dict[str, Any] = {"text": text}
        if engine == "kokoro":
            body |= {"voice": voice, "speed": speed}  # the service's default engine
        else:
            body |= {"engine": engine, "mode": mode}
            for k, v in (("speaker", speaker), ("instruct", instruct), ("seed", seed)):
                if v is not None:
                    body[k] = v
        if lang:
            body["lang"] = lang
        r = await self._request("POST", "/v1/tts", json=body)
        return _tts_result(r)

    async def clone(
        self,
        text: str,
        reference: bytes,
        *,
        reference_text: str = "",
        filename: str = "reference.wav",
        lang: str | None = None,
        seed: int | None = None,
    ) -> TTSResult:
        """Qwen3-TTS voice cloning. Only call this for a voice profile with recorded consent."""
        data: dict[str, str] = {"text": text, "ref_text": reference_text}
        if lang:
            data["lang"] = lang
        if seed is not None:
            data["seed"] = str(seed)
        r = await self._request(
            "POST",
            "/v1/tts/clone",
            files={"file": (filename, reference, "application/octet-stream")},
            data=data,
        )
        return _tts_result(r)

    async def asr(
        self,
        audio: bytes,
        *,
        filename: str = "audio",
        language: str | None = None,
        vad: bool = True,
        format: Literal["json", "srt", "vtt"] = "json",
        engine: Literal["whisper", "qwen3"] | None = None,
    ) -> Transcript | str:
        """Transcribe audio (any format FFmpeg reads). Returns a Transcript, or subtitle text for srt/vtt.

        engine: None uses the service's default (VIRELO_ASR_ENGINE); qwen3 falls back to Whisper when Qwen3-ASR
        cannot take the request, and the Transcript says which engine ran."""
        data: dict[str, str] = {"vad": "true" if vad else "false"}
        if language:
            data["language"] = language
        if engine:
            data["engine"] = engine
        r = await self._request(
            "POST",
            "/v1/asr",
            params={"format": format},
            files={"file": (filename, audio, "application/octet-stream")},
            data=data,
        )
        if format != "json":
            return r.text
        body = r.json()
        return Transcript(
            text=body["text"],
            language=body["language"],
            duration=body["duration"],
            segments=[Segment(s["start"], s["end"], s["text"]) for s in body.get("segments", [])],
            language_probability=body.get("language_probability"),
            processing_s=_float_header(r, "x-processing-time"),
            engine=body.get("engine") or "whisper",
            model=body.get("model") or "",
            fallback=body.get("fallback"),
        )


async def tts(text: str, **kw: Any) -> TTSResult:
    async with SpeechClient() as c:
        return await c.tts(text, **kw)


async def asr(audio: bytes, **kw: Any) -> Transcript | str:
    async with SpeechClient() as c:
        return await c.asr(audio, **kw)
