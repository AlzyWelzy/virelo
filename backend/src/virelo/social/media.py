# SPDX-License-Identifier: AGPL-3.0-or-later
"""Adapting media to platform requirements.

Images are converted with Pillow (already a dependency through python-pptx): EXIF orientation applied, metadata
(including GPS) stripped, cropped to a target aspect ratio when asked or when the platform only accepts a range,
scaled down to the platform's maximum size and re-encoded (JPEG, or PNG when transparency matters) until the file
fits the platform's byte limit. Videos are converted with FFmpeg when it is installed in the worker image; without
it, videos must already be MP4 within the platform's limits.

Everything here is CPU work: publishing calls it in a thread, and `social.media.prepare` jobs run it on the
cpu-media queue.
"""

from __future__ import annotations

import asyncio
import io
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps

from virelo.social.platforms.base import Capabilities

# Pillow refuses images above this many pixels (decompression bombs).
Image.MAX_IMAGE_PIXELS = 100_000_000
ASPECTS: dict[str, float] = {"1:1": 1.0, "4:5": 4 / 5, "9:16": 9 / 16, "16:9": 16 / 9, "1.91:1": 1.91}


class MediaError(Exception):
    pass


@dataclass
class Prepared:
    data: bytes
    mime: str
    width: int
    height: int
    changed: bool


def image_size(data: bytes) -> tuple[int, int] | None:
    try:
        with Image.open(io.BytesIO(data)) as im:
            return im.size
    except Exception:
        return None


def _crop_to(im: Image.Image, ratio: float) -> Image.Image:
    w, h = im.size
    if abs(w / h - ratio) < 0.005:
        return im
    if w / h > ratio:  # too wide: trim the sides
        nw = max(1, round(h * ratio))
        left = (w - nw) // 2
        return im.crop((left, 0, left + nw, h))
    nh = max(1, round(w / ratio))
    top = (h - nh) // 2
    return im.crop((0, top, w, top + nh))


def prepare_image(
    data: bytes,
    mime: str,
    caps: Capabilities,
    *,
    aspect: str | None = None,
    force: bool = False,
) -> Prepared:
    """Return the image as the platform wants it. `changed` is False when the original can be sent as is."""
    try:
        im = Image.open(io.BytesIO(data))
        im.load()
    except Image.DecompressionBombError as e:
        raise MediaError("The image is too large to process.") from e
    except Exception as e:
        raise MediaError("The file is not an image Virelo can read.") from e
    animated = getattr(im, "is_animated", False)
    if not animated:
        im = ImageOps.exif_transpose(im)  # the visible orientation decides the aspect ratio
    w0, h0 = im.size
    ratio = w0 / h0 if h0 else 1.0
    target = ASPECTS.get(aspect or "")
    if target is None and caps.aspect_min and ratio < caps.aspect_min:
        target = caps.aspect_min
    if target is None and caps.aspect_max and ratio > caps.aspect_max:
        target = caps.aspect_max
    fits = (
        not force
        and target is None
        and mime in caps.image_mimes
        and len(data) <= caps.image_max_bytes
        and max(w0, h0) <= caps.image_max_px
    )
    if fits:
        return Prepared(data, mime, w0, h0, False)
    if (
        animated
        and mime == "image/gif"
        and "image/gif" in caps.image_mimes
        and len(data) <= caps.image_max_bytes
    ):
        return Prepared(data, mime, w0, h0, False)  # never flatten an animation that is acceptable as it is

    if target is not None:
        im = _crop_to(im, target)
    if max(im.size) > caps.image_max_px:
        im.thumbnail((caps.image_max_px, caps.image_max_px), Image.Resampling.LANCZOS)
    has_alpha = im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info)
    use_png = has_alpha and "image/png" in caps.image_mimes
    if use_png:
        im = im.convert("RGBA")
    else:
        if im.mode != "RGB":
            bg = Image.new("RGB", im.size, (255, 255, 255))
            rgba = im.convert("RGBA")
            bg.paste(rgba, mask=rgba.split()[-1])
            im = bg
        if "image/jpeg" not in caps.image_mimes:
            raise MediaError("This platform accepts no image format Virelo can produce.")
    for attempt in range(8):
        buf = io.BytesIO()
        if use_png:
            im.save(buf, "PNG", optimize=True)
        else:
            im.save(buf, "JPEG", quality=max(50, 90 - attempt * 6), optimize=True, progressive=True)
        out = buf.getvalue()
        if len(out) <= caps.image_max_bytes:
            return Prepared(out, "image/png" if use_png else "image/jpeg", im.size[0], im.size[1], True)
        if use_png:  # PNG did not fit: fall back to JPEG on white
            use_png = False
            bg = Image.new("RGB", im.size, (255, 255, 255))
            bg.paste(im, mask=im.split()[-1])
            im = bg
            continue
        im.thumbnail((int(im.size[0] * 0.85), int(im.size[1] * 0.85)), Image.Resampling.LANCZOS)
    raise MediaError("The image could not be made small enough for this platform.")


# ---------------------------------------------------------------------------- video


def ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None


def _video_filter(aspect: str | None, max_px: int) -> str:
    """Scale into max_px and, for a target aspect, pad (letterbox) instead of cropping content away."""
    parts = []
    if aspect in ASPECTS:
        r = ASPECTS[aspect]
        if r >= 1:
            w, h = max_px, int(max_px / r)
        else:
            w, h = int(max_px * r), max_px
        w, h = w - w % 2, h - h % 2
        parts.append(f"scale={w}:{h}:force_original_aspect_ratio=decrease")
        parts.append(f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black")
    else:
        parts.append(f"scale='min({max_px},iw)':'min({max_px},ih)':force_original_aspect_ratio=decrease")
        parts.append("scale=trunc(iw/2)*2:trunc(ih/2)*2")
    return ",".join(parts)


async def convert_video(
    src: bytes, *, aspect: str | None = None, max_px: int = 1920, timeout_s: int = 1800
) -> bytes:
    """Re-encode to H.264/AAC MP4 (faststart). Raises MediaError when FFmpeg is missing or fails."""
    if not ffmpeg_available():
        raise MediaError(
            "Video conversion needs FFmpeg in the worker image, which this installation does not have. "
            "Upload an MP4 (H.264/AAC) video instead."
        )
    with tempfile.TemporaryDirectory(prefix="virelo-social-") as d:
        inp, out = Path(d) / "in", Path(d) / "out.mp4"
        inp.write_bytes(src)
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(inp),
            "-vf", _video_filter(aspect, max_px), "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(out),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
        )  # fmt: skip
        try:
            _, err = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
        except TimeoutError as e:
            proc.kill()
            raise MediaError("Video conversion took too long.") from e
        if proc.returncode != 0 or not out.exists():
            raise MediaError("FFmpeg could not convert the video: " + err.decode(errors="replace")[-300:])
        return out.read_bytes()
