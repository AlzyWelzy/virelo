# SPDX-License-Identifier: AGPL-3.0-or-later
"""speech.tts input validation for the two engines, the speech client's Qwen3-TTS calls (mocked HTTP), and the
create_speech agent tool's argument checks."""

from __future__ import annotations

import json
import uuid

import httpx
import pytest
from pydantic import ValidationError

from virelo.jobs.handlers.media import TTSIn
from virelo.media.errors import MediaUnavailable
from virelo.media.speech import SpeechClient, SpeechError, SpeechVramShort

WAV = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\0" * 24


def make_client(handler) -> SpeechClient:
    return SpeechClient(
        "http://speech:8000", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )


# ---------------------------------------------------------------------------- TTSIn


def test_kokoro_default_is_unchanged():
    i = TTSIn(text="Hello", voice="bf_emma", speed=1.3)
    assert i.engine == "kokoro" and i.qwen_mode is None


@pytest.mark.parametrize(
    "extra",
    [
        {"speaker": "ryan"},
        {"voice_description": "a calm voice"},
        {"voice_profile_id": str(uuid.uuid4())},
        {"style": "cheerful"},
        {"seed": 3},
    ],
)
def test_qwen_options_need_the_qwen_engine(extra):
    with pytest.raises(ValidationError, match="need engine 'qwen3'"):
        TTSIn(text="Hello", **extra)


def test_qwen_modes():
    assert TTSIn(text="Hi", engine="qwen3").qwen_mode == "preset"
    assert TTSIn(text="Hi", engine="qwen3", speaker="Sohee", style="slowly").qwen_mode == "preset"
    assert TTSIn(text="Hi", engine="qwen3", voice_description="an old sailor").qwen_mode == "design"
    assert TTSIn(text="Hi", engine="qwen3", voice_profile_id=uuid.uuid4()).qwen_mode == "clone"


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ({"speed": 1.5}, "speed is a Kokoro option"),
        ({"speaker": "ryan", "voice_description": "x"}, "choose one of"),
        ({"voice_description": "x", "voice_profile_id": str(uuid.uuid4())}, "choose one of"),
        ({"voice_description": "x", "style": "loud"}, "style applies to preset speakers only"),
        ({"voice_profile_id": str(uuid.uuid4()), "style": "loud"}, "style applies to preset speakers only"),
        ({"speaker": "gandalf"}, "unknown Qwen3-TTS speaker"),
        ({"lang": "hi"}, "Qwen3-TTS languages"),
        ({"voice_description": "   "}, "voice_description is empty"),
    ],
)
def test_qwen_rejections(extra, message):
    with pytest.raises(ValidationError, match=message):
        TTSIn(text="Hello", engine="qwen3", **extra)


def test_qwen_text_limit_and_languages():
    with pytest.raises(ValidationError, match="at most 2000"):
        TTSIn(text="a" * 2001, engine="qwen3")
    assert TTSIn(text="a" * 2000, engine="qwen3", lang="pt-br").lang == "pt"  # the service takes base codes
    assert TTSIn(text="a" * 5000).engine == "kokoro"  # Kokoro keeps its 5000-character limit


def test_no_raw_audio_input_for_cloning():
    # Cloning only names a voice profile: there is no field that takes an audio file or an asset.
    fields = set(TTSIn.model_fields)
    assert not fields & {"reference", "reference_asset_id", "audio_asset_id", "ref_audio", "audio"}
    with pytest.raises(ValidationError):
        TTSIn(text="x", engine="qwen3", voice_profile_id="not-a-uuid")


# ---------------------------------------------------------------------------- speech client


async def test_qwen_tts_request_and_provenance_headers():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            content=WAV,
            headers={
                "content-type": "audio/wav",
                "x-audio-duration": "3.5",
                "x-engine": "qwen3",
                "x-model": "Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign",
                "x-model-revision": "5ecdb67327fd37bb2e042aab12ff7391903235d3",
                "x-model-variant": "1.7b-design",
            },
        )

    async with make_client(handler) as c:
        r = await c.tts("Hi", engine="qwen3", mode="design", instruct="a calm narrator", lang="en", seed=7)
    assert seen["body"] == {
        "text": "Hi",
        "engine": "qwen3",
        "mode": "design",
        "instruct": "a calm narrator",
        "seed": 7,
        "lang": "en",
    }
    assert (r.engine, r.model, r.revision, r.variant, r.duration) == (
        "qwen3",
        "Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign",
        "5ecdb67327fd37bb2e042aab12ff7391903235d3",
        "1.7b-design",
        3.5,
    )


async def test_clone_is_multipart_with_reference_and_transcript():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["body"] = request.content
        return httpx.Response(200, content=WAV, headers={"x-engine": "qwen3"})

    async with make_client(handler) as c:
        await c.clone("Say this.", b"REFAUDIO", reference_text="the reference", lang="de")
    assert seen["path"] == "/v1/tts/clone"
    assert b"REFAUDIO" in seen["body"] and b"the reference" in seen["body"] and b"Say this." in seen["body"]


async def test_vram_short_is_a_retryable_specific_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            503,
            json={
                "detail": {"code": "vram_short", "message": "needs 5800 MB", "need_mb": 5800, "free_mb": 3000}
            },
            headers={"Retry-After": "30"},
        )

    async with make_client(handler) as c:
        with pytest.raises(SpeechVramShort) as e:
            await c.tts("Hi", engine="qwen3")
    assert e.value.retryable and isinstance(e.value, MediaUnavailable)
    assert (e.value.need_mb, e.value.free_mb) == (5800, 3000)


async def test_not_installed_and_bad_input_are_not_retryable():
    for status in (409, 422):

        def handler(request: httpx.Request, status=status) -> httpx.Response:
            return httpx.Response(status, json={"detail": "Qwen3-TTS model is not installed"})

        async with make_client(handler) as c:
            with pytest.raises(SpeechError) as e:
                await c.tts("Hi", engine="qwen3")
        assert not e.value.retryable


async def test_busy_dict_detail_is_readable():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"detail": {"code": "busy", "message": "worker restarting"}})

    async with make_client(handler) as c:
        with pytest.raises(MediaUnavailable, match="worker restarting"):
            await c.tts("Hi", engine="qwen3")
