# SPDX-License-Identifier: AGPL-3.0-or-later
"""The platform registry."""

from __future__ import annotations

from virelo.social.platforms.base import Platform, PlatformError
from virelo.social.platforms.bluesky import Bluesky
from virelo.social.platforms.linkedin import LinkedIn
from virelo.social.platforms.mastodon import Mastodon
from virelo.social.platforms.meta import Facebook, Instagram
from virelo.social.platforms.tiktok import TikTok
from virelo.social.platforms.x import X
from virelo.social.platforms.youtube import YouTube

PLATFORMS: dict[str, Platform] = {
    p.key: p for p in (Mastodon(), Bluesky(), LinkedIn(), X(), Facebook(), Instagram(), YouTube(), TikTok())
}


def get(key: str) -> Platform:
    try:
        return PLATFORMS[key]
    except KeyError:
        raise PlatformError(f"Unknown platform '{key}'", permanent=True) from None


def app_key(key: str) -> str:
    """The admin settings entry holding a platform's app credentials (Instagram shares Facebook's Meta app)."""
    return getattr(PLATFORMS[key], "app_key", key)


__all__ = ["PLATFORMS", "Platform", "PlatformError", "app_key", "get"]
