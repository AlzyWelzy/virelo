# SPDX-License-Identifier: AGPL-3.0-or-later
"""Speech jobs retried after a lost worker return what the earlier attempt stored, instead of generating,
storing and counting it again."""

from __future__ import annotations

import contextlib
import uuid
from types import SimpleNamespace

from virelo.jobs import handlers  # noqa: F401  (registers kinds)
from virelo.jobs.base import JobContext
from virelo.jobs.handlers import media
from virelo.media.speech import Segment, to_srt


def _ctx() -> JobContext:
    return JobContext(
        job_id=uuid.uuid4(), workspace_id=uuid.uuid4(), user_id=uuid.uuid4(), kind="speech.tts", input={}
    )


class _Boom:
    """A speech client that must not be used."""

    async def __aenter__(self):
        raise AssertionError("the speech service was called again")

    async def __aexit__(self, *a):
        return False


async def test_tts_retry_returns_the_stored_file(monkeypatch):
    aid = str(uuid.uuid4())

    async def files(ctx):
        return [{"id": aid, "name": "hello.wav", "meta": {"duration_s": 1.5}, "storage_key": "k",
                 "provenance": {"engine": "qwen3", "mode": "design", "model": "Qwen/x", "model_revision": "r"}}]  # fmt: skip

    monkeypatch.setattr(media, "_job_files", files)
    monkeypatch.setattr(media, "SpeechClient", _Boom)
    out = await media.speech_tts(_ctx(), media.TTSIn(text="hello"))
    assert out == {"asset_ids": [aid], "duration_s": 1.5, "engine": "qwen3", "mode": "design",
                   "model": "Qwen/x", "model_revision": "r"}  # fmt: skip


async def test_kokoro_retry_returns_the_stored_file(monkeypatch):
    aid = str(uuid.uuid4())

    async def files(ctx):
        return [{"id": aid, "name": "a.wav", "meta": {"duration_s": 2.0}, "storage_key": "k",
                 "provenance": {"engine": "kokoro"}}]  # fmt: skip

    monkeypatch.setattr(media, "_job_files", files)
    monkeypatch.setattr(media, "SpeechClient", _Boom)
    assert await media.speech_tts(_ctx(), media.TTSIn(text="hi")) == {"asset_ids": [aid], "duration_s": 2.0}


async def test_transcribe_retry_returns_the_stored_files(monkeypatch):
    ids = [str(uuid.uuid4()) for _ in range(3)]
    src = SimpleNamespace(id=uuid.uuid4(), name="talk.wav")

    async def files(ctx):
        meta = {"duration_s": 9.0, "language": "en"}
        return [{"id": i, "name": f"talk.{e}", "meta": meta, "provenance": {}, "storage_key": f"k.{e}"}
                for i, e in zip(ids, ("srt", "txt", "vtt"), strict=True)]  # fmt: skip

    async def input_asset(ctx, asset_id, kinds, limit):
        return src, b"RIFF"

    read = []

    async def get_bytes(key, max_bytes=None):
        read.append(key)
        return b"hello world"

    monkeypatch.setattr(media, "_job_files", files)
    monkeypatch.setattr(media, "_input_asset", input_asset)
    monkeypatch.setattr(media.storage, "get_bytes", get_bytes)
    monkeypatch.setattr(media, "SpeechClient", _Boom)
    out = await media.speech_transcribe(_ctx(), media.TranscribeIn(audio_asset_id=uuid.uuid4()))
    assert out == {"asset_ids": ids, "language": "en", "duration_s": 9.0, "text": "hello world"}
    assert read == ["k.txt"]


async def test_job_files_are_found_by_job(monkeypatch):
    ctx = _ctx()
    rows = [
        SimpleNamespace(id=uuid.uuid4(), name="a.wav", meta={"duration_s": 1}, provenance={}, storage_key="k")
    ]
    queries = []

    class _Scalars:
        def __init__(self, r):
            self.r = r

        def all(self):
            return self.r

    class S:
        async def scalars(self, q):
            queries.append(str(q.compile(compile_kwargs={"literal_binds": True})))
            return _Scalars(rows)

    @contextlib.asynccontextmanager
    async def db(*a, **kw):
        yield S()

    monkeypatch.setattr(media, "db_session", db)
    assert [f["id"] for f in await media._job_files(ctx)] == [str(rows[0].id)]
    assert str(ctx.job_id).replace("-", "") in queries[0].replace("-", "")
    rows.clear()
    assert await media._job_files(ctx) == []


async def test_first_attempt_still_generates(monkeypatch):
    calls = []

    async def files(ctx):
        return []

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def tts(self, *a, **kw):
            calls.append(a)
            raise media.MediaError("down", retryable=True)

    monkeypatch.setattr(media, "_job_files", files)
    monkeypatch.setattr(media, "SpeechClient", Client)
    try:
        await media.speech_tts(_ctx(), media.TTSIn(text="hello"))
    except media.MediaError:
        pass
    assert calls, "the first attempt must call the speech service"


async def test_transcribe_calls_the_speech_service_once_and_attributes_the_engine(monkeypatch):
    src = SimpleNamespace(id=uuid.uuid4(), name="talk.mp3")
    calls, stored, usage = [], [], []

    async def files(ctx):
        return []

    async def input_asset(ctx, asset_id, kinds, limit):
        return src, b"ID3"

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def asr(self, data, **kw):
            calls.append(kw)
            return media.Transcript(
                text="नमस्ते दुनिया",
                language="hi",
                duration=3.0,
                segments=[Segment(0.0, 1.2, "नमस्ते"), Segment(1.5, 3.0, "दुनिया")],
                processing_s=0.5,
                engine="whisper",
                fallback="VramShort: not enough free GPU memory",
            )

    @contextlib.asynccontextmanager
    async def db(*a, **kw):
        yield None

    async def create_asset(s, **kw):
        stored.append(kw)
        return SimpleNamespace(id=uuid.uuid4())

    async def record_usage(s, **kw):
        usage.append(kw)

    monkeypatch.setattr(media, "_job_files", files)
    monkeypatch.setattr(media, "_input_asset", input_asset)
    monkeypatch.setattr(media, "SpeechClient", Client)
    monkeypatch.setattr(media, "db_session", db)
    monkeypatch.setattr(media, "create_asset", create_asset)
    monkeypatch.setattr(media, "record_usage", record_usage)
    inp = media.TranscribeIn(audio_asset_id=uuid.uuid4(), engine="qwen3")
    out = await media.speech_transcribe(_ctx(), inp)
    assert len(calls) == 1 and calls[0]["engine"] == "qwen3"
    assert [a["name"] for a in stored] == ["talk.txt", "talk.srt", "talk.vtt"]
    body = {a["name"]: a["data"].decode() for a in stored}
    assert body["talk.srt"] == to_srt([Segment(0.0, 1.2, "नमस्ते"), Segment(1.5, 3.0, "दुनिया")])
    assert body["talk.vtt"].startswith("WEBVTT\n\n00:00:00.000 --> 00:00:01.200\nनमस्ते\n")
    # Qwen3-ASR was asked for but Whisper ran: the provenance and usage say so.
    prov = stored[0]["provenance"]
    assert prov["model"] == "whisper-large-v3-turbo" and prov["fallback"].startswith("VramShort")
    assert usage[0]["model"] == "whisper-large-v3-turbo" and usage[0]["quantity"] == 3.0
    assert out["language"] == "hi" and len(out["asset_ids"]) == 3


async def test_transcribe_without_subtitles_stores_text_only(monkeypatch):
    stored = []

    async def files(ctx):
        return []

    async def input_asset(ctx, asset_id, kinds, limit):
        return SimpleNamespace(id=uuid.uuid4(), name="a.wav"), b"RIFF"

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def asr(self, data, **kw):
            return media.Transcript(text="hi", language="en", duration=1.0, engine="qwen3")

    @contextlib.asynccontextmanager
    async def db(*a, **kw):
        yield None

    async def create_asset(s, **kw):
        stored.append(kw)
        return SimpleNamespace(id=uuid.uuid4())

    async def record_usage(s, **kw):
        assert kw["model"] == "qwen3-asr-1.7b"

    for name, fn in [("_job_files", files), ("_input_asset", input_asset), ("SpeechClient", Client),
                     ("db_session", db), ("create_asset", create_asset), ("record_usage", record_usage)]:  # fmt: skip
        monkeypatch.setattr(media, name, fn)
    await media.speech_transcribe(_ctx(), media.TranscribeIn(audio_asset_id=uuid.uuid4(), subtitles=False))
    assert [a["name"] for a in stored] == ["a.txt"]
    assert stored[0]["provenance"]["model"] == "qwen3-asr-1.7b" and "fallback" not in stored[0]["provenance"]
