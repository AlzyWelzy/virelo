# SPDX-License-Identifier: AGPL-3.0-or-later
"""Loading brand kits and input files for jobs.

Jobs run with an administrative database session (they are system work), so every lookup here checks the
workspace explicitly: a job can only use files and brand kits of the workspace it was submitted in.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select

from virelo.creative.brand import BrandStyle, BrandView, FontRef
from virelo.db import db_session
from virelo.db.models import Asset
from virelo.db.models_creative import BrandKit
from virelo.jobs.base import JobFailed
from virelo.services import storage

MAX_LOGO_BYTES = 30 * 1024**2


@dataclass(frozen=True)
class InputAsset:
    id: uuid.UUID
    name: str
    kind: str
    mime: str
    size_bytes: int
    sha256: str
    storage_key: str


def brand_view(k: BrandKit) -> BrandView:
    fonts = []
    for f in k.fonts or []:
        try:
            fonts.append(FontRef.model_validate(f))
        except ValueError:
            continue
    return BrandView(
        id=str(k.id),
        name=k.name,
        style=BrandStyle.model_validate(k.style or {}),
        fonts=fonts,
        logo_light_asset_id=str(k.logo_light_asset_id) if k.logo_light_asset_id else None,
        logo_dark_asset_id=str(k.logo_dark_asset_id) if k.logo_dark_asset_id else None,
        intro_asset_id=str(k.intro_asset_id) if k.intro_asset_id else None,
        outro_asset_id=str(k.outro_asset_id) if k.outro_asset_id else None,
    )


async def load_brand(workspace_id: uuid.UUID, kit_id: uuid.UUID) -> BrandView:
    async with db_session(is_admin=True) as s:
        k = await s.get(BrandKit, kit_id)
        if k is None or k.workspace_id != workspace_id:
            raise JobFailed("The brand kit does not exist in this workspace.")
        view = brand_view(k)
        # Fonts are kept by asset id in the kit; a font file deleted under Files must not break every render
        # and branded image that uses the kit: the text falls back to the default font instead.
        ids = [uuid.UUID(f.asset_id) for f in view.fonts]
        if ids:
            alive = set(
                await s.scalars(select(Asset.id).where(Asset.id.in_(ids), Asset.workspace_id == workspace_id))
            )
            view.fonts = [f for f in view.fonts if uuid.UUID(f.asset_id) in alive]
        return view


async def load_assets(workspace_id: uuid.UUID, ids: list[uuid.UUID]) -> dict[uuid.UUID, InputAsset]:
    if not ids:
        return {}
    async with db_session(is_admin=True) as s:
        rows = {a.id: a for a in [await s.get(Asset, i) for i in ids] if a is not None}
    out = {}
    for i in ids:
        a = rows.get(i)
        if a is None or a.workspace_id != workspace_id:
            raise JobFailed(f"A file used by this video ({i}) does not exist in this workspace.")
        out[i] = InputAsset(a.id, a.name, a.kind, a.mime, a.size_bytes, a.sha256, a.storage_key)
    return out


async def download(a: InputAsset, path: Path, max_bytes: int) -> None:
    if a.size_bytes > max_bytes:
        raise JobFailed(f"'{a.name}' is larger than {max_bytes // 1024**2} MB, the limit for one input.")
    n = 0
    with path.open("wb") as f:
        async for chunk in storage.stream(a.storage_key):
            n += len(chunk)
            if n > max_bytes:
                raise JobFailed(
                    f"'{a.name}' is larger than {max_bytes // 1024**2} MB, the limit for one input."
                )
            f.write(chunk)


async def logo_bytes(workspace_id: uuid.UUID, brand: BrandView) -> tuple[bytes | None, bytes | None]:
    """The kit's light and dark logo files (same workspace only)."""
    ids = [uuid.UUID(i) for i in (brand.logo_light_asset_id, brand.logo_dark_asset_id) if i]
    assets = await load_assets(workspace_id, ids)
    out: list[bytes | None] = []
    for i in (brand.logo_light_asset_id, brand.logo_dark_asset_id):
        a = assets.get(uuid.UUID(i)) if i else None
        if a is not None and a.kind != "image":
            raise JobFailed(f"The brand logo '{a.name}' is not an image.")
        if a is not None and a.size_bytes > MAX_LOGO_BYTES:
            raise JobFailed(f"The brand logo '{a.name}' is larger than {MAX_LOGO_BYTES // 1024**2} MB.")
        out.append(
            await storage.get_bytes(a.storage_key, max_bytes=MAX_LOGO_BYTES) if a is not None else None
        )
    return out[0], out[1]


@dataclass
class ImageBranding:
    """Brand kit applied to `image.generate`: style hints in the prompt, then the logo on each image."""

    brand: BrandView
    light: bytes | None
    dark: bytes | None

    def prompt(self, prompt: str) -> str:
        from virelo.creative.brand import prompt_with_brand

        return prompt_with_brand(prompt, self.brand)

    def stamp(self, data: bytes) -> bytes:
        from virelo.creative.brand import overlay_logo

        if not (self.light or self.dark):
            return data
        from PIL import Image

        try:
            return overlay_logo(data, self.light, self.dark, self.brand.style.watermark)[0]
        except ValueError as e:
            raise JobFailed(f"The brand logo could not be applied: {e}") from e
        except (OSError, Image.DecompressionBombError):
            # Not an image Pillow can read (HEIC, a damaged file, a decompression bomb): retrying won't help.
            raise JobFailed(
                "The brand logo could not be applied: the image could not be read (use PNG, JPEG or WebP)."
            ) from None


async def image_branding(workspace_id: uuid.UUID, kit_id: uuid.UUID, with_logo: bool) -> ImageBranding:
    brand = await load_brand(workspace_id, kit_id)
    light, dark = await logo_bytes(workspace_id, brand) if with_logo else (None, None)
    return ImageBranding(brand, light, dark)
