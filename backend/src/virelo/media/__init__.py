# SPDX-License-Identifier: AGPL-3.0-or-later
"""Clients for the media inference services (ComfyUI for images and video, the speech service).

These are thin async HTTP clients meant to be called from Temporal activities. They depend only on httpx and
pydantic-settings. Results carry raw bytes; an activity should store them in object storage and pass keys
on, because Temporal payloads are limited to a few megabytes.
"""

from virelo.media.comfy import ComfyClient, ComfyError, ComfyOutput, ComfyResult, WorkflowTemplate
from virelo.media.errors import MediaError, MediaTimeout, MediaUnavailable
from virelo.media.settings import MediaSettings, get_media_settings
from virelo.media.speech import SpeechClient, SpeechError, Transcript, TTSResult

__all__ = [
    "ComfyClient",
    "ComfyError",
    "ComfyOutput",
    "ComfyResult",
    "MediaError",
    "MediaSettings",
    "MediaTimeout",
    "MediaUnavailable",
    "SpeechClient",
    "SpeechError",
    "TTSResult",
    "Transcript",
    "WorkflowTemplate",
    "get_media_settings",
]
