# SPDX-License-Identifier: AGPL-3.0-or-later
"""Voice profiles: a consented reference recording that Qwen3-TTS may clone.

Workspace data under row-level security (migration `voice_01`): members of the workspace read profiles,
owners/admins/members create and delete them, viewers only read. The database also enforces the consent
rules, so a bug in the API cannot weaken them:

- a profile cannot exist without a consent statement, a consent time and the user who gave it, and that user
  must be the one inserting the row;
- the consent fields, the speaker and the recordings can never be changed afterwards (a different voice or a
  different consent needs a new profile);
- only the system (the `voice.prepare` job) sets `status` and the verification results;
- both recordings must be files of the profile's own workspace.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, func, text
from sqlalchemy.orm import Mapped, mapped_column

from virelo.db.models import Base, new_id


class VoiceProfile(Base):
    __tablename__ = "voice_profiles"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default="")
    # Whose voice this is, as the consenting user stated it.
    speaker_name: Mapped[str] = mapped_column(String(200))
    # "self": the user is the speaker; "permission": the speaker gave the user permission.
    consent_basis: Mapped[str] = mapped_column(String(20))
    # The exact statement the user affirmed, its version, when and by whom.
    consent_statement: Mapped[str] = mapped_column(Text)
    consent_version: Mapped[int] = mapped_column(Integer, default=1)
    consent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    consented_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    reference_asset_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("assets.id", ondelete="SET NULL"))
    # What the reference recording says (typed by the user, or transcribed by Whisper when left empty).
    reference_text: Mapped[str] = mapped_column(Text, default="")
    language: Mapped[str] = mapped_column(String(10), default="")
    # Optional stronger check: the speaker reading the consent phrase, transcribed and compared by Whisper.
    spoken_consent_asset_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("assets.id", ondelete="SET NULL")
    )
    spoken_consent_phrase: Mapped[str] = mapped_column(Text, default="")
    # pending (being checked) | ready (may be cloned) | failed (see `verification`)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    # Results of the voice.prepare job: reference duration, transcripts, phrase similarity, reason on failure.
    verification: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default=text("'{}'::jsonb"))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("voice_profiles_ws_idx", "workspace_id", "name"),)
