# SPDX-License-Identifier: AGPL-3.0-or-later
"""Voices: consent texts for voice profiles, the spoken-consent check, and Qwen3-TTS calls that coexist with
ComfyUI on the media GPU.

Consent rules (enforced here, in the API and in the database, see db/models_voice.py):

- Cloning only ever uses a voice profile, never a raw audio file. A profile holds the reference recording,
  who the voice belongs to, and the consent statement the creating user affirmed (with time and user).
- A profile is usable only once the `voice.prepare` job has checked it (`status = ready`). With a spoken
  consent recording, that job transcribes it with Whisper and requires it to match the consent phrase.
- Deleting a profile deletes its recordings; queued or later cloning jobs that name it fail.
"""

from __future__ import annotations

import asyncio
import difflib
import logging
import re
import time
import unicodedata
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal

from virelo.media.settings import get_media_settings
from virelo.media.speech import SpeechVramShort, TTSResult

log = logging.getLogger(__name__)

CONSENT_VERSION = 1
ConsentBasis = Literal["self", "permission"]

_STATEMENTS: dict[str, str] = {
    "self": (
        "I confirm that the voice in the reference recording is my own voice, {speaker}, and I agree that "
        "a synthetic copy of it may be created and used in this workspace. I understand that anyone in the "
        "workspace who can create files can generate speech with this voice, and that I can stop this by "
        "deleting the voice profile."
    ),
    "permission": (
        "I confirm that the voice in the reference recording belongs to {speaker}, that {speaker} has given "
        "me permission to create a synthetic copy of their voice and to use it in this workspace, and that I "
        "will use it only within that permission. I understand that anyone in the workspace who can create "
        "files can generate speech with this voice, and I will delete the voice profile if the permission "
        "is withdrawn."
    ),
}
_PHRASE = "I, {speaker}, agree that my voice may be used to create a synthetic voice."

# Qwen3-TTS languages (ISO 639-1); "auto" lets the model decide.
QWEN_LANGUAGES = ("auto", "en", "zh", "ja", "ko", "de", "fr", "ru", "pt", "es", "it")
QWEN_SPEAKERS = ("aiden", "ryan", "vivian", "serena", "uncle_fu", "dylan", "eric", "ono_anna", "sohee")
QWEN_MAX_TEXT = 2000  # the speech service's default SPEECH_QWEN_MAX_TEXT_CHARS


def clean_speaker(name: str) -> str:
    name = " ".join(unicodedata.normalize("NFC", name).split())
    if not name or len(name) > 200:
        raise ValueError("Say whose voice this is (1 to 200 characters).")
    if any(unicodedata.category(c).startswith("C") for c in name):
        raise ValueError("The speaker's name contains control characters.")
    return name


def consent_statement(speaker: str, basis: ConsentBasis, version: int = CONSENT_VERSION) -> str:
    if version != CONSENT_VERSION:
        raise ValueError(
            f"Unknown consent statement version {version}; the current one is {CONSENT_VERSION}."
        )
    if basis not in _STATEMENTS:
        raise ValueError("The consent basis must be 'self' or 'permission'.")
    return _STATEMENTS[basis].format(speaker=clean_speaker(speaker))


def consent_phrase(speaker: str) -> str:
    return _PHRASE.format(speaker=clean_speaker(speaker))


def consent_templates() -> dict[str, Any]:
    return {
        "version": CONSENT_VERSION,
        "statements": dict(_STATEMENTS),
        "spoken_phrase": _PHRASE,
        "require_spoken": get_media_settings().voice_require_spoken_consent,
        "min_similarity": get_media_settings().voice_consent_min_similarity,
    }


def _words(text: str) -> list[str]:
    text = unicodedata.normalize("NFKD", text.lower())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.findall(r"[\w']+", text)


def phrase_similarity(expected: str, heard: str) -> float:
    """Word-level similarity of a transcript to the expected phrase, 0..1 (1 = every word, in order)."""
    a, b = _words(expected), _words(heard)
    if not a or not b:
        return 0.0
    return round(difflib.SequenceMatcher(a=a, b=b, autojunk=False).ratio(), 3)


# ---------------------------------------------------------------------------- GPU coexistence


@dataclass
class QwenAttempt:
    attempts: int = 0
    waited_s: float = 0.0
    freed_comfyui: bool = False


async def _free_comfyui() -> bool:
    from virelo.media.comfy import ComfyClient
    from virelo.media.errors import MediaError

    try:
        async with ComfyClient() as c:
            if not await c.idle():
                return False
            await c.free_memory()
            return True
    except MediaError as e:
        log.info("could not ask ComfyUI to free memory: %s", e)
        return False


async def with_vram(
    call: Callable[[], Awaitable[TTSResult]],
    heartbeat: Callable[[str], None],
    *,
    wait_s: float | None = None,
    poll_s: float = 20.0,
    free_comfyui: Callable[[], Awaitable[bool]] | None = None,
) -> tuple[TTSResult, QwenAttempt]:
    """Run a Qwen3-TTS call; when the GPU is short of memory, free ComfyUI's cache if it is idle, then wait
    and retry until `wait_s` has passed. Re-raises SpeechVramShort (retryable) after that."""
    s = get_media_settings()
    wait_s = s.speech_qwen_wait_s if wait_s is None else wait_s
    free_comfyui = free_comfyui or _free_comfyui
    info = QwenAttempt()
    start = time.monotonic()
    while True:
        info.attempts += 1
        try:
            return await call(), info
        except SpeechVramShort as e:
            if s.speech_qwen_free_comfyui and not info.freed_comfyui and await free_comfyui():
                info.freed_comfyui = True
                heartbeat("asked ComfyUI to free GPU memory")
                await asyncio.sleep(2)
                continue
            info.waited_s = time.monotonic() - start
            if info.waited_s + poll_s > wait_s:
                raise
            heartbeat(f"waiting for GPU memory: need {e.need_mb} MB, {e.free_mb} MB free")
            await asyncio.sleep(poll_s)


def provenance(
    r: TTSResult,
    *,
    mode: str | None,
    profile: Any | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Provenance for generated speech: engine, exact model and revision, and the voice profile if cloned."""
    out: dict[str, Any] = {
        "generator": "speech",
        "job_kind": "speech.tts",
        "engine": r.engine,
        "model": r.model,
        "model_revision": r.revision,
        "model_variant": r.variant,
        "mode": mode,
        "voice_profile_id": str(profile.id) if profile is not None else None,
    }
    if profile is not None:
        out["synthetic_voice_of"] = profile.speaker_name
        out["consent_at"] = profile.consent_at.isoformat() if profile.consent_at else None
    return out | (extra or {})
