# SPDX-License-Identifier: AGPL-3.0-or-later
"""Qwen3-TTS synthesis (called by speech.tts) and the voice.prepare job that checks a new voice profile.

Jobs run with an administrative database session, so every lookup checks the workspace explicitly: a job can
only clone a voice profile of its own workspace, and only one whose check passed (`status = ready`).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel

from virelo.db import db_session
from virelo.db.models import Asset
from virelo.db.models_voice import VoiceProfile
from virelo.jobs.base import JobContext, JobFailed, job_kind
from virelo.jobs.handlers.media import TTSIn, _media_error, _stem
from virelo.media.errors import MediaError
from virelo.media.settings import get_media_settings
from virelo.media.speech import SpeechClient, Transcript
from virelo.media.voice import QWEN_LANGUAGES, phrase_similarity, provenance, with_vram
from virelo.services import storage
from virelo.services.assets import create_asset, record_usage
from virelo.services.audit import audit

REF_MIN_S, REF_MAX_S = 3.0, 60.0  # the speech service's SPEECH_CLONE_REF_*_SECONDS defaults
MAX_REF_BYTES = 50 * 1024**2


async def _recording(s, ws: uuid.UUID, asset_id: uuid.UUID | None, what: str) -> tuple[Asset, bytes]:
    a = await s.get(Asset, asset_id) if asset_id else None
    if a is None or a.workspace_id != ws:
        raise JobFailed(f"The voice profile's {what} recording has been deleted.")
    if a.size_bytes > MAX_REF_BYTES:
        raise JobFailed(f"The {what} recording is larger than {MAX_REF_BYTES // 1024**2} MB.")
    return a, await storage.get_bytes(a.storage_key)


async def load_profile(ctx: JobContext, profile_id: uuid.UUID) -> tuple[VoiceProfile, bytes, str]:
    """The profile and its reference recording, if the job may clone it."""
    async with db_session(is_admin=True) as s:
        p = await s.get(VoiceProfile, profile_id)
        if p is None or p.workspace_id != ctx.workspace_id:
            raise JobFailed("The voice profile does not exist in this workspace (it may have been deleted).")
        if p.status != "ready":
            reason = (p.verification or {}).get("reason") or ""
            raise JobFailed(
                f"The voice profile '{p.name}' cannot be used yet: its consent check is {p.status}"
                + (f" ({reason})" if reason else "")
                + "."
            )
        ref, data = await _recording(s, p.workspace_id, p.reference_asset_id, "reference")
        s.expunge(p)
    return p, data, ref.name


async def qwen_tts(ctx: JobContext, inp: TTSIn) -> dict[str, Any]:
    mode = inp.qwen_mode
    profile: VoiceProfile | None = None
    ref: bytes = b""
    ref_name = "reference.wav"
    if mode == "clone":
        assert inp.voice_profile_id is not None
        profile, ref, ref_name = await load_profile(ctx, inp.voice_profile_id)
    lang = inp.lang or (profile.language if profile else None) or None

    async def call():
        async with SpeechClient() as c:
            if mode == "clone":
                assert profile is not None
                return await c.clone(
                    inp.text,
                    ref,
                    reference_text=profile.reference_text,
                    filename=ref_name,
                    lang=lang,
                    seed=inp.seed,
                )
            return await c.tts(
                inp.text,
                engine="qwen3",
                mode="design" if mode == "design" else "preset",
                speaker=inp.speaker if mode == "preset" else None,
                instruct=inp.style if mode == "preset" else inp.voice_description,
                lang=lang,
                seed=inp.seed,
            )

    try:
        r, attempt = await with_vram(call, ctx.heartbeat)
    except MediaError as e:
        raise _media_error(e) from e

    extra: dict[str, Any] = {"lang": lang, "text_chars": len(inp.text), "seed": inp.seed}
    if mode == "preset":
        extra |= {"speaker": (inp.speaker or "aiden").lower(), "style": inp.style}
    elif mode == "design":
        extra["voice_description"] = inp.voice_description
    if attempt.freed_comfyui or attempt.attempts > 1:
        extra["gpu_wait"] = {"attempts": attempt.attempts, "freed_comfyui": attempt.freed_comfyui}
    async with db_session(is_admin=True) as s:
        if profile is not None:
            # Deleted (or reset) while the audio was being generated: discard it.
            current = await s.get(VoiceProfile, profile.id)
            if current is None or current.status != "ready":
                raise JobFailed(
                    "The voice profile was deleted while the audio was generated; nothing was saved."
                )
            current.last_used_at = datetime.now(UTC)
        a = await create_asset(
            s,
            workspace_id=ctx.workspace_id,
            created_by=ctx.user_id,
            data=r.audio,
            name=f"{inp.name or _stem(inp.text, 'speech')}.wav",
            source="generated",
            mime=r.content_type,
            provenance=provenance(r, mode=mode, profile=profile, extra=extra),
            meta={"duration_s": r.duration, **({"synthetic_voice": True} if profile else {})},
            job_id=ctx.job_id,
        )
        await record_usage(
            s,
            workspace_id=ctx.workspace_id,
            user_id=ctx.user_id,
            kind="speech_seconds",
            quantity=float(r.duration or 0),
            unit="seconds",
            gpu_seconds=float(r.processing_s or 0),
            model=(r.variant and f"qwen3-tts-{r.variant}") or r.model,
            job_id=ctx.job_id,
        )
        if profile is not None:
            await audit(
                s,
                "voice_profile.use",
                actor=ctx.user_id,
                workspace_id=ctx.workspace_id,
                target_type="voice_profile",
                target_id=profile.id,
                asset_id=str(a.id),
                job_id=str(ctx.job_id),
            )
    return {
        "asset_ids": [str(a.id)],
        "duration_s": r.duration,
        "engine": "qwen3",
        "mode": mode,
        "model": r.model,
        "model_revision": r.revision,
    }


# ---------------------------------------------------------------------------- voice.prepare


class VoicePrepareIn(BaseModel):
    voice_profile_id: uuid.UUID


async def _prepare_failed(inp: VoicePrepareIn, status: str, error: str) -> None:
    async with db_session(is_admin=True) as s:
        p = await s.get(VoiceProfile, inp.voice_profile_id)
        if p is not None and p.status == "pending":
            p.status = "failed"
            p.verification = {
                **(p.verification or {}),
                "reason": f"the check could not run ({status}): {error[:300]}",
                "checked_at": datetime.now(UTC).isoformat(),
            }
            p.updated_at = datetime.now(UTC)


@job_kind(
    "voice.prepare",
    queue="gpu1-speech",
    input_model=VoicePrepareIn,
    timeout_s=600,
    about="Check a new voice profile: reference length and transcript, and the spoken consent phrase (Whisper)",
    on_unsuccessful=_prepare_failed,
    direct=False,
)
async def voice_prepare(ctx: JobContext, inp: VoicePrepareIn) -> dict:
    async with db_session(is_admin=True) as s:
        p = await s.get(VoiceProfile, inp.voice_profile_id)
        if p is None or p.workspace_id != ctx.workspace_id:
            raise JobFailed("The voice profile was deleted.")
        ref_asset, ref = await _recording(s, p.workspace_id, p.reference_asset_id, "reference")
        spoken: tuple[Asset, bytes] | None = None
        if p.spoken_consent_asset_id:
            spoken = await _recording(s, p.workspace_id, p.spoken_consent_asset_id, "consent")
        phrase, ref_text, language = p.spoken_consent_phrase, p.reference_text, p.language
    check: dict[str, Any] = {}
    reason = ""
    try:
        async with SpeechClient() as c:
            # Whisper, whatever the server's default engine: it is resident, so this does not swap the Qwen
            # worker between Qwen3-ASR and the clone model it is about to load, and the consent similarity
            # threshold was calibrated on Whisper transcripts.
            t = await c.asr(ref, filename=ref_asset.name, language=language or None, engine="whisper")
            assert isinstance(t, Transcript)
            ctx.heartbeat("reference transcribed")
            check["reference_duration_s"] = round(t.duration, 2)
            check["reference_language"] = t.language
            if not ref_text.strip():
                ref_text = t.text.strip()
                check["reference_transcribed"] = True
            if t.duration < REF_MIN_S:
                reason = f"the reference recording is {t.duration:.1f}s; it must be at least {REF_MIN_S:.0f}s"
            elif t.duration > REF_MAX_S:
                reason = f"the reference recording is {t.duration:.0f}s; it must be at most {REF_MAX_S:.0f}s"
            elif not t.text.strip():
                reason = "no speech was heard in the reference recording"
            if spoken is not None and not reason:
                # The consent phrase is English whatever language the voice speaks: forcing Whisper to the
                # profile's language would translate or garble it and fail an honest recording.
                heard = await c.asr(spoken[1], filename=spoken[0].name, language="en", engine="whisper")
                assert isinstance(heard, Transcript)
                score = phrase_similarity(phrase, heard.text)
                need = get_media_settings().voice_consent_min_similarity
                check["spoken_consent"] = {
                    "transcript": heard.text.strip()[:500],
                    "similarity": score,
                    "required": need,
                    "passed": score >= need,
                }
                if score < need:
                    reason = (
                        f"the consent recording does not say the consent phrase (similarity {score:.2f}, "
                        f"{need:.2f} required)"
                    )
    except MediaError as e:
        raise _media_error(e) from e
    check["checked_at"] = datetime.now(UTC).isoformat()
    if reason:
        check["reason"] = reason
    status = "failed" if reason else "ready"
    async with db_session(is_admin=True) as s:
        p = await s.get(VoiceProfile, inp.voice_profile_id)
        if p is None:
            raise JobFailed("The voice profile was deleted during the check.")
        p.status = status
        p.verification = check
        p.reference_text = ref_text[:2000]
        detected = (check.get("reference_language") or "").lower()
        if not p.language and detected in QWEN_LANGUAGES:
            p.language = detected
        p.updated_at = datetime.now(UTC)
        await audit(
            s,
            "voice_profile.verify",
            actor=ctx.user_id,
            workspace_id=ctx.workspace_id,
            target_type="voice_profile",
            target_id=p.id,
            status=status,
            reason=reason,
            spoken_consent=bool(spoken),
        )
    return {"status": status, "reason": reason, "voice_profile_id": str(inp.voice_profile_id)}
