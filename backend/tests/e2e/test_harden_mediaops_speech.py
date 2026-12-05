# SPDX-License-Identifier: AGPL-3.0-or-later
"""Speech and voice edge cases from the hardening pass. Tiny GPU 1 jobs, one at a time.

Run with:  infrastructure/tests/e2e.sh tests/e2e/test_harden_mediaops_speech.py
"""

from __future__ import annotations

import io
import math
import struct
import wave

import pytest

from tests.e2e.test_harden_mediaops import admin_client, wait_job
from tests.e2e.test_m1_flow import owner_db, reset_rate_limits, signup_and_activate  # noqa: F401
from tests.e2e.test_voice import create_profile


def wav(seconds: float, rate: int = 16000, channels: int = 1, tone: bool = False) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = b"".join(
            struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * i / rate)) if tone else 0) * channels
            for i in range(int(seconds * rate))
        )
        w.writeframes(frames)
    return buf.getvalue()


@pytest.fixture(scope="module")
def env(owner_db):  # noqa: F811
    admin = admin_client(owner_db)
    _, alice = signup_and_activate(owner_db, admin, "alice")
    ws = alice.get("/api/auth/me").json()["workspaces"][0]["id"]
    return alice, ws


def _submit(c, ws, inp):
    return c.post(f"/api/workspaces/{ws}/jobs", json={"kind": "speech.tts", "input": inp})


def test_tts_input_edges_are_refused_up_front(env):
    alice, ws = env
    for inp in (
        {"text": "   "},
        {"text": "x", "engine": "qwen3", "speaker": "aiden", "voice_description": "a calm voice"},
        {"text": "x", "engine": "qwen3", "speaker": "nobody"},
        {"text": "x", "engine": "qwen3", "lang": "xx"},
        {"text": "x", "engine": "qwen3", "style": "warm", "voice_description": "calm"},
        {"text": "x", "speed": 0},
        {"text": "x", "speed": 3},
        {"text": "x" * 5001},
        {"text": "x" * 2001, "engine": "qwen3"},
    ):
        r = _submit(alice, ws, inp)
        assert r.status_code == 422, (inp, r.status_code, r.text[:200])


def test_kokoro_emoji_only_and_unknown_language_fail_clearly(env):
    alice, ws = env
    r = _submit(alice, ws, {"text": "🎉🎉🎉"})
    if r.status_code == 409:
        pytest.skip("speech is off on this installation")
    assert r.status_code == 201, r.text
    j = wait_job(alice, r.json()["id"], 300)
    # Either a real (short) clip or a clear failure: never a stuck job or an empty "success".
    if j["status"] == "succeeded":
        assert j["output"]["duration_s"] > 0, j
    else:
        assert j["status"] == "failed" and j["error"], j
    r = _submit(alice, ws, {"text": "Hello", "lang": "klingon"})
    assert r.status_code in (201, 422), r.text
    if r.status_code == 201:
        j = wait_job(alice, r.json()["id"], 300)
        assert j["status"] == "failed" and "language" in j["error"].lower(), j


def test_transcribing_silence_and_non_audio(env):
    alice, ws = env
    a = alice.post(
        f"/api/workspaces/{ws}/assets", files={"file": ("silence.wav", wav(2.0), "audio/wav")}
    ).json()
    r = alice.post(
        f"/api/workspaces/{ws}/jobs", json={"kind": "speech.transcribe", "input": {"audio_asset_id": a["id"]}}
    )
    assert r.status_code == 201, r.text
    j = wait_job(alice, r.json()["id"], 300)
    assert j["status"] in ("succeeded", "failed"), j
    if j["status"] == "failed":
        assert j["error"], j
    # A text file is not audio: refused by the job with a clear reason.
    t = alice.post(
        f"/api/workspaces/{ws}/assets", files={"file": ("notes.txt", b"hello", "text/plain")}
    ).json()
    r = alice.post(
        f"/api/workspaces/{ws}/jobs", json={"kind": "speech.transcribe", "input": {"audio_asset_id": t["id"]}}
    )
    if r.status_code == 201:
        j = wait_job(alice, r.json()["id"], 120)
        assert j["status"] == "failed" and "audio" in j["error"], j
    else:
        assert r.status_code in (400, 422), r.text


@pytest.mark.parametrize(
    "name,data",
    [
        ("not audio", b"this is not audio" * 100),
        ("empty", b""),
        ("too short", None),  # 1 s of tone
    ],
)
def test_voice_profile_reference_edges(env, name, data):
    alice, ws = env
    ref = wav(1.0, tone=True) if data is None else data
    r = create_profile(alice, ws, reference=ref)
    if r.status_code == 201:  # accepted for the background check: it must end failed, not ready or stuck
        from tests.e2e.test_voice import wait_profile

        v = wait_profile(alice, r.json()["id"], 300)
        assert v["status"] == "failed", (name, v)
        alice.delete(f"/api/voice-profiles/{v['id']}")
    else:
        assert r.status_code in (400, 413, 415, 422), (name, r.status_code, r.text[:200])
