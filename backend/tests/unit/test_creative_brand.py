# SPDX-License-Identifier: AGPL-3.0-or-later
"""Brand kits: prompt hints, caption styles, overlay frames, logo placement, font validation, and the brand
step of image.generate (no GPU, no database)."""

from __future__ import annotations

import io
import uuid

import pytest
from PIL import Image

from virelo.creative import brand as b
from virelo.jobs.base import JobContext


def _png(color, size=(400, 300), mode="RGB") -> bytes:
    buf = io.BytesIO()
    Image.new(mode, size, color).save(buf, "PNG")
    return buf.getvalue()


def _font(family: str = "Test Brand", flavor: str | None = None, cff: bool = False) -> bytes:
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.t2CharStringPen import T2CharStringPen
    from fontTools.pens.ttGlyphPen import TTGlyphPen

    glyphs = [".notdef", "A"]
    fb = FontBuilder(1000, isTTF=not cff)
    fb.setupGlyphOrder(glyphs)
    fb.setupCharacterMap({ord("A"): "A"})
    if cff:
        pen = T2CharStringPen(500, None)
        pen.moveTo((0, 0)), pen.lineTo((500, 0)), pen.lineTo((250, 700)), pen.closePath()
        cs = pen.getCharString()
        fb.setupCFF(family.replace(" ", ""), {"FullName": family}, {".notdef": cs, "A": cs}, {})
    else:
        pen = TTGlyphPen(None)
        pen.moveTo((0, 0)), pen.lineTo((500, 0)), pen.lineTo((250, 700)), pen.closePath()
        g = pen.glyph()
        fb.setupGlyf({".notdef": g, "A": g})
    fb.setupHorizontalMetrics({n: (500, 0) for n in glyphs})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": family, "styleName": "Bold"})
    fb.setupOS2()
    fb.setupPost()
    if flavor:
        fb.font.flavor = flavor
    buf = io.BytesIO()
    fb.font.save(buf)
    return buf.getvalue()


def _brand(**style) -> b.BrandView:
    return b.BrandView("kit", "Acme", b.BrandStyle(**style), [], None, None, None, None)


def test_prompt_hints_from_style_and_palette():
    kit = _brand(visual_style="flat pastel illustration", palette=[{"name": "Acme blue", "hex": "#1E40AF"}])
    p = b.prompt_with_brand("a robot", kit)
    assert p.startswith("a robot. ") and "flat pastel illustration" in p and "Acme blue #1E40AF" in p
    assert b.prompt_with_brand("a robot", _brand()) == "a robot"
    assert len(b.prompt_with_brand("x" * 3990, kit)) <= 4000


def test_style_input_is_validated():
    for bad in ({"palette": [{"hex": "blue"}]}, {"watermark": {"opacity": 2}}, {"caption_style": {"size": "xxl"}},
                {"caption_style": {"text_color": "#fff; x"}}, {"unknown": 1}):  # fmt: skip
        with pytest.raises(ValueError):
            b.BrandStyle.model_validate(bad)


def test_caption_force_style():
    s = b.caption_force_style(b.CaptionStyle(text_color="#112233", position="top", size="l"), "Evil',x=1:y")
    parts = dict(p.split("=", 1) for p in s.split(","))
    assert parts["FontName"] == "Evilx1y" and parts["PrimaryColour"] == "&H00332211"
    assert (
        parts["Alignment"] == "8"
        and parts["BorderStyle"] == "1"
        and parts["FontSize"] == str(round(0.075 * 288))
    )
    assert b.caption_force_style(b.CaptionStyle(), None).startswith("FontName=DejaVu Sans,")


def test_text_frame_is_transparent_full_frame_with_text_where_asked():
    data = b.render_text_frame(
        640, 360, "Hello", position="top-left", size="l", color="#FF0000", background=None, font_path=None
    )
    im = Image.open(io.BytesIO(data))
    assert im.size == (640, 360) and im.mode == "RGBA"
    alpha = im.getchannel("A")
    assert alpha.getbbox() is not None
    x0, y0, _x1, y1 = alpha.getbbox()
    assert x0 < 100 and y0 < 100 and y1 < 180  # top-left quadrant
    assert im.getpixel((630, 350))[3] == 0  # bottom-right untouched
    boxed = Image.open(io.BytesIO(b.render_text_frame(640, 360, "Hi", position="bottom", size="m", color="#FFFFFF",
                                                      background="#0000FF", font_path=None)))  # fmt: skip
    _, by0, _, _ = boxed.getchannel("A").getbbox()
    assert by0 > 180 and boxed.getpixel((320, by0 + 2))[2] > 150  # a blue box near the bottom


def test_watermark_frame_position_and_opacity():
    logo = _png((255, 255, 255), (100, 50), "RGB")
    wm = b.Watermark(position="top-left", opacity=0.5, scale=0.1)
    im = Image.open(io.BytesIO(b.render_watermark_frame(1000, 500, logo, wm)))
    x0, y0, x1, _y1 = im.getchannel("A").getbbox()
    assert (x0, y0) == (15, 15) and x1 - x0 == 100 and abs(im.getpixel((20, 20))[3] - 128) <= 1


def test_logo_variant_follows_background_brightness():
    light_logo = _png((250, 250, 250), (80, 40))  # for dark backgrounds
    dark_logo = _png((5, 5, 5), (80, 40))  # for light backgrounds
    wm = b.Watermark(position="bottom-right", opacity=1.0, scale=0.2)
    out, used = b.overlay_logo(_png((255, 255, 255)), light_logo, dark_logo, wm)
    assert used == "dark" and Image.open(io.BytesIO(out)).getpixel((360, 270))[:3] == (5, 5, 5)
    out, used = b.overlay_logo(_png((0, 0, 0)), light_logo, dark_logo, wm)
    assert used == "light" and Image.open(io.BytesIO(out)).getpixel((360, 270))[:3] == (250, 250, 250)
    _, used = b.overlay_logo(_png((255, 255, 255)), light_logo, None, wm)
    assert used == "light"


@pytest.mark.parametrize(
    "data", [b"<svg xmlns='http://www.w3.org/2000/svg'/>", b"\x89PNG\r\n\x1a\nbroken", b""]
)
def test_bad_logos_are_refused(data):
    with pytest.raises(ValueError):
        b.open_logo(data)


def test_valid_fonts_and_woff2_conversion():
    ttf = b.validate_font(_font())
    assert (ttf.family, ttf.format, ttf.source_format) == ("Test Brand", "ttf", "ttf")
    assert ttf.data[:4] == b"\x00\x01\x00\x00" and ttf.style == "Bold"
    otf = b.validate_font(_font("Other Face", cff=True))
    assert otf.format == "otf" and otf.data[:4] == b"OTTO"
    woff2 = _font("Web Face", flavor="woff2")
    assert woff2[:4] == b"wOF2"
    conv = b.validate_font(woff2)
    assert (
        conv.source_format == "woff2" and conv.data[:4] == b"\x00\x01\x00\x00" and conv.family == "Web Face"
    )
    from PIL import ImageFont

    ImageFont.truetype(io.BytesIO(conv.data), 20)  # usable by the renderer


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"OTTO" + b"\x00" * 50,
        b"\x00\x01\x00\x00garbage-table-directory",
        b"%PDF-1.7",
        b"x" * 100,
        b"wOF2broken",
    ],
)
def test_invalid_fonts_are_refused(data):
    with pytest.raises(ValueError):
        b.validate_font(data)


def test_font_size_limit():
    with pytest.raises(ValueError, match="10 MB"):
        b.validate_font(b"\x00\x01\x00\x00" + b"\x00" * (10 * 1024**2))


def test_font_for_role_falls_back():
    kit = b.BrandView("k", "K", b.BrandStyle(), [b.FontRef(asset_id=str(uuid.uuid4()), family="H", role="heading")],
                      None, None, None, None)  # fmt: skip
    assert kit.font_for("caption").family == "H" and kit.font_for("body").family == "H"
    assert _brand().font_for("heading") is None
    assert kit.color("text", "#FFFFFF") == "#FFFFFF"


async def test_image_generate_applies_brand_prompt_and_logo(monkeypatch):
    from virelo.creative import service
    from virelo.jobs.handlers import media
    from virelo.media.comfy import ComfyOutput, ComfyResult

    kit = _brand(visual_style="neon", palette=[{"name": "Pink", "hex": "#FF00AA", "role": "primary"}])
    kit.style.watermark = b.Watermark(position="bottom-right", opacity=1, scale=0.25)
    logo = _png((0, 255, 0), (40, 20))
    prompts, stored = [], []

    async def fake_branding(ws, kit_id, with_logo):
        assert with_logo
        return service.ImageBranding(kit, logo, None)

    async def fake_comfy(ctx, template, params):
        prompts.append(params["prompt"])
        return ComfyResult(
            "p",
            template,
            1,
            params,
            ["m"],
            [ComfyOutput("9", "a.webp", "", "output", "image/webp", _png((0, 0, 0)))],
            {},
        )

    async def fake_store(ctx, result, **kw):
        stored.append(result)
        return {"asset_ids": [str(uuid.uuid4())], "seed": 1}

    monkeypatch.setattr(service, "image_branding", fake_branding)
    monkeypatch.setattr(media, "_comfy", fake_comfy)
    monkeypatch.setattr(media, "_store_comfy", fake_store)

    async def nothing_stored(ctx, slot):
        return None

    monkeypatch.setattr(media, "_stored", nothing_stored)
    ctx = JobContext(
        job_id=uuid.uuid4(), workspace_id=uuid.uuid4(), user_id=uuid.uuid4(), kind="image.generate", input={}
    )

    async def no_progress(fraction, note=""):
        pass

    ctx.progress = no_progress  # type: ignore[method-assign]
    await media.image_generate(ctx, media.ImageGenerateIn(prompt="a cat", brand_kit_id=uuid.uuid4()))
    assert prompts == ["a cat. Visual style: neon. Brand colour palette: Pink #FF00AA"]
    out = stored[0].outputs[0]
    assert out.filename == "a.png" and out.content_type == "image/png"
    assert Image.open(io.BytesIO(out.data)).getpixel((380, 285))[:3] == (0, 255, 0)  # logo bottom-right
    assert stored[0].params["brand_kit_id"] == "kit" and stored[0].params["brand_logo"] is True


async def test_image_generate_without_brand_is_unchanged(monkeypatch):
    from virelo.jobs.handlers import media

    async def boom(*a, **k):
        raise AssertionError("no brand kit was requested")

    from virelo.creative import service

    monkeypatch.setattr(service, "image_branding", boom)
    assert media.ImageGenerateIn(prompt="x").brand_kit_id is None
