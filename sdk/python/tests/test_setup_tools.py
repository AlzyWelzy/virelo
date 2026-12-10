# SPDX-License-Identifier: AGPL-3.0-or-later
"""`virelo setup TOOL` and `virelo connect --print-key`. The configurations themselves are run against a real
server by infrastructure/tests/clients/clients.sh."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from virelo import cli
from virelo import setup_tools as S

URL = "https://virelo.example.org"
runner = CliRunner()


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    monkeypatch.setenv("VIRELO_BASE_URL", URL)
    monkeypatch.setenv("VIRELO_INFERENCE_KEY", "vk_test")
    monkeypatch.setattr(S, "key_command", lambda: ["virelo", "connect", "--print-key"])
    monkeypatch.setattr(cli, "_context_length", lambda *a: None)  # no server here
    return tmp_path


def test_codex_profile_file_and_backup(home):
    tomllib = pytest.importorskip("tomllib")  # Python 3.11+
    base = home / ".codex" / "config.toml"
    base.parent.mkdir()
    base.write_text('model = "gpt-5"\n')
    r = runner.invoke(cli.app, ["setup", "codex"])
    assert r.exit_code == 0, r.output
    assert base.read_text() == 'model = "gpt-5"\n'  # the user's own config is not touched
    prof = home / ".codex" / "virelo.config.toml"
    data = tomllib.loads(prof.read_text())
    assert data["model"] == "virelo-coder" and data["model_provider"] == "virelo"
    catalog = json.loads(Path(data["model_catalog_json"]).read_text())["models"]
    assert [(m["slug"], m["apply_patch_tool_type"]) for m in catalog] == [("virelo-coder", "freeform")]
    assert catalog[0]["context_window"] == 65536 and "apply_patch" in catalog[0]["base_instructions"]
    assert data["model_providers"]["virelo"] == {
        "name": "Virelo",
        "base_url": f"{URL}/v1",
        "wire_api": "responses",
        "auth": {"command": "virelo", "args": ["connect", "--print-key"]},
    }
    assert "codex --profile virelo" in r.output and "vk_test" not in prof.read_text()
    r = runner.invoke(cli.app, ["setup", "codex"])  # a second run changes nothing
    assert "already up to date" in r.output and not list(prof.parent.glob("*.virelo-backup-*"))
    r = runner.invoke(cli.app, ["setup", "codex", "--model", "virelo-reasoner"])
    assert len(list(prof.parent.glob("virelo.config.toml.virelo-backup-*"))) == 1
    base.write_text('[profiles.virelo]\nmodel = "x"\n')
    r = runner.invoke(cli.app, ["setup", "codex"])
    assert "old-style" in r.output


def test_claude_code_writes_its_own_settings_file(home):
    r = runner.invoke(cli.app, ["setup", "claude-code", "--model", "virelo-reasoner"])
    assert r.exit_code == 0, r.output
    data = json.loads((home / ".claude" / "virelo-settings.json").read_text())
    assert data["apiKeyHelper"] == "virelo connect --print-key"
    assert data["env"]["ANTHROPIC_BASE_URL"] == f"{URL}/anthropic"
    assert data["env"]["ANTHROPIC_MODEL"] == "virelo-reasoner"
    assert not (home / ".claude" / "settings.json").exists()
    assert "claude --settings" in r.output


def test_opencode_merges_json_and_refuses_jsonc(home):
    path = home / ".config" / "opencode" / "opencode.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"theme": "dark", "provider": {"other": {"npm": "x"}}}))
    r = runner.invoke(cli.app, ["setup", "opencode"])
    assert r.exit_code == 0, r.output
    data = json.loads(path.read_text())
    assert data["theme"] == "dark" and set(data["provider"]) == {"other", "virelo"}
    assert data["provider"]["virelo"]["options"] == {"baseURL": f"{URL}/v1", "apiKey": "{env:VIRELO_API_KEY}"}
    assert 'export VIRELO_API_KEY="$(virelo connect --print-key)"' in r.output
    path.write_text('{\n  // a comment\n  "theme": "dark"\n}\n')
    r = runner.invoke(cli.app, ["setup", "opencode"])
    assert r.exit_code == 1 and "left alone" in r.output
    assert "a comment" in path.read_text()


def test_continue_creates_but_never_edits_yaml(home):
    r = runner.invoke(cli.app, ["setup", "continue"])
    assert r.exit_code == 0, r.output
    path = home / ".continue" / "config.yaml"
    text = path.read_text()
    assert "apiBase: https://virelo.example.org/v1" in text and "vk_" not in text
    assert "${{ secrets.VIRELO_API_KEY }}" in text  # Continue fills secrets from the environment
    r = runner.invoke(cli.app, ["setup", "continue", "--env"])  # works with the file in place
    assert r.output == 'export VIRELO_API_KEY="$(virelo connect --print-key)"\n'
    path.write_text("name: mine\nmodels: []\n")
    r = runner.invoke(cli.app, ["setup", "continue"])
    assert r.exit_code == 0 and "Add this to its `models:` list" in r.output
    assert path.read_text() == "name: mine\nmodels: []\n"


def test_env_only_and_print_change_nothing(home):
    r = runner.invoke(cli.app, ["setup", "aider", "--env"])
    assert r.output == (
        f"export OPENAI_API_BASE={URL}/v1\nexport OPENAI_API_KEY=\"$(virelo connect --print-key)\"\n"
    )  # fmt: skip
    r = runner.invoke(cli.app, ["setup", "qwen-code", "--print"])
    assert r.exit_code == 0 and '"selectedType": "openai"' in r.output
    assert not (home / ".qwen").exists()


def test_unknown_tool_and_not_connected(home, monkeypatch):
    r = runner.invoke(cli.app, ["setup", "cursor"])
    assert r.exit_code == 1 and "Unknown tool" in r.output
    monkeypatch.delenv("VIRELO_INFERENCE_KEY")
    monkeypatch.delenv("VIRELO_BASE_URL")
    r = runner.invoke(cli.app, ["setup", "codex"])
    assert r.exit_code == 1 and "virelo connect" in r.output


def test_print_key(home):
    r = runner.invoke(cli.app, ["connect", "--print-key"])
    assert r.exit_code == 0 and r.output == "vk_test\n"


def test_tools_never_get_the_account_key(home, monkeypatch):
    # VIRELO_API_KEY is the account key: tools are not handed it.
    monkeypatch.delenv("VIRELO_INFERENCE_KEY")
    monkeypatch.setenv("VIRELO_API_KEY", "vk_account")
    r = runner.invoke(cli.app, ["connect", "--print-key"])
    assert r.exit_code == 1 and "vk_account" not in r.output and '"Models only"' in r.output
    r = runner.invoke(cli.app, ["setup", "codex"])
    assert r.exit_code == 1 and "Settings → API keys" in r.output
