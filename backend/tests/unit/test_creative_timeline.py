# SPDX-License-Identifier: AGPL-3.0-or-later
"""Timeline validation, templates and placeholders, presets and subtitle handling (no FFmpeg needed)."""

from __future__ import annotations

import uuid

import pytest
from pydantic import ValidationError

from virelo.creative import subtitles as subs
from virelo.creative import timeline as tl
from virelo.creative.presets import PRESETS, QUALITY
from virelo.creative.render import RenderIn
from virelo.creative.templates import BUILTIN

A = str(uuid.uuid4())


def test_minimal_timeline_defaults():
    t = tl.Timeline.model_validate({"clips": [{"asset_id": A}]})
    c = t.clips[0]
    assert c.transition.type == "cut" and c.in_s == 0 and c.out_s is None and t.fps == 30 and t.fit == "smart"
    assert tl.asset_ids(t) == [uuid.UUID(A)] and tl.problems(t) == []


@pytest.mark.parametrize(
    "data",
    [
        {"clips": [{"asset_id": A, "in_s": 5, "out_s": 4}]},  # out before in
        {"clips": [{"asset_id": A, "in_s": -1}]},
        {"clips": [{}]},  # neither a file nor a placeholder
        {"clips": [{"asset_id": A, "shell": "rm -rf /"}]},  # unknown fields are refused
        {"clips": [{"asset_id": A, "transition": {"type": "wipe"}}]},
        {"clips": [{"asset_id": A, "transition": {"type": "crossfade", "duration_s": 10}}]},
        {"clips": [{"asset_id": A, "volume": 5}]},
        {"clips": [{"asset_id": "../../etc/passwd"}]},
        {"clips": [{"asset_id": A, "id": "a b;c"}]},
        {"clips": [{"asset_id": A}] * 61},
        {"clips": [{"asset_id": A, "id": "x"}, {"asset_id": A, "id": "x"}]},  # duplicate ids
        {"audio": [{"asset_id": A, "role": "narration"}]},
        {"overlays": [{"text": "hi", "start_s": 3, "end_s": 2}]},
        {"overlays": [{"text": "\x00\x01"}]},
        {"overlays": [{"text": "x" * 301}]},
        {"overlays": [{"text": "hi", "color": "red"}]},
        {"captions": {"asset_id": A, "language": "en;rm"}},
        {"fps": 60},
        {"background": "#12345"},
        {"clips": [{"placeholder": "Bad Name"}]},
    ],
)
def test_invalid_timelines_are_refused(data):
    with pytest.raises(ValidationError):
        tl.Timeline.model_validate(data)


def test_overlay_text_is_cleaned_of_control_characters():
    o = tl.TextOverlay(text="  Hello\x07 world\n second  ")
    assert o.text == "Hello world\n second"


def test_placeholders_variables_and_fill():
    t = tl.Timeline.model_validate(
        {
            "clips": [{"placeholder": "hero"}, {"asset_id": A}],
            "audio": [{"placeholder": "music", "role": "music"}],
            "captions": {"placeholder": "subs"},
            "overlays": [{"text": "{{headline}} - {{ cta }}"}],
        }
    )
    assert tl.placeholders(t) == {
        "hero": "video or image",
        "music": "audio",
        "subs": "subtitles (.srt or .vtt)",
    }
    assert tl.text_variables(t) == ["headline", "cta"]
    assert len(tl.problems(t)) == 2
    hero, music = uuid.uuid4(), uuid.uuid4()
    f = tl.fill(t, {"hero": hero, "music": music, "unknown": uuid.uuid4()}, {"headline": "Big news"})
    assert f.clips[0].asset_id == hero and f.clips[0].placeholder is None
    assert f.audio[0].asset_id == music
    assert tl.placeholders(f) == {"subs": "subtitles (.srt or .vtt)"}
    assert f.overlays[0].text == "Big news - {{ cta }}"
    assert tl.asset_ids(f) == [hero, uuid.UUID(A), music]


def test_builtin_templates_are_valid_and_list_their_placeholders():
    assert {"product-promo-15s", "talking-head-captions", "slideshow"} <= set(BUILTIN)
    for b in BUILTIN.values():
        pub = b.public()
        assert pub["id"] == f"builtin:{b.key}" and pub["preset"] in PRESETS
        t = tl.Timeline.model_validate(pub["timeline"])
        assert tl.placeholders(t) and not tl.asset_ids(t)
    promo = BUILTIN["product-promo-15s"].public()
    assert set(promo["placeholders"]) == {"shot_1", "shot_2", "shot_3", "music", "voiceover"}
    assert promo["variables"] == ["headline", "call_to_action"]
    total = sum(c["duration_s"] for c in promo["timeline"]["clips"]) - 2 * 0.5
    assert total == 15


def test_presets_have_even_sizes_matching_their_aspect():
    ratio = {"16:9": 16 / 9, "9:16": 9 / 16, "1:1": 1.0, "4:5": 0.8}
    assert {p.aspect for p in PRESETS.values()} == set(ratio)
    for p in PRESETS.values():
        assert p.width % 2 == 0 and p.height % 2 == 0
        assert abs(p.width / p.height - ratio[p.aspect]) < 0.01, p.key
    assert PRESETS["instagram_feed"].max_seconds == 60 and PRESETS["youtube_shorts"].max_seconds == 180
    assert set(QUALITY) == {"draft", "standard", "high"}


def test_render_input_is_bounded():
    t = {"clips": [{"asset_id": A}]}
    assert RenderIn.model_validate({"timeline": t}).preset == "landscape"
    for bad in ({"preset": "imax"}, {"quality": "lossless"}, {"name": "x" * 121}):
        with pytest.raises(ValidationError):
            RenderIn.model_validate({"timeline": t, **bad})


# ---------------------------------------------------------------------------- subtitles

SRT = b"""1
00:00:01,000 --> 00:00:02,500
Hello {\\an8}<b>world</b>

2
00:00:03,000 --> 00:00:04,000
Line one
Line two\x07
"""

VTT = b"WEBVTT\n\nNOTE comment\n\n00:01.000 --> 00:02.000 align:start\n<v Roger>Hi there\n\n1:02:03.5 --> 1:02:04.25\nLate\n"


def test_parse_srt_strips_markup_and_controls():
    cues = subs.parse(SRT)
    assert [(c.start, c.end) for c in cues] == [(1.0, 2.5), (3.0, 4.0)]
    assert cues[0].text == "Hello world"
    assert cues[1].text == "Line one\nLine two"


def test_parse_vtt_and_times():
    cues = subs.parse(VTT)
    assert cues[0].text == "Hi there" and cues[0].start == 1.0
    assert cues[1].start == pytest.approx(3723.5) and cues[1].end == pytest.approx(3724.25)


def test_braces_and_backslashes_cannot_reach_libass():
    cues = subs.parse(b"1\n00:00:00,000 --> 00:00:01,000\n{\\fnEvil}a {b} c\\N\n")
    assert "{" not in cues[0].text and "\\" not in cues[0].text


@pytest.mark.parametrize(
    "data", [b"", b"not subtitles at all", b"\x00\x01\x02" * 10, b"x" * (2 * 1024**2 + 1)]
)
def test_parse_rejects_non_subtitles(data):
    with pytest.raises(subs.SubtitleError):
        subs.parse(data)


def test_shift_and_write_srt():
    cues = subs.parse(SRT)
    moved = subs.shift(cues, 2.0, until=5.5)
    assert [(c.start, c.end) for c in moved] == [(3.0, 4.5), (5.0, 5.5)]
    assert subs.shift(cues, -2.6) == [subs.Cue(0.4, 1.4, "Line one\nLine two")]
    out = subs.to_srt(moved)
    assert out.startswith("1\n00:00:03,000 --> 00:00:04,500\nHello world\n")
    assert subs.parse(out.encode()) == moved
