# SPDX-License-Identifier: AGPL-3.0-or-later
"""@mentions in comment bodies.

The web app inserts a mention as `@[Display name](user-uuid)`. Only workspace members can be mentioned:
tokens naming anyone else are turned back into plain text before the comment is stored, so a mention can
never be used to notify (or probe for) people outside the workspace.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterable

MENTION_RE = re.compile(
    r"@\[([^\]\n]{1,120})\]\(([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})\)"
)
MAX_MENTIONS = 20


def extract_mentions(body: str) -> list[uuid.UUID]:
    """User ids mentioned in `body`, in order of first appearance, without duplicates."""
    seen: list[uuid.UUID] = []
    for m in MENTION_RE.finditer(body or ""):
        uid = uuid.UUID(m.group(2))
        if uid not in seen:
            seen.append(uid)
        if len(seen) >= MAX_MENTIONS:
            break
    return seen


def keep_mentions(body: str, allowed: Iterable[uuid.UUID]) -> str:
    """Turn mention tokens for anyone not in `allowed` into plain `@name` text."""
    ok = set(allowed)

    def repl(m: re.Match[str]) -> str:
        return m.group(0) if uuid.UUID(m.group(2)) in ok else f"@{m.group(1)}"

    return MENTION_RE.sub(repl, body or "")


def plain_text(body: str) -> str:
    """The body as people read it: `@[Ana](id)` becomes `@Ana`."""
    return MENTION_RE.sub(lambda m: f"@{m.group(1)}", body or "")


def excerpt(body: str, limit: int = 160) -> str:
    text = " ".join(plain_text(body).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"
