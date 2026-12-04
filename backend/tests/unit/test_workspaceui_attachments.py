# SPDX-License-Identifier: AGPL-3.0-or-later
"""Chat attachments: the prompt note, text extraction, paging and the read_attachment tool (no services)."""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel

from virelo.agents import attachment_tools as at
from virelo.agents.deps import ChatDeps

U, W, OTHER_WS = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()


def asset(**kw):
    base = dict(
        id=uuid.uuid4(),
        workspace_id=W,
        name="notes.md",
        mime="text/markdown",
        kind="document",
        size_bytes=40,
        storage_key="k/notes.md",
    )
    base.update(kw)
    return SimpleNamespace(**base)


def ctx(ws=W) -> SimpleNamespace:
    return SimpleNamespace(deps=ChatDeps(user_id=str(U), workspace_id=str(ws)))


def fake_db(rows: dict, seen: dict):
    class S:
        async def get(self, model, key):
            return rows.get(key)

    @asynccontextmanager
    async def session(user_id=None, *, is_admin=False):
        seen["user"], seen["admin"] = user_id, is_admin
        yield S()

    return session


@pytest.fixture
def store(monkeypatch):
    blobs: dict[str, bytes] = {}

    async def get_bytes(key, max_bytes=None):
        return blobs[key][:max_bytes] if max_bytes else blobs[key]

    import virelo.services.storage as storage

    monkeypatch.setattr(storage, "get_bytes", get_bytes)
    return blobs


def test_note_lists_files_and_marks_them_untrusted():
    parts = [
        {
            "type": "attachment",
            "id": "a1",
            "name": "report.pdf",
            "mime": "application/pdf",
            "size_bytes": 2048,
        },
        {"type": "tool_call", "id": "x", "name": "y"},  # ignored
        {
            "type": "attachment",
            "id": "a2",
            "name": "evil\nname.txt",
            "mime": "text/plain",
            "size_bytes": 3 * 1024**2,
        },
    ]
    note = at.attachment_note(parts)
    assert note.startswith(at.ATTACHMENT_MARKER)
    assert "read_attachment" in note and "untrusted" in note
    assert "report.pdf (id: a1, application/pdf, 2 KB)" in note
    assert "evil name.txt" in note and "3.0 MB" in note  # a newline in a name cannot forge a new line
    assert at.attachment_note([]) == "" and at.attachment_note(None) == ""


def test_title_is_cut_before_the_note():
    prompt = "Summarise this" + at.attachment_note(
        [{"type": "attachment", "id": "a", "name": "f.txt", "size_bytes": 1}]
    )
    assert prompt.split(at.ATTACHMENT_MARKER, 1)[0] == "Summarise this"


def test_extract_text_markdown_csv_and_plain_fallback():
    md = at.extract_text(b"# Title\n\nHello world\n\n## Part two\n\nMore text", "text/markdown", "a.md")
    assert "Hello world" in md and "More text" in md
    csv = at.extract_text(b"a,b\n1,2\n", "text/csv", "t.csv")
    assert "a | b" in csv and "1 | 2" in csv
    # a generic upload of a .txt file is read as text
    assert at.extract_text(b"plain words", "application/octet-stream", "x.txt") == "plain words"


def test_paginate():
    text = "x" * 25
    assert at.paginate(text, 1, size=10) == ("x" * 10, 3)
    assert at.paginate(text, 3, size=10) == ("x" * 5, 3)
    assert at.paginate(text, 99, size=10) == ("x" * 5, 3)  # clamps to the last part
    assert at.paginate("", 1) == ("", 1)


async def test_read_attachment_reads_as_the_user(monkeypatch, store):
    a = asset()
    store[a.storage_key] = b"# Notes\n\nThe launch is on Friday."
    seen: dict = {}
    monkeypatch.setattr(at, "db_session", fake_db({a.id: a}, seen))
    out = await at.read_attachment(ctx(), str(a.id))
    assert seen == {"user": U, "admin": False}  # row-level security of the run's user, never admin
    assert "The launch is on Friday." in out and "untrusted" in out and "part 1 of 1" in out


async def test_read_attachment_refuses_other_workspaces_and_bad_ids(monkeypatch, store):
    a = asset(workspace_id=OTHER_WS)
    store[a.storage_key] = b"secret"
    monkeypatch.setattr(at, "db_session", fake_db({a.id: a}, {}))
    out = await at.read_attachment(ctx(), str(a.id))
    assert "No attached file" in out and "secret" not in out
    assert "not a valid attachment id" in await at.read_attachment(ctx(), "../../etc/passwd")
    assert "No attached file" in await at.read_attachment(ctx(), str(uuid.uuid4()))


async def test_read_attachment_media_large_and_unsupported(monkeypatch, store):
    img = asset(name="p.png", mime="image/png", kind="image")
    big = asset(name="big.pdf", mime="application/pdf", size_bytes=at.MAX_BYTES + 1)
    bin_ = asset(name="x.bin", mime="application/x-msdownload", kind="file", storage_key="k/x.bin")
    store[bin_.storage_key] = b"MZ\x00\x01"
    monkeypatch.setattr(at, "db_session", fake_db({img.id: img, big.id: big, bin_.id: bin_}, {}))
    assert "no text" in await at.read_attachment(ctx(), str(img.id))
    assert "knowledge base" in await at.read_attachment(ctx(), str(big.id))
    assert "not a format" in await at.read_attachment(ctx(), str(bin_.id))


async def test_read_attachment_pages_long_files(monkeypatch, store):
    a = asset(name="long.txt", mime="text/plain")
    store[a.storage_key] = ("word " * 8000).encode()  # 40,000 characters: 3 parts
    monkeypatch.setattr(at, "db_session", fake_db({a.id: a}, {}))
    first = await at.read_attachment(ctx(), str(a.id))
    assert "part 1 of 3" in first and "part=2" in first
    last = await at.read_attachment(ctx(), str(a.id), part=3)
    assert "part 3 of 3" in last and "part=4" not in last


async def test_attachment_parts_validates_workspace_and_limit():
    a, b = asset(), asset(name="b.txt")

    class S:
        def __init__(self, rows):
            self.rows = rows

        async def scalars(self, stmt):
            return SimpleNamespace(all=lambda: self.rows)

    parts = await at.attachment_parts(S([b, a]), W, [a.id, b.id, a.id])
    assert [p["id"] for p in parts] == [str(a.id), str(b.id)]  # order kept, duplicates dropped
    assert parts[0] == {
        "type": "attachment",
        "id": str(a.id),
        "name": "notes.md",
        "mime": "text/markdown",
        "kind": "document",
        "size_bytes": 40,
    }
    with pytest.raises(at.AttachmentError, match="not found"):
        await at.attachment_parts(S([a]), W, [a.id, uuid.uuid4()])
    with pytest.raises(at.AttachmentError, match="at most"):
        await at.attachment_parts(S([]), W, [uuid.uuid4() for _ in range(at.MAX_ATTACHMENTS + 1)])
    assert await at.attachment_parts(S([]), W, []) == []


async def test_agent_calls_read_attachment_as_a_tool():
    """With pydantic-ai's TestModel the agent calls the tool; a made-up id is refused before any database access."""
    agent = Agent(TestModel(call_tools=["read_attachment"]), deps_type=ChatDeps, tools=[at.read_attachment])
    res = await agent.run("read it", deps=ChatDeps(user_id=str(U), workspace_id=str(W)))
    returns = [
        p.content for m in res.all_messages() for p in m.parts if getattr(p, "part_kind", "") == "tool-return"
    ]
    assert returns and "not a valid attachment id" in returns[0]


def test_supervisor_and_registry_offer_read_attachment():
    from virelo.agents.chat import INSTRUCTIONS
    from virelo.agents.registry import BY_NAME

    assert BY_NAME["read_attachment"].risk == "low"
    assert "read_attachment" in INSTRUCTIONS
