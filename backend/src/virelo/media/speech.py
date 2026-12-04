# SPDX-License-Identifier: AGPL-3.0-or-later
"""Async client for the speech service (services/speech): Kokoro text to speech, Whisper speech to text.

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


@dataclass
class TTSResult:
    audio: bytes
    content_type: str
    duration: float | None
    processing_s: float | None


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


def _float_header(r: httpx.Response, name: str) -> float | None:
    try:
        return float(r.headers[name])
    except (KeyError, ValueError):
        return None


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

    async def tts(
        self, text: str, *, voice: str = "af_heart", speed: float = 1.0, lang: str | None = None
    ) -> TTSResult:
        body: dict[str, Any] = {"text": text, "voice": voice, "speed": speed}
        if lang:
            body["lang"] = lang
        r = await self._request("POST", "/v1/tts", json=body)
        return TTSResult(
            audio=r.content,
            content_type=r.headers.get("content-type", "audio/wav"),
            duration=_float_header(r, "x-audio-duration"),
            processing_s=_float_header(r, "x-processing-time"),
        )

    async def asr(
        self,
        audio: bytes,
        *,
        filename: str = "audio",
        language: str | None = None,
        vad: bool = True,
        format: Literal["json", "srt", "vtt"] = "json",
    ) -> Transcript | str:
        """Transcribe audio (any format FFmpeg reads). Returns a Transcript, or subtitle text for srt/vtt."""
        data: dict[str, str] = {"vad": "true" if vad else "false"}
        if language:
            data["language"] = language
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
        )


async def tts(text: str, **kw: Any) -> TTSResult:
    async with SpeechClient() as c:
        return await c.tts(text, **kw)


async def asr(audio: bytes, **kw: Any) -> Transcript | str:
    async with SpeechClient() as c:
        return await c.asr(audio, **kw)
