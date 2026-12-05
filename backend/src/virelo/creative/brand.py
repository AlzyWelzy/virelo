# SPDX-License-Identifier: AGPL-3.0-or-later
"""Brand kits: their style settings, and applying them.

- `prompt_with_brand`: adds the kit's visual style and palette to an image prompt;
- `caption_force_style`: the kit's caption style as a libass `force_style` string (validated values only);
- `render_text_frame` / `render_watermark_frame`: full-frame transparent PNGs (Pillow) that the renderer
  overlays, so user text never passes through FFmpeg's filter syntax;
- `overlay_logo`: puts the logo on a generated image, choosing the light or dark variant by the brightness
  behind it;
- `validate_font`: checks an uploaded TTF/OTF/WOFF2 with fontTools and returns sfnt bytes (WOFF2 is
  decompressed) plus the family name.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from PIL import Image, ImageDraw, ImageFont, ImageStat
from pydantic import BaseModel, ConfigDict, Field

HEX = r"^#[0-9a-fA-F]{6}$"
Corner = Literal["top-left", "top-right", "bottom-left", "bottom-right"]
MAX_FONT_BYTES = 10 * 1024**2
MAX_LOGO_BYTES = 20 * 1024**2
MAX_LOGO_PIXELS = 40_000_000


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PaletteColor(_Strict):
    name: str = Field(default="", max_length=60)
    hex: str = Field(pattern=HEX)
    role: Literal["primary", "secondary", "accent", "text", "background", "other"] = "other"


class FontRef(_Strict):
    asset_id: str = Field(pattern=r"^[0-9a-f-]{36}$")
    family: str = Field(max_length=100)
    role: Literal["heading", "body", "caption"] = "body"
    format: Literal["ttf", "otf"] = "ttf"


class CaptionStyle(_Strict):
    font: Literal["heading", "body", "caption"] = "caption"
    size: Literal["s", "m", "l"] = "m"
    text_color: str = Field(default="#FFFFFF", pattern=HEX)
    outline_color: str = Field(default="#000000", pattern=HEX)
    background: bool = False
    background_color: str = Field(default="#000000", pattern=HEX)
    position: Literal["bottom", "top"] = "bottom"


class Watermark(_Strict):
    enabled: bool = True
    position: Corner = "bottom-right"
    opacity: float = Field(default=0.8, ge=0.1, le=1.0)
    scale: float = Field(default=0.12, ge=0.04, le=0.4)  # logo width as a fraction of the frame width
    variant: Literal["auto", "light", "dark"] = "auto"


class BrandStyle(_Strict):
    """Everything in a brand kit except its name and file references."""

    palette: list[PaletteColor] = Field(default_factory=list, max_length=16)
    tone_of_voice: str = Field(default="", max_length=4000)
    visual_style: str = Field(default="", max_length=2000)
    guidelines: str = Field(default="", max_length=8000)  # restrictions, approved claims, audience
    caption_style: CaptionStyle = Field(default_factory=CaptionStyle)
    watermark: Watermark = Field(default_factory=Watermark)


@dataclass
class BrandView:
    """A brand kit as a job sees it (loaded with an administrative session, workspace already checked)."""

    id: str
    name: str
    style: BrandStyle
    fonts: list[FontRef]
    logo_light_asset_id: str | None
    logo_dark_asset_id: str | None
    intro_asset_id: str | None
    outro_asset_id: str | None

    def color(self, role: str, default: str) -> str:
        for c in self.style.palette:
            if c.role == role:
                return c.hex
        return default

    def font_for(self, role: str) -> FontRef | None:
        order = {"heading": ("heading", "body", "caption"), "body": ("body", "heading", "caption"),
                 "caption": ("caption", "body", "heading")}[role]  # fmt: skip
        for r in order:
            for f in self.fonts:
                if f.role == r:
                    return f
        return None


# ---------------------------------------------------------------------------- prompts


def prompt_with_brand(prompt: str, brand: BrandView, limit: int = 4000) -> str:
    hints = []
    if brand.style.visual_style.strip():
        hints.append(f"Visual style: {brand.style.visual_style.strip()}")
    if brand.style.palette:
        cols = ", ".join(f"{c.name} {c.hex}".strip() for c in brand.style.palette[:8])
        hints.append(f"Brand colour palette: {cols}")
    if not hints:
        return prompt
    extra = ". ".join(hints)
    room = limit - len(prompt) - 2
    return prompt if room < 20 else f"{prompt}. {extra[:room]}"


# ---------------------------------------------------------------------------- captions (libass)

_FAMILY_SAFE = re.compile(r"[^A-Za-z0-9 \-]")
_CAPTION_PCT = {"s": 0.045, "m": 0.058, "l": 0.075}  # of the frame height


def safe_family(name: str, default: str = "DejaVu Sans") -> str:
    return _FAMILY_SAFE.sub("", name).strip()[:60] or default


def _ass_color(hex_: str, alpha: int = 0) -> str:
    r, g, b = hex_[1:3], hex_[3:5], hex_[5:7]
    return f"&H{alpha:02X}{b}{g}{r}".upper()


def caption_force_style(style: CaptionStyle, family: str | None) -> str:
    """libass style overrides. SRT is laid out on a 288-pixel-high canvas, so sizes are scaled to that."""
    size = round(_CAPTION_PCT[style.size] * 288)
    parts = [
        f"FontName={safe_family(family or 'DejaVu Sans')}",
        f"FontSize={size}",
        f"PrimaryColour={_ass_color(style.text_color)}",
        f"OutlineColour={_ass_color(style.background_color if style.background else style.outline_color)}",
        f"BackColour={_ass_color(style.background_color, 0x60)}",
        f"BorderStyle={3 if style.background else 1}",
        f"Outline={2 if style.background else 1}",
        "Shadow=0",
        "Bold=1",
        f"Alignment={8 if style.position == 'top' else 2}",
        "MarginV=18",
    ]
    return ",".join(parts)


# ---------------------------------------------------------------------------- overlay frames (Pillow)

_TEXT_PCT = {"s": 0.035, "m": 0.05, "l": 0.07, "xl": 0.1}


def _rgb(hex_: str) -> tuple[int, int, int]:
    return int(hex_[1:3], 16), int(hex_[3:5], 16), int(hex_[5:7], 16)


def load_font(path: Path | None, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    if path is not None:
        try:
            return ImageFont.truetype(str(path), size)
        except OSError:
            pass
    return ImageFont.load_default(size)


def _wrap(draw: ImageDraw.ImageDraw, text: str, font, max_w: int) -> list[str]:
    out: list[str] = []
    for para in text.split("\n"):
        line = ""
        for word in para.split():
            cand = f"{line} {word}".strip()
            if not line or draw.textlength(cand, font=font) <= max_w:
                line = cand
            else:
                out.append(line)
                line = word
        out.append(line)
    return out[:8]


def render_text_frame(
    width: int,
    height: int,
    text: str,
    *,
    position: str,
    size: str,
    color: str,
    background: str | None,
    font_path: Path | None,
) -> bytes:
    """A transparent full-frame PNG with the text laid out at `position`."""
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    px = max(10, round(_TEXT_PCT[size] * height))
    font = load_font(font_path, px)
    margin = round(0.05 * min(width, height))
    lines = _wrap(draw, text, font, int(width * 0.88))
    line_h = round(px * 1.25)
    widths = [draw.textlength(ln, font=font) for ln in lines]
    block_w, block_h = int(max(widths or [0])), line_h * len(lines)
    pad = round(px * 0.35)
    vert = "top" if position.startswith("top") else "center" if position == "center" else "bottom"
    horiz = "left" if position.endswith("left") else "right" if position.endswith("right") else "center"
    y0 = {"top": margin, "center": (height - block_h) // 2, "bottom": height - margin - block_h}[vert]
    x_block = {"left": margin, "center": (width - block_w) // 2, "right": width - margin - block_w}[horiz]
    if background:
        draw.rectangle(
            (x_block - pad, y0 - pad, x_block + block_w + pad, y0 + block_h + pad // 2),
            fill=(*_rgb(background), 200),
        )
    stroke = 0 if background else max(1, px // 16)
    for i, (ln, w) in enumerate(zip(lines, widths, strict=True)):
        x = {"left": x_block, "center": (width - w) / 2, "right": x_block + block_w - w}[horiz]
        draw.text(
            (x, y0 + i * line_h),
            ln,
            font=font,
            fill=(*_rgb(color), 255),
            stroke_width=stroke,
            stroke_fill=(0, 0, 0, 255),
        )
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=False)
    return buf.getvalue()


def open_logo(data: bytes) -> Image.Image:
    """Decode a logo image (PNG, JPEG, WebP, GIF) safely, as RGBA."""
    if len(data) > MAX_LOGO_BYTES:
        raise ValueError("The logo file is larger than 20 MB.")
    try:
        with Image.open(io.BytesIO(data)) as im:
            if im.format not in ("PNG", "JPEG", "WEBP", "GIF"):
                raise ValueError("The logo must be a PNG, JPEG, WebP or GIF image.")
            if im.width * im.height > MAX_LOGO_PIXELS:
                raise ValueError("The logo image is too large.")
            im.seek(0)
            return im.convert("RGBA")
    except (OSError, Image.DecompressionBombError) as e:
        raise ValueError("The logo is not a readable image.") from e


def _place(
    canvas: tuple[int, int], logo: Image.Image, position: str, scale: float
) -> tuple[Image.Image, int, int]:
    w, h = canvas
    lw = max(8, round(w * scale))
    lh = max(1, round(logo.height * lw / logo.width))
    if lh > h * 0.4:
        lh = round(h * 0.4)
        lw = max(1, round(logo.width * lh / logo.height))
    small = logo.resize((lw, lh), Image.Resampling.LANCZOS)
    m = round(0.03 * min(w, h))
    x = m if position.endswith("left") else w - lw - m
    y = m if position.startswith("top") else h - lh - m
    return small, x, y


def _with_opacity(img: Image.Image, opacity: float) -> Image.Image:
    if opacity >= 1:
        return img
    r, g, b, a = img.split()
    a = a.point(lambda v: round(v * opacity))
    return Image.merge("RGBA", (r, g, b, a))


def choose_logo(
    background: Image.Image, light: bytes | None, dark: bytes | None, variant: str
) -> bytes | None:
    """`light` is the logo drawn for dark backgrounds, `dark` the one for light backgrounds."""
    if variant == "light" or dark is None:
        return light or dark
    if variant == "dark" or light is None:
        return dark or light
    lum = ImageStat.Stat(background.convert("L")).mean[0]
    return dark if lum > 140 else light


def render_watermark_frame(width: int, height: int, logo_data: bytes, wm: Watermark) -> bytes:
    logo = open_logo(logo_data)
    small, x, y = _place((width, height), logo, wm.position, wm.scale)
    frame = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    frame.alpha_composite(_with_opacity(small, wm.opacity), (x, y))
    buf = io.BytesIO()
    frame.save(buf, "PNG")
    return buf.getvalue()


MAX_BRAND_PIXELS = 40_000_000  # an 8K image; decoding is ~4 bytes per pixel in RGBA


def overlay_logo(
    image_data: bytes, light: bytes | None, dark: bytes | None, wm: Watermark
) -> tuple[bytes, str]:
    """Composite the brand logo onto an image. Returns PNG bytes and the variant used (light or dark)."""
    if not (light or dark):
        raise ValueError("The brand kit has no logo.")
    with Image.open(io.BytesIO(image_data)) as im:
        if im.width * im.height > MAX_BRAND_PIXELS:
            raise ValueError(f"the image is too large ({im.width}x{im.height}); at most 40 megapixels")
        opaque = im.mode in ("RGB", "L", "P", "CMYK", "YCbCr")
        base = im.convert("RGBA")
    ref, x, y = _place(base.size, open_logo(light or dark or b""), wm.position, wm.scale)
    chosen = choose_logo(base.crop((x, y, x + ref.width, y + ref.height)), light, dark, wm.variant)
    small, x, y = _place(base.size, open_logo(chosen or b""), wm.position, wm.scale)
    base.alpha_composite(_with_opacity(small, wm.opacity), (x, y))
    buf = io.BytesIO()
    (base.convert("RGB") if opaque else base).save(buf, "PNG")
    return buf.getvalue(), "dark" if dark is not None and chosen is dark else "light"


# ---------------------------------------------------------------------------- fonts


@dataclass(frozen=True)
class ValidFont:
    data: bytes  # TrueType/OpenType (sfnt) bytes
    family: str
    style: str
    format: Literal["ttf", "otf"]
    source_format: str


def validate_font(data: bytes) -> ValidFont:
    """Accept TTF, OTF or WOFF2. Parses every table with fontTools; WOFF2 is converted to sfnt."""
    from fontTools.ttLib import TTFont, TTLibError

    if not data or len(data) > MAX_FONT_BYTES:
        raise ValueError("Fonts must be between 1 byte and 10 MB.")
    magic = data[:4]
    if magic == b"wOF2":
        source = "woff2"
    elif magic in (b"\x00\x01\x00\x00", b"true"):
        source = "ttf"
    elif magic == b"OTTO":
        source = "otf"
    else:
        raise ValueError("Upload a TrueType (.ttf), OpenType (.otf) or WOFF2 (.woff2) font.")
    try:
        font = TTFont(io.BytesIO(data), lazy=False)
        # Decompile every table: a malformed font fails here, not later in the renderer.
        for tag in list(font.keys()):
            _ = font[tag]
        if "name" not in font or "cmap" not in font:
            raise ValueError("The font has no name or character map table.")
        family = font["name"].getBestFamilyName() or ""
        style = font["name"].getBestSubFamilyName() or ""
        fmt: Literal["ttf", "otf"] = "otf" if "CFF " in font or "CFF2" in font else "ttf"
        out = io.BytesIO()
        font.flavor = None
        font.save(out)
    except ValueError:
        raise
    except (TTLibError, Exception) as e:  # fontTools raises many kinds of errors on bad input
        raise ValueError("The file is not a valid font.") from e
    family = safe_family(family, "")
    if not family:
        raise ValueError("The font has no family name.")
    return ValidFont(out.getvalue(), family, style[:60], fmt, source)
