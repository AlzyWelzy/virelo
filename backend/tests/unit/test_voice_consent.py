# SPDX-License-Identifier: AGPL-3.0-or-later
"""Voice profiles: consent texts and checks, consent enforcement in jobs and the API, provenance of generated
speech, and waiting for GPU memory next to ComfyUI. No database or services: sessions and clients are fakes."""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException

from virelo.db.models import Asset
from virelo.db.models_voice import VoiceProfile
from virelo.jobs.base import JobContext, JobFailed
from virelo.jobs.handlers import voice as vh
from virelo.jobs.handlers.media import TTSIn
from virelo.media import voice as mv
from virelo.media.speech import SpeechVramShort, Transcript, TTSResult

WS, OTHER_WS, USER = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()


# ---------------------------------------------------------------------------- consent texts


def test_consent_statements_name_the_speaker_and_the_basis():
    own = mv.consent_statement("Ada Lovelace", "self")
    other = mv.consent_statement("  Ada   Lovelace ", "permission")
    assert "my own voice, Ada Lovelace" in own
    assert "belongs to Ada Lovelace" in other and "given me permission" in other
    assert "deleting the voice profile" in own and "delete the voice profile" in other
    with pytest.raises(ValueError):
        mv.consent_statement("Ada", "self", version=99)
    with pytest.raises(ValueError):
        mv.consent_statement("", "self")
    with pytest.raises(ValueError):
        mv.consent_statement("Ada\x00", "self")
    assert mv.consent_phrase("Ada") == "I, Ada, agree that my voice may be used to create a synthetic voice."


def test_phrase_similarity():
    phrase = mv.consent_phrase("Ada Lovelace")
    assert (
        mv.phrase_similarity(
            phrase, " i, Ada Lovelace agree that my voice may be used to create a synthetic voice"
        )
        == 1.0
    )
    close = mv.phrase_similarity(
        phrase, "I Ada Lovelace agree my voice may be used to create synthetic voice."
    )
    assert 0.8 <= close < 1.0
    assert mv.phrase_similarity(phrase, "Hello, this is a completely different sentence.") < 0.3
    assert mv.phrase_similarity(phrase, "") == 0.0


# ---------------------------------------------------------------------------- fakes


class FakeSession:
    def __init__(self, rows: dict[uuid.UUID, Any]) -> None:
        self.rows = rows

    async def get(self, model, key):
        obj = self.rows.get(key)
        return obj if obj is not None and isinstance(obj, model) else None

    def expunge(self, obj) -> None:
        pass


def patch_db(monkeypatch, rows):
    @asynccontextmanager
    async def fake_db(*_a, **_k):
        yield FakeSession(rows)

    monkeypatch.setattr(vh, "db_session", fake_db)


def profile(**kw) -> VoiceProfile:
    ref = Asset(
        id=uuid.uuid4(), workspace_id=kw.get("workspace_id", WS), kind="audio", name="ref.wav", mime="audio/wav",
        size_bytes=10, storage_key="ws/ref.wav", provenance={}, meta={},
    )  # fmt: skip
    p = VoiceProfile(
        id=uuid.uuid4(),
        workspace_id=WS,
        name="Narrator",
        speaker_name="Ada Lovelace",
        consent_basis="self",
        consent_statement=mv.consent_statement("Ada Lovelace", "self"),
        consent_version=1,
        consent_at=datetime(2026, 12, 1, tzinfo=UTC),
        consented_by=USER,
        reference_asset_id=ref.id,
        reference_text="the reference text",
        language="en",
        spoken_consent_phrase="",
        status="ready",
        verification={},
    )
    for k, v in kw.items():
        setattr(p, k, v)
    return p, ref


def ctx() -> JobContext:
    c = JobContext(job_id=uuid.uuid4(), workspace_id=WS, user_id=USER, kind="speech.tts", input={})
    c.heartbeat = lambda note="": None  # type: ignore[method-assign]
    return c


@pytest.fixture
def stored(monkeypatch):
    out: dict[str, list] = {"assets": [], "usage": [], "audit": []}

    async def fake_create_asset(s, **kw):
        out["assets"].append(kw)
        return SimpleNamespace(id=uuid.uuid4(), **kw)

    async def fake_usage(s, **kw):
        out["usage"].append(kw)

    async def fake_audit(s, action, **kw):
        out["audit"].append((action, kw))

    async def fake_get_bytes(key):
        return b"RIFF-reference"

    monkeypatch.setattr(vh, "create_asset", fake_create_asset)
    monkeypatch.setattr(vh, "record_usage", fake_usage)
    monkeypatch.setattr(vh, "audit", fake_audit)
    monkeypatch.setattr(vh.storage, "get_bytes", fake_get_bytes)
    return out


class FakeSpeech:
    calls: list[tuple[str, dict]] = []
    transcripts: list[Transcript] = []

    def __init__(self, *a, **k) -> None:
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    async def clone(self, text, reference, **kw):
        FakeSpeech.calls.append(("clone", {"text": text, "reference": reference, **kw}))
        return TTSResult(
            b"WAV", "audio/wav", 2.0, 0.5, "qwen3", "Qwen/Qwen3-TTS-12Hz-1.7B-Base", "fd4b2543", "1.7b-clone"
        )

    async def tts(self, text, **kw):
        FakeSpeech.calls.append(("tts", {"text": text, **kw}))
        return TTSResult(
            b"WAV",
            "audio/wav",
            2.0,
            0.5,
            "qwen3",
            "Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign",
            "5ecdb673",
            "1.7b-design",
        )

    async def asr(self, audio, **kw):
        FakeSpeech.calls.append(("asr", kw))
        return FakeSpeech.transcripts.pop(0)


@pytest.fixture
def speech(monkeypatch):
    FakeSpeech.calls, FakeSpeech.transcripts = [], []
    monkeypatch.setattr(vh, "SpeechClient", FakeSpeech)
    return FakeSpeech


# ---------------------------------------------------------------------------- consent enforcement in jobs


async def test_clone_refuses_a_profile_of_another_workspace(monkeypatch, stored, speech):
    p, ref = profile(workspace_id=OTHER_WS)
    patch_db(monkeypatch, {p.id: p, ref.id: ref})
    with pytest.raises(JobFailed, match="does not exist in this workspace"):
        await vh.qwen_tts(ctx(), TTSIn(text="Hi", engine="qwen3", voice_profile_id=p.id))
    assert speech.calls == [] and stored["assets"] == []


@pytest.mark.parametrize("status", ["pending", "failed"])
async def test_clone_refuses_an_unverified_profile(monkeypatch, stored, speech, status):
    p, ref = profile(status=status, verification={"reason": "the consent recording does not match"})
    patch_db(monkeypatch, {p.id: p, ref.id: ref})
    with pytest.raises(JobFailed, match=f"consent check is {status}"):
        await vh.qwen_tts(ctx(), TTSIn(text="Hi", engine="qwen3", voice_profile_id=p.id))
    assert speech.calls == []


async def test_clone_refuses_a_deleted_profile_or_recording(monkeypatch, stored, speech):
    patch_db(monkeypatch, {})
    with pytest.raises(JobFailed, match="may have been deleted"):
        await vh.qwen_tts(ctx(), TTSIn(text="Hi", engine="qwen3", voice_profile_id=uuid.uuid4()))
    p, _ref = profile()
    patch_db(monkeypatch, {p.id: p})  # the reference file is gone
    with pytest.raises(JobFailed, match="recording has been deleted"):
        await vh.qwen_tts(ctx(), TTSIn(text="Hi", engine="qwen3", voice_profile_id=p.id))
    assert speech.calls == []


async def test_clone_records_provenance_and_audits_use(monkeypatch, stored, speech):
    p, ref = profile()
    patch_db(monkeypatch, {p.id: p, ref.id: ref})
    out = await vh.qwen_tts(ctx(), TTSIn(text="Hello there.", engine="qwen3", voice_profile_id=p.id, seed=4))
    kind, call = speech.calls[0]
    assert kind == "clone" and call["reference"] == b"RIFF-reference"
    assert call["reference_text"] == "the reference text" and call["lang"] == "en" and call["seed"] == 4
    prov = stored["assets"][0]["provenance"]
    assert prov["engine"] == "qwen3" and prov["mode"] == "clone"
    assert prov["model"] == "Qwen/Qwen3-TTS-12Hz-1.7B-Base" and prov["model_revision"] == "fd4b2543"
    assert prov["voice_profile_id"] == str(p.id) and prov["synthetic_voice_of"] == "Ada Lovelace"
    assert prov["consent_at"].startswith("2026-12-01")
    assert stored["assets"][0]["meta"]["synthetic_voice"] is True
    assert stored["audit"][0][0] == "voice_profile.use" and stored["audit"][0][1]["target_id"] == p.id
    assert p.last_used_at is not None
    assert out["engine"] == "qwen3" and out["model_revision"] == "fd4b2543"


async def test_profile_deleted_during_generation_discards_the_audio(monkeypatch, stored, speech):
    p, ref = profile()
    rows = {p.id: p, ref.id: ref}
    patch_db(monkeypatch, rows)
    real_clone = FakeSpeech.clone

    async def clone_then_delete(self, text, reference, **kw):
        rows.pop(p.id)
        return await real_clone(self, text, reference, **kw)

    monkeypatch.setattr(FakeSpeech, "clone", clone_then_delete)
    with pytest.raises(JobFailed, match="deleted while the audio was generated"):
        await vh.qwen_tts(ctx(), TTSIn(text="Hi", engine="qwen3", voice_profile_id=p.id))
    assert stored["assets"] == []


async def test_design_provenance(monkeypatch, stored, speech):
    patch_db(monkeypatch, {})
    await vh.qwen_tts(ctx(), TTSIn(text="Hi", engine="qwen3", voice_description="an old sailor", lang="en"))
    kind, call = speech.calls[0]
    assert kind == "tts" and call["mode"] == "design" and call["instruct"] == "an old sailor"
    prov = stored["assets"][0]["provenance"]
    assert prov["voice_profile_id"] is None and prov["voice_description"] == "an old sailor"
    assert prov["model_revision"] == "5ecdb673" and prov["model_variant"] == "1.7b-design"
    assert stored["audit"] == []


# ---------------------------------------------------------------------------- voice.prepare


def tr(text: str, duration: float = 6.0) -> Transcript:
    return Transcript(text=text, language="en", duration=duration)


async def test_prepare_passes_with_matching_spoken_consent(monkeypatch, stored, speech):
    p, ref = profile(status="pending", reference_text="", language="")
    consent = Asset(id=uuid.uuid4(), workspace_id=WS, name="c.webm", size_bytes=5, storage_key="ws/c.webm")
    p.spoken_consent_asset_id = consent.id
    p.spoken_consent_phrase = mv.consent_phrase("Ada Lovelace")
    patch_db(monkeypatch, {p.id: p, ref.id: ref, consent.id: consent})
    speech.transcripts = [
        tr("Hello, this is Ada."),
        tr("I, Ada Lovelace, agree that my voice may be used to create a synthetic voice."),
    ]
    out = await vh.voice_prepare(ctx(), vh.VoicePrepareIn(voice_profile_id=p.id))
    assert out["status"] == "ready" and p.status == "ready"
    assert p.reference_text == "Hello, this is Ada." and p.language == "en"
    assert p.verification["spoken_consent"]["passed"] is True
    assert stored["audit"][0][0] == "voice_profile.verify"


async def test_prepare_fails_when_the_phrase_does_not_match(monkeypatch, stored, speech):
    p, ref = profile(status="pending")
    consent = Asset(id=uuid.uuid4(), workspace_id=WS, name="c.wav", size_bytes=5, storage_key="ws/c.wav")
    p.spoken_consent_asset_id = consent.id
    p.spoken_consent_phrase = mv.consent_phrase("Ada Lovelace")
    patch_db(monkeypatch, {p.id: p, ref.id: ref, consent.id: consent})
    speech.transcripts = [tr("Reference speech."), tr("Totally unrelated words here.")]
    out = await vh.voice_prepare(ctx(), vh.VoicePrepareIn(voice_profile_id=p.id))
    assert out["status"] == "failed" and p.status == "failed"
    assert "does not say the consent phrase" in p.verification["reason"]


@pytest.mark.parametrize(("duration", "reason"), [(1.5, "at least 3s"), (75.0, "at most 60s")])
async def test_prepare_checks_reference_length(monkeypatch, stored, speech, duration, reason):
    p, ref = profile(status="pending")
    patch_db(monkeypatch, {p.id: p, ref.id: ref})
    speech.transcripts = [tr("words", duration)]
    await vh.voice_prepare(ctx(), vh.VoicePrepareIn(voice_profile_id=p.id))
    assert p.status == "failed" and reason in p.verification["reason"]


async def test_prepare_that_cannot_run_marks_the_profile_failed(monkeypatch):
    p, _ref = profile(status="pending")
    patch_db(monkeypatch, {p.id: p})
    await vh._prepare_failed(vh.VoicePrepareIn(voice_profile_id=p.id), "failed", "speech service down")
    assert p.status == "failed" and "could not run" in p.verification["reason"]


# ---------------------------------------------------------------------------- GPU memory


def _short() -> SpeechVramShort:
    return SpeechVramShort("short", need_mb=5800, free_mb=3000, status=503)


async def test_with_vram_frees_idle_comfyui_once_then_succeeds(monkeypatch):
    monkeypatch.setattr(mv.asyncio, "sleep", _no_sleep)
    calls = {"n": 0, "freed": 0}

    async def call():
        calls["n"] += 1
        if calls["n"] == 1:
            raise _short()
        return "ok"

    async def free():
        calls["freed"] += 1
        return True

    result, info = await mv.with_vram(call, lambda _n: None, wait_s=60, free_comfyui=free)
    assert result == "ok" and info.freed_comfyui and info.attempts == 2 and calls["freed"] == 1


async def test_with_vram_gives_up_with_a_retryable_error(monkeypatch):
    monkeypatch.setattr(mv.asyncio, "sleep", _no_sleep)
    notes: list[str] = []

    async def call():
        raise _short()

    async def busy_comfyui():
        return False

    with pytest.raises(SpeechVramShort) as e:
        await mv.with_vram(call, notes.append, wait_s=0, free_comfyui=busy_comfyui)
    assert e.value.retryable


async def _no_sleep(_s: float) -> None:
    return None


# ---------------------------------------------------------------------------- API refusals


async def _create(**kw):
    from virelo.api.routers import voice as router

    args: dict[str, Any] = dict(
        ws_id=WS,
        request=SimpleNamespace(headers={}, client=None),
        name="Narrator",
        speaker_name="Ada",
        consent_basis="self",
        consent_affirmed=True,
        consent_version=mv.CONSENT_VERSION,
        reference=None,
        reference_text="",
        description="",
        language="",
        spoken_consent=None,
        p=SimpleNamespace(user=SimpleNamespace(id=USER)),
    )
    args.update(kw)
    return await router.create_profile(**args)


async def test_api_refuses_a_profile_without_affirmed_consent():
    with pytest.raises(HTTPException) as e:
        await _create(consent_affirmed=False)
    assert e.value.status_code == 422 and "consent" in e.value.detail


async def test_api_refuses_an_outdated_consent_statement():
    with pytest.raises(HTTPException) as e:
        await _create(consent_version=mv.CONSENT_VERSION + 1)
    assert e.value.status_code == 409


async def test_api_can_require_a_spoken_consent_recording(monkeypatch):
    from virelo.media.settings import get_media_settings

    monkeypatch.setattr(get_media_settings(), "voice_require_spoken_consent", True)
    with pytest.raises(HTTPException) as e:
        await _create()
    assert e.value.status_code == 422 and "consent phrase" in e.value.detail


async def test_api_rejects_bad_language_and_speaker():
    with pytest.raises(HTTPException) as e:
        await _create(language="tlh")
    assert e.value.status_code == 422
    with pytest.raises(HTTPException) as e:
        await _create(speaker_name="\x07")
    assert e.value.status_code == 422
