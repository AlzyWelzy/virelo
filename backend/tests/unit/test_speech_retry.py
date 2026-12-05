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
