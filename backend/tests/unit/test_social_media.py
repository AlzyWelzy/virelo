# SPDX-License-Identifier: AGPL-3.0-or-later
"""Adapting images to platform requirements (Pillow), and the video filter used with FFmpeg."""

from __future__ import annotations

import io
import os

import pytest
from PIL import Image

from virelo.social import platforms
from virelo.social.media import MediaError, _video_filter, convert_video_file, prepare_image
from virelo.social.platforms.base import Capabilities


def _img(w: int, h: int, fmt: str = "JPEG", mode: str = "RGB", exif_orientation: int | None = None) -> bytes:
    im = Image.new(mode, (w, h), (200, 30, 30, 128) if mode == "RGBA" else (200, 30, 30))
    buf = io.BytesIO()
    kw = {}
    if exif_orientation:
        ex = Image.Exif()
        ex[0x0112] = exif_orientation
        ex[0x8825] = {2: (1.0, 2.0, 3.0)}  # GPS info that must not survive re-encoding
        kw["exif"] = ex
    im.save(buf, fmt, **kw)
    return buf.getvalue()


def _open(data: bytes) -> Image.Image:
    return Image.open(io.BytesIO(data))


def test_fitting_image_is_sent_unchanged():
    data = _img(800, 600)
    p = prepare_image(data, "image/jpeg", platforms.PLATFORMS["mastodon"].caps)
    assert not p.changed and p.data is data and (p.width, p.height) == (800, 600)


def test_large_image_is_scaled_down_for_bluesky():
    data = _img(3000, 1500)
    p = prepare_image(data, "image/jpeg", platforms.PLATFORMS["bluesky"].caps)
    assert p.changed and max(p.width, p.height) == 2000 and len(p.data) <= 1_000_000
    assert _open(p.data).size == (2000, 1000)


def test_unsupported_format_is_converted_to_jpeg():
    data = _img(400, 400, fmt="WEBP")
    p = prepare_image(data, "image/webp", platforms.PLATFORMS["linkedin"].caps)
    assert p.changed and p.mime == "image/jpeg" and _open(p.data).format == "JPEG"


def test_transparency_kept_as_png_where_allowed_and_flattened_otherwise():
    data = _img(300, 300, fmt="PNG", mode="RGBA")
    p = prepare_image(data, "image/png", platforms.PLATFORMS["mastodon"].caps, force=True)
    assert p.mime == "image/png" and _open(p.data).mode == "RGBA"
    ig = prepare_image(data, "image/png", platforms.PLATFORMS["instagram"].caps)
    assert ig.mime == "image/jpeg" and _open(ig.data).mode == "RGB"


def test_instagram_aspect_range_is_enforced_by_cropping():
    tall = prepare_image(_img(500, 1000), "image/jpeg", platforms.PLATFORMS["instagram"].caps)
    assert tall.changed and (tall.width, tall.height) == (500, 625)  # 4:5
    wide = prepare_image(_img(3000, 1000), "image/jpeg", platforms.PLATFORMS["instagram"].caps)
    assert abs(wide.width / wide.height - 1.91) < 0.01 and wide.width <= 1440


def test_explicit_aspect_ratio():
    p = prepare_image(_img(1600, 900), "image/jpeg", platforms.PLATFORMS["mastodon"].caps, aspect="1:1")
    assert (p.width, p.height) == (900, 900)
    p = prepare_image(_img(1000, 1000), "image/jpeg", platforms.PLATFORMS["mastodon"].caps, aspect="9:16")
    assert (p.width, p.height) == (562, 1000)


def test_exif_orientation_applied_and_metadata_stripped():
    data = _img(400, 200, exif_orientation=6)  # rotated 90°: displays as 200x400
    p = prepare_image(data, "image/jpeg", platforms.PLATFORMS["mastodon"].caps, force=True)
    out = _open(p.data)
    assert out.size == (200, 400)
    assert not out.getexif()


def test_byte_limit_reached_by_lowering_quality_and_size():
    noisy = Image.frombytes("RGB", (1200, 1200), os.urandom(1200 * 1200 * 3))
    buf = io.BytesIO()
    noisy.save(buf, "PNG")
    caps = Capabilities(
        char_limit=1, max_images=1, max_videos=0, image_max_bytes=200_000, image_mimes=("image/jpeg",)
    )
    p = prepare_image(buf.getvalue(), "image/png", caps)
    assert p.mime == "image/jpeg" and len(p.data) <= 200_000


def test_unreadable_and_impossible_inputs():
    with pytest.raises(MediaError, match="not an image"):
        prepare_image(b"not an image", "image/jpeg", platforms.PLATFORMS["mastodon"].caps)
    caps = Capabilities(char_limit=1, max_images=1, max_videos=0, image_mimes=("image/gif",))
    with pytest.raises(MediaError, match="no image format"):
        prepare_image(_img(10, 10), "image/jpeg", caps, force=True)


def test_video_filter():
    assert _video_filter("9:16", 1920) == (
        "scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2:color=black"
    )
    assert _video_filter(None, 1280).startswith("scale='min(1280,iw)'")


async def test_video_conversion_without_ffmpeg_explains(tmp_path, monkeypatch):
    from virelo.creative.settings import get_creative_settings

    monkeypatch.setattr(type(get_creative_settings()), "ffmpeg_path", lambda self: None)
    (tmp_path / "in.bin").write_bytes(b"\x00" * 10)
    with pytest.raises(MediaError, match="FFmpeg"):
        await convert_video_file(tmp_path, "in.bin", "out.mp4")
