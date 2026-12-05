# SPDX-License-Identifier: AGPL-3.0-or-later
"""Post text: rendering (body + hashtags + link), per-platform character counting, hashtags and Bluesky facets.

Counting follows each platform's own rules as far as they are public:
- Mastodon: grapheme clusters; every URL counts as 23 characters; a remote mention counts only its user part.
- Bluesky: grapheme clusters (300), and at most 3000 UTF-8 bytes.
- X: weighted length (twitter-text v3) of the NFC-normalised text: most Latin, punctuation and symbols count
  1, everything else (CJK) 2, an emoji (a whole sequence: ZWJ families, skin tones, flags, keycaps) 2; every URL
  counts 23.
- TikTok: UTF-16 code units ("UTF-16 runes" in its Content Posting API), so an emoji outside the Basic
  Multilingual Plane counts 2 and a combining accent counts on its own.
- Others (Instagram, Facebook, LinkedIn, YouTube): UTF-16 code units as well. These platforms do not document
  their unit; their back ends measure strings in UTF-16, and it is never less than the code-point count, so a
  text this accepts is not refused by the platform. YouTube's description is also limited to 5000 UTF-8 bytes.
"""

from __future__ import annotations

import re
import unicodedata

import regex

URL_RE = re.compile(r"https?://[^\s<>\"']+[^\s<>\"'.,;:!?)\]]", re.IGNORECASE)
HASHTAG_RE = regex.compile(r"(?<![\w#])#([\p{L}\p{N}_]*\p{L}[\p{L}\p{N}_]*)")
MENTION_RE = re.compile(r"(?<![\w@])@([A-Za-z0-9_]+)@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")
URL_WEIGHT = 23
MAX_HASHTAGS = 30

# twitter-text v3 configuration: ranges with weight 100 (= 1 character); everything else weighs 200.
_X_LIGHT = ((0, 4351), (8192, 8205), (8208, 8223), (8242, 8247))


def graphemes(text: str) -> int:
    return len(regex.findall(r"\X", text))


def truncate_graphemes(text: str, limit: int, ellipsis: str = "…") -> str:
    """At most `limit` code points, cut between grapheme clusters (never inside an emoji sequence or between a
    letter and its accent), with `ellipsis` when something was cut."""
    if len(text) <= limit:
        return text
    out, n = [], len(ellipsis)
    for cluster in regex.findall(r"\X", text):
        if n + len(cluster) > limit:
            break
        out.append(cluster)
        n += len(cluster)
    return "".join(out).rstrip() + ellipsis


def normalise_hashtag(tag: str) -> str:
    """'#Summer Sale!' -> 'SummerSale'. Empty if nothing usable is left."""
    tag = unicodedata.normalize("NFC", tag).strip().lstrip("#")
    return "".join(ch for ch in tag if ch.isalnum() or ch == "_")[:100]


def clean_hashtags(tags: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for t in tags:
        n = normalise_hashtag(t)
        if n and not n.isdigit() and n.lower() not in seen:
            seen.add(n.lower())
            out.append(n)
    return out[:MAX_HASHTAGS]


def hashtags_in(text: str) -> list[str]:
    return [m.group(1) for m in HASHTAG_RE.finditer(text)]


def render(body: str, hashtags: list[str], link_url: str = "", *, include_link: bool = True) -> str:
    """The text that is published: the body, then the link (if not already in it), then missing hashtags."""
    text = (body or "").strip()
    if include_link and link_url and link_url not in text:
        text = f"{text}\n\n{link_url}" if text else link_url
    present = {h.lower() for h in hashtags_in(text)}
    tags = [t for t in clean_hashtags(hashtags) if t.lower() not in present]
    if tags:
        tail = " ".join(f"#{t}" for t in tags)
        text = f"{text}\n\n{tail}" if text else tail
    return text


def _urls_as_placeholders(text: str) -> str:
    return URL_RE.sub("x" * URL_WEIGHT, text)


def count_mastodon(text: str) -> int:
    t = _urls_as_placeholders(text)
    t = MENTION_RE.sub(lambda m: "@" + m.group(1), t)
    return graphemes(t)


def count_graphemes(text: str) -> int:
    return graphemes(text)


def count_codepoints(text: str) -> int:
    return len(text)


def count_utf16(text: str) -> int:
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def count_x(text: str) -> int:
    """Weighted length as X counts it (280 is the limit for most accounts)."""
    text = unicodedata.normalize("NFC", text)
    total = 0
    pos = 0
    for m in URL_RE.finditer(text):
        total += _x_weight(text[pos : m.start()]) + URL_WEIGHT
        pos = m.end()
    return total + _x_weight(text[pos:])


_EMOJI = regex.compile(r"[\p{Emoji_Presentation}\p{Regional_Indicator}\u20e3\ufe0f]")


def _x_weight(s: str) -> int:
    n = 0
    for cluster in regex.findall(r"\X", s):
        # An emoji, or an emoji sequence (ZWJ, skin tone, flags, keycaps, text symbols shown as emoji with
        # U+FE0F), counts as one character of weight 2.
        if _EMOJI.search(cluster) or (
            len(cluster) > 1 and any(unicodedata.category(c) == "So" or ord(c) > 0xFFFF for c in cluster)
        ):
            n += 2
            continue
        for ch in cluster:
            cp = ord(ch)
            n += 1 if any(lo <= cp <= hi for lo, hi in _X_LIGHT) else 2
    return n


def utf8_len(text: str) -> int:
    return len(text.encode("utf-8"))


def bluesky_facets(text: str) -> list[dict]:
    """Rich-text facets for links and hashtags (byte offsets into the UTF-8 text)."""
    facets: list[dict] = []
    for m in URL_RE.finditer(text):
        start = utf8_len(text[: m.start()])
        facets.append(
            {
                "index": {"byteStart": start, "byteEnd": start + utf8_len(m.group(0))},
                "features": [{"$type": "app.bsky.richtext.facet#link", "uri": m.group(0)}],
            }
        )
    for m in HASHTAG_RE.finditer(text):
        tag = m.group(1)
        if len(tag) > 64:
            continue
        start = utf8_len(text[: m.start()])
        facets.append(
            {
                "index": {"byteStart": start, "byteEnd": start + utf8_len(m.group(0))},
                "features": [{"$type": "app.bsky.richtext.facet#tag", "tag": tag}],
            }
        )
    return sorted(facets, key=lambda f: f["index"]["byteStart"])


def split_title(text: str, limit: int = 100) -> tuple[str, str]:
    """For video platforms: the first line is the title (trimmed to `limit`), the whole text the description."""
    first = next((line.strip() for line in text.splitlines() if line.strip()), "")
    title = first.replace("<", "").replace(">", "")
    return truncate_graphemes(title, limit), text
