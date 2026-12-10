# SPDX-License-Identifier: AGPL-3.0-or-later
"""`virelo acp --remote` against a real Virelo server, driven by the official Agent Client Protocol client library.
Run by infrastructure/tests/sdk-live.sh as a throwaway user.

Skipped unless VIRELO_LIVE_BASE_URL, VIRELO_LIVE_API_KEY and VIRELO_LIVE_CODE_PROJECT are set; the turn also needs
VIRELO_LIVE_CHAT (default on). The session it makes is deleted afterwards. No key may appear in the agent's output.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pytest

acp = pytest.importorskip("acp")
from acp import schema  # noqa: E402

import virelo  # noqa: E402

BASE = os.environ.get("VIRELO_LIVE_BASE_URL", "").rstrip("/")
KEY = os.environ.get("VIRELO_LIVE_API_KEY", "")
PROJECT = os.environ.get("VIRELO_LIVE_CODE_PROJECT", "")
CHAT = os.environ.get("VIRELO_LIVE_CHAT", "1") != "0"
pytestmark = pytest.mark.skipif(
    not (BASE and KEY and PROJECT), reason="set VIRELO_LIVE_BASE_URL, VIRELO_LIVE_API_KEY and VIRELO_LIVE_CODE_PROJECT"
)
CAPS = schema.ClientCapabilities()


class Editor:
    def __init__(self) -> None:
        self.updates: list[Any] = []

    async def request_permission(self, *a: Any, **kw: Any) -> Any:
        raise AssertionError("the remote agent never asks the editor for permission")

    async def session_update(self, session_id: str, update: Any, **kw: Any) -> None:
        self.updates.append(update)

    def of(self, kind: str) -> list[Any]:
        return [u for u in self.updates if u.session_update == kind]

    def text(self) -> str:
        return "".join(u.content.text for u in self.of("agent_message_chunk"))


def start(tmp_path: Path, editor: Editor):
    env = {"VIRELO_BASE_URL": BASE, "VIRELO_API_KEY": KEY, "VIRELO_CONFIG": str(tmp_path / "cfg.json"),
           "HOME": str(tmp_path), "PATH": "/usr/bin:/bin", "PYTHONUNBUFFERED": "1"}  # fmt: skip
    argv = ["-m", "virelo.cli", "acp", "--remote", "--project", PROJECT]
    return acp.spawn_agent_process(lambda _a: editor, sys.executable, *argv, env=env)


def text(t: str) -> schema.TextContentBlock:
    return schema.TextContentBlock(type="text", text=t)


async def test_remote_session_on_the_server(tmp_path: Path):
    folder = tmp_path / "checkout"
    folder.mkdir()
    editor = Editor()
    sid = None
    try:
        async with start(tmp_path, editor) as (conn, _proc):
            init = await conn.initialize(protocol_version=1, client_capabilities=CAPS)
            assert init.agent_capabilities.load_session is True
            s = await conn.new_session(cwd=str(folder), mcp_servers=[])
            sid = s.session_id
            with virelo.Client(BASE, api_key=KEY) as v:
                assert v.coding.session(sid).project_id == PROJECT  # the editor session is a server session
            listed = await conn.list_sessions(cwd=str(folder))
            assert sid in {x.session_id for x in listed.sessions}
            if CHAT:
                ask = "Create a file NOTES.md containing exactly the line: remote ok. Then reply with one word: done."
                r = await conn.prompt(session_id=sid, prompt=[text(ask)])
                assert r.stop_reason == "end_turn", editor.updates
                assert editor.text().strip(), editor.updates
                edits = [u for u in editor.of("tool_call") if u.kind == "edit" and u.tool_call_id.startswith("changes")]
                assert edits and any(x.path.endswith("NOTES.md") for x in edits[-1].locations), editor.updates
                assert "remote ok" in edits[-1].content[0].content.text
                assert not (folder / "NOTES.md").exists()  # the change is on the server's branch, not here
            await conn.close_session(session_id=sid)
        if CHAT:  # a second editor process loads the conversation back
            editor2 = Editor()
            async with start(tmp_path, editor2) as (conn, _proc):
                await conn.initialize(protocol_version=1, client_capabilities=CAPS)
                await conn.load_session(session_id=sid, cwd=str(folder), mcp_servers=[])
                assert "NOTES.md" in editor2.of("user_message_chunk")[0].content.text
                assert editor2.text().strip()
        for u in editor.updates:
            assert KEY not in repr(u)
    finally:
        if sid:
            with virelo.Client(BASE, api_key=KEY) as v:
                v.coding.delete_session(sid)
