# SPDX-License-Identifier: AGPL-3.0-or-later
"""`virelo acp` against a real Virelo server and its real model: the official ACP client asks the agent to
fix a bug in a small project and run its test. Skipped unless VIRELO_LIVE_BASE_URL and
VIRELO_LIVE_INFERENCE_KEY (a models key) are set. VIRELO_LIVE_ACP_MODEL picks the alias (virelo-coder).

The model decides how to go about it, so the test checks the outcome (the test passes afterwards, the agent
used the tools, every edit went through the editor) rather than the exact steps."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

acp = pytest.importorskip("acp")
from acp import schema  # noqa: E402

BASE = os.environ.get("VIRELO_LIVE_BASE_URL")
KEY = os.environ.get("VIRELO_LIVE_INFERENCE_KEY")
pytestmark = pytest.mark.skipif(not (BASE and KEY), reason="set VIRELO_LIVE_BASE_URL and VIRELO_LIVE_INFERENCE_KEY")

CALC = '''def average(values):
    """Arithmetic mean of a non-empty list of numbers."""
    return sum(values) / (len(values) + 1)
'''
TEST = """from calc import average


def test_average():
    assert average([2, 4, 6]) == 4
    assert average([5]) == 5
"""


class Editor:
    def __init__(self) -> None:
        self.updates: list[Any] = []
        self.permissions: list[str] = []
        self.writes: list[str] = []

    async def request_permission(self, session_id: str, tool_call: Any, options: list[Any], **kw: Any) -> Any:
        self.permissions.append(str(tool_call.title))
        allow = schema.AllowedOutcome(outcome="selected", option_id="allow_once")
        return schema.RequestPermissionResponse(outcome=allow)

    async def session_update(self, session_id: str, update: Any, **kw: Any) -> None:
        self.updates.append(update)

    async def read_text_file(self, session_id: str, path: str, line: Any = None, limit: Any = None, **kw: Any) -> Any:
        return schema.ReadTextFileResponse(content=Path(path).read_text())

    async def write_text_file(self, session_id: str, path: str, content: str, **kw: Any) -> Any:
        self.writes.append(path)
        Path(path).write_text(content)
        return schema.WriteTextFileResponse()


async def test_agent_fixes_a_bug_and_runs_the_test(tmp_path: Path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "calc.py").write_text(CALC)
    (project / "test_calc.py").write_text(TEST)
    editor = Editor()
    env = {**os.environ, "VIRELO_BASE_URL": BASE or "", "VIRELO_INFERENCE_KEY": KEY or "",
           "VIRELO_CONFIG": str(tmp_path / "cfg.json")}  # fmt: skip
    model = os.environ.get("VIRELO_LIVE_ACP_MODEL", "virelo-coder")
    caps = schema.ClientCapabilities(fs=schema.FileSystemCapabilities(read_text_file=True, write_text_file=True))
    async with acp.spawn_agent_process(
        lambda _a: editor, sys.executable, "-m", "virelo.cli", "acp", "--model", model, env=env
    ) as (conn, _proc):
        await conn.initialize(protocol_version=1, client_capabilities=caps)
        s = await conn.new_session(cwd=str(project), mcp_servers=[])
        prompt = (
            "test_calc.py fails. Find the bug in calc.py, fix it, then run the test with "
            f"`{sys.executable} -m pytest -q test_calc.py` and tell me the result."
        )
        r = await conn.prompt(session_id=s.session_id, prompt=[schema.TextContentBlock(type="text", text=prompt)])
    assert r.stop_reason == "end_turn"
    fixed = subprocess.run([sys.executable, "-m", "pytest", "-q", "test_calc.py"], cwd=project, capture_output=True)
    assert fixed.returncode == 0, (project / "calc.py").read_text()
    calls = [u for u in editor.updates if u.session_update == "tool_call"]
    kinds = {u.kind for u in calls}
    assert {"edit", "execute"} <= kinds, [u.title for u in calls]
    assert str((project / "calc.py").resolve()) in editor.writes  # the edit went through the editor
    text = "".join(u.content.text for u in editor.updates if u.session_update == "agent_message_chunk")
    assert text.strip()
