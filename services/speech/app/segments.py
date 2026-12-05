# SPDX-License-Identifier: AGPL-3.0-or-later
"""Segments for engines that transcribe without timestamps (Qwen3-ASR).

Voice activity detection finds the speech; neighbouring regions are merged into segments of at most
`max_s` seconds, which are transcribed one by one (in batches) and become the subtitle cues. This gives
timestamps in every language, unlike Qwen3-ForcedAligner, which supports 11 languages and not Hindi.

Pure functions on sample offsets: no NumPy, no models.
"""

from __future__ import annotations

# ISO 639-1 (Whisper-style) codes for the languages Qwen3-ASR supports, mapped to its language names.
QWEN_ASR_LANGUAGES = {
    "ar": "Arabic",
    "cs": "Czech",
    "da": "Danish",
    "de": "German",
    "el": "Greek",
    "en": "English",
    "es": "Spanish",
    "fa": "Persian",
    "fi": "Finnish",
    "fil": "Filipino",
    "fr": "French",
    "hi": "Hindi",
    "hu": "Hungarian",
    "id": "Indonesian",
    "it": "Italian",
    "ja": "Japanese",
    "ko": "Korean",
    "mk": "Macedonian",
    "ms": "Malay",
    "nl": "Dutch",
    "pl": "Polish",
    "pt": "Portuguese",
    "ro": "Romanian",
    "ru": "Russian",
    "sv": "Swedish",
    "th": "Thai",
    "tr": "Turkish",
    "vi": "Vietnamese",
    "yue": "Cantonese",
    "zh": "Chinese",
}
_NAME_TO_CODE = {name.lower(): code for code, name in QWEN_ASR_LANGUAGES.items()}
_ALIASES = {"tl": "fil"}  # Whisper calls Filipino "tl" (Tagalog)
# Written without spaces between words: segments are joined without one.
NO_SPACE = frozenset({"zh", "yue", "ja", "th"})


def qwen_language(code: str | None) -> str | None:
    """'hi', 'en-US', 'zh-cn' -> the Qwen3-ASR name; None for auto-detection. KeyError if unsupported."""
    if not code or not code.strip():
        return None
    key = code.strip().lower().replace("_", "-")
    key = _ALIASES.get(key, key)
    if key in QWEN_ASR_LANGUAGES:
        return QWEN_ASR_LANGUAGES[key]
    base = _ALIASES.get(key.split("-", 1)[0], key.split("-", 1)[0])
    if base in QWEN_ASR_LANGUAGES:
        return QWEN_ASR_LANGUAGES[base]
    if key in _NAME_TO_CODE:  # a language name such as "Hindi"
        return QWEN_ASR_LANGUAGES[_NAME_TO_CODE[key]]
    raise KeyError(code)


def language_code(name: str | None) -> str:
    """Qwen3-ASR's detected language ('Hindi', or 'Hindi,English' for mixed speech) -> 'hi'."""
    first = (name or "").split(",", 1)[0].strip().lower()
    return _NAME_TO_CODE.get(first, first)


def join_texts(texts: list[str], code: str) -> str:
    parts = [t.strip() for t in texts if t and t.strip()]
    return ("" if code in NO_SPACE else " ").join(parts)


def plan_segments(
    speech: list[tuple[int, int]],
    total: int,
    rate: int,
    max_s: float,
    join_gap_s: float = 1.0,
) -> list[tuple[int, int]]:
    """Merge speech regions [(start, end) in samples] into segments of at most max_s seconds.

    Neighbours are merged while the result stays within max_s and the pause between them is at most
    join_gap_s; a region longer than max_s is cut into equal parts. Regions are clipped to [0, total].
    """
    max_n = max(1, int(max_s * rate))
    gap_n = int(join_gap_s * rate)
    regions = sorted((max(0, s), min(total, e)) for s, e in speech)
    regions = [(s, e) for s, e in regions if e > s]
    out: list[tuple[int, int]] = []
    for s, e in regions:
        if out and s < out[-1][1]:
            s = out[-1][1]  # padded regions can overlap: never transcribe the same audio twice
            if e <= s:
                continue
        if out and s - out[-1][1] <= gap_n and e - out[-1][0] <= max_n:
            out[-1] = (out[-1][0], max(out[-1][1], e))
            continue
        if e - s <= max_n:
            out.append((s, e))
            continue
        parts = -(-(e - s) // max_n)  # ceil
        step = -(-(e - s) // parts)
        out.extend((p, min(e, p + step)) for p in range(s, e, step))
    return out
