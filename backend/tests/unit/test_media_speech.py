# SPDX-License-Identifier: AGPL-3.0-or-later
"""Speech client: TTS and ASR requests and responses, subtitle formats, error mapping (mocked HTTP)."""

from __future__ import annotations

import json

import httpx
import pytest

from virelo.media.errors import MediaUnavailable
from virelo.media.speech import SpeechClient, SpeechError, Transcript

WAV = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\0" * 24


def make_client(handler) -> SpeechClient:
    return SpeechClient(
        "http://speech:8000/", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )


async def test_tts_posts_json_and_returns_audio():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            content=WAV,
            headers={"content-type": "audio/wav", "x-audio-duration": "2.375", "x-processing-time": "0.120"},
        )

    async with make_client(handler) as c:
        out = await c.tts("Hello world.", voice="bf_emma", speed=1.2, lang="en-gb")
    assert seen["url"] == "http://speech:8000/v1/tts"
    assert seen["body"] == {"text": "Hello world.", "voice": "bf_emma", "speed": 1.2, "lang": "en-gb"}
    assert out.audio == WAV and out.content_type == "audio/wav"
    assert out.duration == 2.375 and out.processing_s == 0.12


async def test_asr_json():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["params"] = dict(request.url.params)
        seen["body"] = request.content
        return httpx.Response(
            200,
            json={
                "text": "Hello world.",
                "language": "en",
                "language_probability": 0.99,
                "duration": 2.4,
                "segments": [{"start": 0.0, "end": 2.4, "text": "Hello world."}],
            },
            headers={"x-processing-time": "0.31"},
        )

    async with make_client(handler) as c:
        t = await c.asr(WAV, filename="clip.wav", language="en")
    assert isinstance(t, Transcript)
    assert t.text == "Hello world." and t.language == "en" and t.duration == 2.4
    assert t.segments[0].end == 2.4 and t.processing_s == 0.31
    assert seen["params"] == {"format": "json"}
    body = seen["body"]
    assert b'name="file"; filename="clip.wav"' in body and WAV in body
    assert b'name="language"' in body and b'name="vad"' in body


@pytest.mark.parametrize(
    "fmt, payload",
    [
        ("srt", "1\n00:00:00,000 --> 00:00:02,400\nHi\n"),
        ("vtt", "WEBVTT\n\n00:00:00.000 --> 00:00:02.400\nHi\n"),
    ],
)
async def test_asr_subtitles(fmt, payload):
    def handler(request):
        assert request.url.params["format"] == fmt
        return httpx.Response(200, text=payload)

    async with make_client(handler) as c:
        assert await c.asr(WAV, format=fmt) == payload


@pytest.mark.parametrize(
    "status, exc, retryable",
    [(413, SpeechError, False), (422, SpeechError, False), (503, MediaUnavailable, True)],
)
async def test_errors(status, exc, retryable):
    def handler(request):
        return httpx.Response(status, json={"detail": "nope"})

    async with make_client(handler) as c:
        with pytest.raises(exc, match="nope") as e:
            await c.tts("x")
    assert e.value.retryable is retryable and e.value.status == status


async def test_unreachable():
    def handler(request):
        raise httpx.ConnectError("refused")

    async with make_client(handler) as c:
        with pytest.raises(MediaUnavailable):
            await c.asr(WAV)


async def test_health_while_loading_does_not_raise():
    def handler(request):
        return httpx.Response(503, json={"status": "loading"})

    async with make_client(handler) as c:
        assert (await c.health())["status"] == "loading"


async def test_voices():
    def handler(request):
        return httpx.Response(
            200, json={"voices": [{"id": "af_heart", "lang": "en-us"}], "default": "af_heart"}
        )

    async with make_client(handler) as c:
        assert (await c.voices())[0]["id"] == "af_heart"
