# SPDX-License-Identifier: AGPL-3.0-or-later
"""Keep generated-media links in an answer truthful.

Models sometimes "rewrite" the link a media tool returned into a URL that does not exist (even one on another
site). After the turn, this replaces any Markdown image or link that does not point at one of this server's
assets with nothing, and appends the real links the tools returned that the answer is missing. Pure function,
safe to call inside a Temporal workflow.
"""

from __future__ import annotations

import re
from typing import Any

MEDIA_TOOLS = {"create_image", "create_speech", "create_video"}
_ASSET = r"/api/assets/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/content"
_LINK = re.compile(r"!?\[[^\]\n]*\]\((" + _ASSET + r")\)")
# Markdown images whose target is not a local asset, e.g. ![x](https://example.com/made-up.png)
_FOREIGN_IMAGE = re.compile(r"!\[([^\]\n]*)\]\((?!/api/assets/)[^)\s]+\)")


def tool_media_links(messages: list[Any]) -> list[str]:
    """Markdown links returned by the media tools in this turn's messages, in order, without duplicates."""
    out: list[str] = []
    for m in messages:
        for p in getattr(m, "parts", []) or []:
            if getattr(p, "part_kind", "") == "tool-return" and getattr(p, "tool_name", "") in MEDIA_TOOLS:
                for match in _LINK.finditer(str(p.content)):
                    if match.group(0) not in out:
                        out.append(match.group(0))
    return out


def ensure_media_links(answer: str, links: list[str]) -> str:
    if not links:
        return answer
    text = _FOREIGN_IMAGE.sub("", answer)
    present = {m.group(1) for m in _LINK.finditer(text)}
    missing = [link for link in links if _LINK.search(link).group(1) not in present]  # type: ignore[union-attr]
    if missing:
        text = text.rstrip() + "\n\n" + "\n".join(missing)
    return text
