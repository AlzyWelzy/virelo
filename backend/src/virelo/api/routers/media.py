# SPDX-License-Identifier: AGPL-3.0-or-later
"""Media helpers for the Studio: the voices the speech service offers. Generation itself goes through jobs."""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from virelo.api.deps import Principal, current_principal
from virelo.config import get_settings
from virelo.media.errors import MediaError
from virelo.media.speech import SpeechClient

router = APIRouter(tags=["media"])

_cache: tuple[float, list[dict[str, Any]]] | None = None


@router.get("/media/voices")
async def voices(p: Principal = Depends(current_principal)) -> dict:
    global _cache
    if get_settings().gpu_count <= 0:
        raise HTTPException(409, "Speech needs a GPU, and this installation runs in CPU mode.")
    if _cache is None or time.monotonic() - _cache[0] > 600:
        try:
            async with SpeechClient() as c:
                _cache = (time.monotonic(), await c.voices())
        except MediaError as e:
            raise HTTPException(503, "The speech service is not available right now.") from e
    return {"voices": _cache[1], "default": "af_heart"}
