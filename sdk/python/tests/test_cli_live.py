# SPDX-License-Identifier: AGPL-3.0-or-later
"""`virelo login`, `connect`, `models`, `model use`, `status`, `test`, `workspace`, `sessions`, `resume`, `cancel`
and `disconnect` against a real Virelo server. Run by infrastructure/tests/sdk-live.sh as a throwaway user.

Skipped unless VIRELO_LIVE_BASE_URL, VIRELO_LIVE_API_KEY (a Full API key) and VIRELO_LIVE_MODELS_KEY (a Models
only key) are set. Tools are set up in a temporary home directory; nothing outside it is written. No key may
appear in any output.
"""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path

import pytest
from typer.testing import CliRunner

import virelo
from virelo import cli

BASE = os.environ.get("VIRELO_LIVE_BASE_URL", "").rstrip("/")
KEY = os.environ.get("VIRELO_LIVE_API_KEY", "")
MODELS_KEY = os.environ.get("VIRELO_LIVE_MODELS_KEY", "")
PROJECT = os.environ.get("VIRELO_LIVE_CODE_PROJECT")
CHAT = os.environ.get("VIRELO_LIVE_CHAT", "1") != "0"
pytestmark = pytest.mark.skipif(
    not (BASE and KEY and MODELS_KEY),
    reason="set VIRELO_LIVE_BASE_URL, VIRELO_LIVE_API_KEY and VIRELO_LIVE_MODELS_KEY",
)
runner = CliRunner()


@pytest.fixture
def home(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    monkeypatch.setenv("VIRELO_CONFIG", str(tmp_path / ".config" / "virelo" / "config.json"))
    for v in ("VIRELO_BASE_URL", "VIRELO_API_KEY", "VIRELO_INFERENCE_KEY", "VIRELO_WORKSPACE"):
        monkeypatch.delenv(v, raising=False)
    cli.STATE.client = None
    yield tmp_path
    cli.STATE.client = None


def virelo_cli(*args: str):
    cli.STATE.client = None
    r = runner.invoke(cli.app, list(args))
    for k in (KEY, MODELS_KEY):
        assert k not in r.output, f"a key was printed by: virelo {' '.join(args)}"
    return r


def test_sign_in_connect_and_check(home: Path):
    # A models-only key cannot sign in, and says why.
    r = virelo_cli("login", BASE, "--key", MODELS_KEY)
    assert r.exit_code == 1 and '"Full API" key' in r.output, r.output
    r = virelo_cli("login", BASE, "--key", KEY)
    assert r.exit_code == 0 and "Signed in as" in r.output, r.output
    r = virelo_cli("connect", BASE, "--key", MODELS_KEY)
    assert r.exit_code == 0 and "virelo-coder" in r.output, r.output

    models = json.loads(virelo_cli("models", "--json").output)
    chat = [m["id"] for m in models if (m.get("virelo") or {}).get("kind") == "chat"]
    assert "virelo-coder" in chat, models
    r = virelo_cli("model", "use", chat[-1])
    assert r.exit_code == 0, r.output
    assert virelo_cli("model").output.strip() == chat[-1]
    fim = [m["id"] for m in models if (m.get("virelo") or {}).get("kind") == "autocomplete"]
    if fim:
        r = virelo_cli("model", "use", fim[0])
        assert r.exit_code == 1 and "chat model" in r.output

    st = json.loads(virelo_cli("status", "--json").output)
    assert st["server"]["ready"] is True, st
    assert st["account"]["signed_in"] is True and st["models"]["accepted"] is True, st
    assert st["models"]["default_model"] == chat[-1]

    if CHAT:
        r = virelo_cli("test", "--model", "virelo-coder")
        assert r.exit_code == 0 and "virelo-coder answered in" in r.output, r.output
    r = virelo_cli("test", "--model", "no-such-model")
    assert r.exit_code == 1 and "no-such-model is not available" in r.output


def test_tools_set_up_and_undone(home: Path):
    assert virelo_cli("connect", BASE, "--key", MODELS_KEY).exit_code == 0
    for tool in ("claude", "codex", "vscode", "roo"):
        r = virelo_cli("connect", tool)
        assert r.exit_code == 0, (tool, r.output)
    files = [home / ".claude" / "virelo-settings.json", home / ".codex" / "virelo.config.toml"]
    for f in files:
        assert f.exists() and MODELS_KEY not in f.read_text() and BASE in f.read_text()
    st = json.loads(virelo_cli("status", "--json").output)
    assert st["tools"] == ["claude-code", "codex"], st
    assert virelo_cli("disconnect", "codex").exit_code == 0
    assert not files[1].exists() and list(files[1].parent.glob("virelo.config.toml.virelo-backup-*"))
    r = virelo_cli("disconnect")
    assert r.exit_code == 0 and "claude-code" in r.output, r.output
    assert virelo_cli("connect", "--print-key").exit_code == 1


def test_workspaces_sessions_resume_cancel(home: Path):
    assert virelo_cli("login", BASE, "--key", KEY).exit_code == 0
    name = f"cli-live-{uuid.uuid4().hex[:6]}"
    r = virelo_cli("workspace", "create", name, "--json")
    assert r.exit_code == 0, r.output
    ws = json.loads(r.output)
    try:
        assert name in virelo_cli("workspace", "list").output
        assert virelo_cli("workspace", "use", ws["id"]).exit_code == 0
        assert json.loads(virelo_cli("status", "--json").output)["workspace"] == ws["id"]
    finally:
        with virelo.Client(BASE, KEY) as c:
            c._json("DELETE", f"/api/workspaces/{ws['id']}")

    r = virelo_cli("cancel", str(uuid.uuid4()))
    assert r.exit_code == 1 and "No session, team, job or turn" in r.output
    if not PROJECT:
        return
    with virelo.Client(BASE, KEY) as c:
        session, _ = c.coding.create_session(PROJECT, "cli live")
        ws_id = c.coding.project(PROJECT).workspace_id
    try:
        rows = json.loads(virelo_cli("--workspace", ws_id, "sessions", "--json").output)
        assert session.id in [s["id"] for s in rows]
        if CHAT:
            r = virelo_cli("resume", session.id, "Count slowly from 1 to 200, one number per line.", "--no-watch")
            assert r.exit_code == 0, r.output
            r = virelo_cli("cancel", session.id)
            assert r.exit_code == 0 and "session" in r.output, r.output
    finally:
        with virelo.Client(BASE, KEY) as c:
            c.coding.archive(session.id)
