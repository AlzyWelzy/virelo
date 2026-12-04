# SPDX-License-Identifier: AGPL-3.0-or-later
"""@mention parsing: only workspace members survive, everyone else becomes plain text."""

from __future__ import annotations

import uuid

from virelo.collab import mentions

A = uuid.UUID("11111111-1111-4111-8111-111111111111")
B = uuid.UUID("22222222-2222-4222-8222-222222222222")


def test_extract_in_order_without_duplicates():
    body = f"hi @[Ana]({A}) and @[Bo]({B}), again @[Ana]({A})"
    assert mentions.extract_mentions(body) == [A, B]


def test_extract_ignores_malformed_tokens():
    assert mentions.extract_mentions("mail me @ana or @[x](not-a-uuid) or @[](" + str(A) + ")") == []


def test_extract_is_capped():
    body = " ".join(f"@[u{i}]({uuid.uuid4()})" for i in range(50))
    assert len(mentions.extract_mentions(body)) == mentions.MAX_MENTIONS


def test_keep_only_allowed():
    body = f"@[Ana]({A}) meet @[Mallory]({B})"
    assert mentions.keep_mentions(body, {A}) == f"@[Ana]({A}) meet @Mallory"


def test_plain_text_and_excerpt():
    body = f"Look   at\nthis @[Ana]({A})"
    assert mentions.plain_text(body) == "Look   at\nthis @Ana"
    assert mentions.excerpt(body) == "Look at this @Ana"
    long = mentions.excerpt("word " * 100, limit=20)
    assert len(long) <= 20 and long.endswith("…")
