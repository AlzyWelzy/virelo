# SPDX-License-Identifier: AGPL-3.0-or-later
"""Voices API: TTS engines and voice profiles (consented reference recordings for Qwen3-TTS cloning).

Voice profiles are workspace data under row-level security: members read them, owners/admins/members create
and delete them, viewers only read; profiles of workspaces the caller is not in are 404. Creating a profile
requires affirming a consent statement; the statement, its time and the user are stored with the profile and
in the audit log, and a `voice.prepare` job checks the recordings before the profile can be cloned.
Speech itself is generated with `speech.tts` jobs (`engine: "qwen3"`, `voice_profile_id`).
"""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select

from virelo.api.deps import Principal, client_ip, current_principal
from virelo.api.routers.workspaces import WRITERS, my_role
from virelo.config import get_settings
from virelo.db import db_session
from virelo.db.models import Asset
from virelo.db.models_voice import VoiceProfile
from virelo.jobs.base import KINDS, kind_available
from virelo.jobs.service import create_job
from virelo.media.errors import MediaError
from virelo.media.settings import get_media_settings
from virelo.media.speech import SpeechClient
from virelo.media.voice import (
    CONSENT_VERSION,
    QWEN_LANGUAGES,
    clean_speaker,
    consent_phrase,
    consent_statement,
    consent_templates,
)
from virelo.services import storage
from virelo.services.assets import create_asset
from virelo.services.audit import audit
from virelo.services.files import kind_of, sniff

router = APIRouter(tags=["voice"])

MAX_RECORDING = 50 * 1024**2
MAX_PROFILES = 100  # per workspace
_engines: tuple[float, dict[str, Any]] | None = None


def _now() -> datetime:
    return datetime.now(UTC)


def _url(asset_id: uuid.UUID | None) -> str | None:
    return f"/api/assets/{asset_id}/content" if asset_id else None


def profile_out(v: VoiceProfile) -> dict[str, Any]:
    return {
        "id": str(v.id),
        "workspace_id": str(v.workspace_id),
        "name": v.name,
        "description": v.description,
        "speaker_name": v.speaker_name,
        "consent": {
            "basis": v.consent_basis,
            "statement": v.consent_statement,
            "version": v.consent_version,
            "at": v.consent_at.isoformat() if v.consent_at else None,
            "by": str(v.consented_by) if v.consented_by else None,
        },
        "reference": {
            "asset_id": str(v.reference_asset_id) if v.reference_asset_id else None,
            "url": _url(v.reference_asset_id),
            "text": v.reference_text,
        },
        "spoken_consent": (
            {
                "asset_id": str(v.spoken_consent_asset_id) if v.spoken_consent_asset_id else None,
                "url": _url(v.spoken_consent_asset_id),
                "phrase": v.spoken_consent_phrase,
            }
            if v.spoken_consent_phrase
            else None
        ),
        "language": v.language,
        "status": v.status,
        "usable": v.status == "ready" and v.reference_asset_id is not None,
        "verification": v.verification or {},
        "created_by": str(v.created_by) if v.created_by else None,
        "created_at": v.created_at.isoformat() if v.created_at else None,
        "updated_at": v.updated_at.isoformat() if v.updated_at else None,
        "last_used_at": v.last_used_at.isoformat() if v.last_used_at else None,
    }


async def _writable(s, ws_id: uuid.UUID, p: Principal) -> None:
    if await my_role(s, ws_id, p.user.id) not in WRITERS:
        raise HTTPException(403, "Viewers can't create or change voice profiles.")


async def _profile(s, profile_id: uuid.UUID) -> VoiceProfile:
    v = await s.get(VoiceProfile, profile_id)  # RLS: other workspaces' profiles are not found
    if v is None:
        raise HTTPException(404, "Voice profile not found")
    return v


def _lang(value: str | None) -> str:
    v = (value or "").strip().lower()
    if v and v not in QWEN_LANGUAGES:
        raise HTTPException(422, f"language must be one of {list(QWEN_LANGUAGES)}")
    return "" if v == "auto" else v


async def _read_recording(f: UploadFile, what: str) -> tuple[bytes, str, str]:
    data = await f.read(MAX_RECORDING + 1)
    if len(data) > MAX_RECORDING:
        raise HTTPException(413, f"The {what} recording is larger than {MAX_RECORDING // 1024**2} MB.")
    if not data:
        raise HTTPException(422, f"The {what} recording is empty.")
    name = (f.filename or f"{what}.wav")[:200]
    mime = sniff(data[:8192], name)
    if kind_of(mime) not in ("audio", "video"):
        raise HTTPException(422, f"The {what} recording must be an audio file (got {mime}).")
    return data, name, mime


# ---------------------------------------------------------------------------- engines and consent


@router.get("/voice/engines")
async def engines(p: Principal = Depends(current_principal)) -> dict:
    """What the speech service offers: Kokoro, and Qwen3-TTS speakers, languages and installed modes."""
    global _engines
    if get_settings().gpu_count <= 0:
        raise HTTPException(409, "Speech needs a GPU, and this installation runs in CPU mode.")
    if _engines is None or time.monotonic() - _engines[0] > 60:
        try:
            async with SpeechClient() as c:
                _engines = (time.monotonic(), await c.engines())
        except MediaError as e:
            raise HTTPException(503, "The speech service is not available right now.") from e
    return _engines[1]


@router.get("/voice/consent")
async def consent(p: Principal = Depends(current_principal)) -> dict:
    """The consent statements a user affirms when creating a voice profile, and the spoken consent phrase."""
    return consent_templates()


# ---------------------------------------------------------------------------- voice profiles


@router.get("/workspaces/{ws_id}/voice-profiles")
async def list_profiles(ws_id: uuid.UUID, p: Principal = Depends(current_principal)) -> list[dict]:
    async with db_session(p.user.id) as s:
        await my_role(s, ws_id, p.user.id)
        rows = await s.scalars(
            select(VoiceProfile).where(VoiceProfile.workspace_id == ws_id).order_by(VoiceProfile.name)
        )
        return [profile_out(v) for v in rows]


@router.post("/workspaces/{ws_id}/voice-profiles", status_code=201)
async def create_profile(
    ws_id: uuid.UUID,
    request: Request,
    name: str = Form(..., min_length=1, max_length=120),
    speaker_name: str = Form(..., min_length=1, max_length=200),
    consent_basis: Literal["self", "permission"] = Form(...),
    consent_affirmed: bool = Form(False),
    consent_version: int = Form(...),
    reference: UploadFile = File(..., description="3 to 60 seconds of the speaker talking, alone"),
    reference_text: str = Form("", max_length=2000),
    description: str = Form("", max_length=2000),
    language: str = Form("", max_length=10),
    spoken_consent: UploadFile | None = File(None, description="the speaker reading the consent phrase"),
    p: Principal = Depends(current_principal),
) -> dict:
    if not consent_affirmed:
        raise HTTPException(422, "Confirm the consent statement to create a voice profile.")
    if consent_version != CONSENT_VERSION:
        raise HTTPException(
            409, "The consent statement has changed; reload the page and read the current statement."
        )
    try:
        speaker = clean_speaker(speaker_name)
        statement = consent_statement(speaker, consent_basis, consent_version)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    lang = _lang(language)
    if get_media_settings().voice_require_spoken_consent and spoken_consent is None:
        raise HTTPException(
            422, "This server requires a recording of the speaker reading the consent phrase."
        )
    if not kind_available(KINDS["voice.prepare"]):
        raise HTTPException(409, "Voice profiles need a GPU, and this installation runs in CPU mode.")
    ref = await _read_recording(reference, "reference")
    spoken = await _read_recording(spoken_consent, "consent") if spoken_consent is not None else None
    pid = uuid.uuid4()
    keys: list[str] = []
    try:
        async with db_session(p.user.id) as s:
            await _writable(s, ws_id, p)
            count = len(
                (await s.scalars(select(VoiceProfile.id).where(VoiceProfile.workspace_id == ws_id))).all()
            )
            if count >= MAX_PROFILES:
                raise HTTPException(409, f"A workspace can have at most {MAX_PROFILES} voice profiles.")
            assets: dict[str, Asset] = {}
            for role, rec in (("reference", ref), ("spoken_consent", spoken)):
                if rec is None:
                    continue
                data, fname, mime = rec
                a = await create_asset(
                    s,
                    workspace_id=ws_id,
                    created_by=p.user.id,
                    data=data,
                    name=f"voice-{role.replace('_', '-')}-{fname}",
                    source="upload",
                    mime=mime,
                    provenance={"voice_profile_id": str(pid), "role": f"voice_{role}"},
                    meta={"voice_profile": True},
                )
                keys.append(a.storage_key)
                assets[role] = a
            v = VoiceProfile(
                id=pid,
                workspace_id=ws_id,
                name=name.strip(),
                description=description.strip(),
                speaker_name=speaker,
                consent_basis=consent_basis,
                consent_statement=statement,
                consent_version=consent_version,
                consented_by=p.user.id,
                reference_asset_id=assets["reference"].id,
                reference_text=reference_text.strip(),
                language=lang,
                spoken_consent_asset_id=assets["spoken_consent"].id if "spoken_consent" in assets else None,
                spoken_consent_phrase=consent_phrase(speaker) if spoken is not None else "",
                status="pending",
                created_by=p.user.id,
            )
            s.add(v)
            await s.flush()
            await s.refresh(v)
            await audit(
                s,
                "voice_profile.create",
                actor=p.user.id,
                workspace_id=ws_id,
                target_type="voice_profile",
                target_id=pid,
                ip=client_ip(request),
                name=v.name,
                speaker_name=speaker,
                consent_basis=consent_basis,
                consent_version=consent_version,
                consent_statement=statement,
                spoken_consent=spoken is not None,
            )
            out = profile_out(v)
    except BaseException:
        for key in keys:  # the transaction rolled back: remove the stored recordings too
            await storage.delete(key)
        raise
    try:
        job = await create_job(p.user, ws_id, "voice.prepare", {"voice_profile_id": str(pid)}, 3)
    except HTTPException:
        # Without its check the profile could never become usable: remove it again.
        await _delete(pid, p, reason="check could not start")
        raise
    return {**out, "prepare_job_id": str(job.id)}


@router.get("/voice-profiles/{profile_id}")
async def get_profile(profile_id: uuid.UUID, p: Principal = Depends(current_principal)) -> dict:
    async with db_session(p.user.id) as s:
        return profile_out(await _profile(s, profile_id))


class ProfilePatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    language: str | None = Field(default=None, max_length=10)


@router.patch("/voice-profiles/{profile_id}")
async def update_profile(
    profile_id: uuid.UUID, body: ProfilePatch, p: Principal = Depends(current_principal)
) -> dict:
    """Name, description and default language. The speaker, consent and recordings cannot change."""
    async with db_session(p.user.id) as s:
        v = await _profile(s, profile_id)
        await _writable(s, v.workspace_id, p)
        if body.name is not None:
            v.name = body.name.strip()
        if body.description is not None:
            v.description = body.description.strip()
        if body.language is not None:
            v.language = _lang(body.language)
        v.updated_at = _now()
        await s.flush()
        await audit(
            s,
            "voice_profile.update",
            actor=p.user.id,
            workspace_id=v.workspace_id,
            target_type="voice_profile",
            target_id=v.id,
            fields=sorted(body.model_fields_set),
        )
        return profile_out(v)


async def _delete(profile_id: uuid.UUID, p: Principal, reason: str = "") -> None:
    keys: list[str] = []
    async with db_session(p.user.id) as s:
        v = await _profile(s, profile_id)
        await _writable(s, v.workspace_id, p)
        recordings = [
            a
            for aid in (v.reference_asset_id, v.spoken_consent_asset_id)
            if aid
            and (a := await s.get(Asset, aid)) is not None
            and (a.provenance or {}).get("voice_profile_id") == str(v.id)
        ]
        await s.delete(v)
        await s.flush()
        for a in recordings:
            keys.append(a.storage_key)
            await s.delete(a)
        await audit(
            s,
            "voice_profile.delete",
            actor=p.user.id,
            workspace_id=v.workspace_id,
            target_type="voice_profile",
            target_id=profile_id,
            name=v.name,
            speaker_name=v.speaker_name,
            recordings_deleted=len(keys),
            **({"reason": reason} if reason else {}),
        )
    for key in keys:
        await storage.delete(key)


@router.delete("/voice-profiles/{profile_id}", status_code=204)
async def delete_profile(profile_id: uuid.UUID, p: Principal = Depends(current_principal)) -> None:
    """Delete the profile and its recordings. Jobs that name it afterwards fail; nothing can clone it again."""
    await _delete(profile_id, p)
