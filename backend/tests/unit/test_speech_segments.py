# SPDX-License-Identifier: AGPL-3.0-or-later
"""Segments and languages for Qwen3-ASR (services/speech/app/segments.py): voice-activity regions become
subtitle cues of bounded length, and language codes map to Qwen3-ASR's language names and back."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest

SPEECH = Path(__file__).resolve().parents[3] / "services" / "speech"
pytestmark = pytest.mark.skipif(
    not (SPEECH / "app" / "segments.py").is_file(), reason="services/speech not present"
)
R = 16000


@pytest.fixture(scope="module")
def seg():
    sys.path.insert(0, str(SPEECH))
    try:
        yield importlib.import_module("app.segments")
    finally:
        sys.path.remove(str(SPEECH))
        for name in [m for m in sys.modules if m == "app" or m.startswith("app.")]:
            del sys.modules[name]


def sec(*pairs):
    return [(int(a * R), int(b * R)) for a, b in pairs]


def test_close_regions_merge_up_to_the_limit(seg):
    speech = sec((0, 4), (4.5, 9), (9.8, 15), (15.5, 22))
    assert seg.plan_segments(speech, 30 * R, R, 20) == sec((0, 15), (15.5, 22))


def test_long_pauses_keep_regions_apart(seg):
    assert seg.plan_segments(sec((0, 2), (5, 7)), 10 * R, R, 20) == sec((0, 2), (5, 7))


def test_long_region_is_cut_into_equal_parts(seg):
    out = seg.plan_segments(sec((0, 50)), 50 * R, R, 20)
    assert len(out) == 3 and out[0][0] == 0 and out[-1][1] == 50 * R
    assert all(b - a <= 20 * R for a, b in out)
    assert all(out[i][1] == out[i + 1][0] for i in range(len(out) - 1))  # no audio lost or repeated


def test_overlaps_and_bounds_are_clipped(seg):
    # Padded VAD regions can overlap each other and run past the end of the audio.
    out = seg.plan_segments([(-100, 3 * R), (2 * R, 5 * R), (40 * R, 60 * R)], 50 * R, R, 4, join_gap_s=0)
    assert out[:2] == sec((0, 3), (3, 5))  # the overlap is transcribed once
    assert out[2][0] == 40 * R and out[-1][1] == 50 * R and len(out) == 5  # 10 s left: three parts
    assert all(a < b for a, b in out)
    assert all(out[i][1] <= out[i + 1][0] for i in range(len(out) - 1))


def test_no_speech_no_segments(seg):
    assert seg.plan_segments([], 10 * R, R, 20) == []
    assert seg.plan_segments([(5 * R, 5 * R)], 10 * R, R, 20) == []


def test_languages(seg):
    assert seg.qwen_language(None) is None and seg.qwen_language(" ") is None
    assert seg.qwen_language("hi") == "Hindi"
    assert seg.qwen_language("en-US") == "English"
    assert seg.qwen_language("zh_CN") == "Chinese"
    assert seg.qwen_language("tl") == "Filipino"  # Whisper's code for Filipino
    assert seg.qwen_language("Hindi") == "Hindi"
    with pytest.raises(KeyError):
        seg.qwen_language("sw")  # Swahili: Whisper only
    assert seg.language_code("Hindi") == "hi"
    assert seg.language_code("Hindi,English") == "hi"  # mixed speech: the first language
    assert seg.language_code("Cantonese") == "yue"
    assert seg.language_code(None) == ""


def test_join_texts(seg):
    assert seg.join_texts([" Hello. ", "", "World."], "en") == "Hello. World."
    assert seg.join_texts(["你好。", "世界。"], "zh") == "你好。世界。"
