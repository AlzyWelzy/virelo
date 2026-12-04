# SPDX-License-Identifier: AGPL-3.0-or-later
"""Subtitle files: parse SRT or WebVTT, sanitise, shift, and write clean SRT for FFmpeg.

The renderer never hands a user's subtitle file to FFmpeg as it is. It is parsed into cues and written out
again, so markup that libass would interpret (`{\\...}` override blocks, HTML-like tags), stray control
characters and absurd sizes never reach the encoder.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

MAX_BYTES = 2 * 1024**2
MAX_CUES = 5000
MAX_CUE_CHARS = 400

_TIME = re.compile(r"(?:(\d{1,3}):)?(\d{1,2}):(\d{1,2})[.,](\d{1,3})")
_ARROW = re.compile(rf"^\s*({_TIME.pattern})\s*-->\s*({_TIME.pattern})")
_TAG = re.compile(r"<[^>\n]{0,200}>")
_ASS = re.compile(r"\{\\[^}\n]{0,200}\}")


class SubtitleError(ValueError):
    pass


@dataclass(frozen=True)
class Cue:
    start: float
    end: float
    text: str


def _secs(h: str | None, m: str, s: str, ms: str) -> float:
    return int(h or 0) * 3600 + int(m) * 60 + int(s) + int(ms.ljust(3, "0")[:3]) / 1000


def _clean(text: str) -> str:
    text = _ASS.sub("", text)
    text = _TAG.sub("", text)
    text = text.replace("{", "(").replace("}", ")").replace("\\", "/")
    lines = ["".join(ch for ch in ln if ch >= " " and ch != "\x7f").strip() for ln in text.split("\n")]
    return "\n".join(ln for ln in lines if ln)[:MAX_CUE_CHARS]


def parse(data: bytes) -> list[Cue]:
    """Parse SRT or WebVTT. Raises SubtitleError for anything that is not a subtitle file."""
    if len(data) > MAX_BYTES:
        raise SubtitleError("The subtitle file is larger than 2 MB.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = data.decode("cp1252")
        except UnicodeDecodeError as e:
            raise SubtitleError("The subtitle file is not text.") from e
    if "\x00" in text:
        raise SubtitleError("The subtitle file is not text.")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    cues: list[Cue] = []
    for block in re.split(r"\n\s*\n", text):
        lines = block.split("\n")
        for i, ln in enumerate(lines):
            m = _ARROW.match(ln)
            if not m:
                continue
            g = m.groups()
            start = _secs(g[1], g[2], g[3], g[4])
            end = _secs(g[6], g[7], g[8], g[9])
            body = _clean("\n".join(lines[i + 1 :]))
            if body and end > start:
                cues.append(Cue(start, end, body))
                if len(cues) > MAX_CUES:
                    raise SubtitleError(f"The subtitle file has more than {MAX_CUES} cues.")
            break
    if not cues:
        raise SubtitleError("No subtitles found (expected an .srt or .vtt file).")
    cues.sort(key=lambda c: c.start)
    return cues


def shift(cues: list[Cue], offset: float, until: float | None = None) -> list[Cue]:
    """Move cues by `offset` seconds; drop those that end before 0 or start after `until`."""
    out = []
    for c in cues:
        s, e = round(c.start + offset, 3), round(c.end + offset, 3)
        if e <= 0 or (until is not None and s >= until):
            continue
        out.append(Cue(max(0.0, s), e if until is None else min(e, until), c.text))
    return out


def _ts(t: float) -> str:
    ms = round(t * 1000)
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def to_srt(cues: list[Cue]) -> str:
    return "\n".join(f"{i}\n{_ts(c.start)} --> {_ts(c.end)}\n{c.text}\n" for i, c in enumerate(cues, 1))
