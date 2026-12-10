# SPDX-License-Identifier: AGPL-3.0-or-later
"""Signing in and connecting from the command line: `virelo login`, `connect TOOL`, `disconnect`, `models`,
`model use`, `status`, `test`, `workspace`, `sessions`, `resume` and `cancel`, against the fake API and a fake
keychain. No key may ever appear in what these commands print."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx
import pytest
from conftest import BASE, KEY, RUN, WS
from test_cli import invoke, runner, wired  # noqa: F401  (fixture)
from test_coding import PID, SESSION, SID
from test_teams import TEAM, TID

from virelo import cli, credentials
from virelo import setup_tools as S
from virelo._core import config_path, load_config, resolve_settings

ACCOUNT_KEY = "vk_account_0123456789"
MODELS_KEY = "vk_models_0123456789"
ME = {
    "user": {"id": "u", "email": "a@example.com", "name": "Ada"},
    "workspaces": [{"id": WS, "name": "Main", "role": "owner"}],
}
MODELS = {
    "object": "list",
    "data": [
        {"id": "virelo-coder", "virelo": {"kind": "chat", "context_length": 65536, "available": True,
                                          "description": "Coding model"}},
        {"id": "virelo-chat", "virelo": {"kind": "chat", "context_length": 32768, "available": True}},
        {"id": "virelo-autocomplete", "virelo": {"kind": "autocomplete", "context_length": 8192, "available": True}},
    ],
}  # fmt: skip


class FakeKeyring:
    def __init__(self) -> None:
        self.items: dict[tuple[str, str], str] = {}

    def set_password(self, service, user, value):
        self.items[(service, user)] = value

    def get_password(self, service, user):
        return self.items.get((service, user))

    def delete_password(self, service, user):
        self.items.pop((service, user), None)


@pytest.fixture
def keychain(monkeypatch) -> FakeKeyring:
    kr = FakeKeyring()
    monkeypatch.setattr(credentials, "_keyring", lambda: kr)
    return kr


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    monkeypatch.setenv("VIRELO_CONFIG", str(tmp_path / "virelo.json"))
    monkeypatch.setattr(S, "key_command", lambda: ["virelo", "connect", "--print-key"])
    monkeypatch.setattr(cli, "_context_length", lambda *a: None)
    return tmp_path


@pytest.fixture
def gateway(wired, monkeypatch):  # noqa: F811
    """The fake API also answers the module-level httpx.get/post the CLI uses for /v1 and health."""
    keys = {ACCOUNT_KEY, MODELS_KEY, KEY}

    def models(req, m):
        if req.headers.get("authorization", "").removeprefix("Bearer ") not in keys:
            return httpx.Response(401, json={"error": {"message": "invalid key"}})
        return httpx.Response(200, json=MODELS)

    def completion(req, m):
        body = json.loads(req.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": f"ready ({body['model']})"}}]})

    wired.on("GET", "/v1/models", models)
    wired.on("POST", "/v1/chat/completions", completion)
    wired.on("GET", "/api/health/ready", {"status": "ok"})
    wired.on("GET", "/api/auth/me", ME)

    def send(method):
        def call(url, headers=None, json=None, timeout=None):
            content = None if json is None else __import__("json").dumps(json).encode()
            return wired(httpx.Request(method, url, headers=headers, content=content))

        return call

    monkeypatch.setattr(httpx, "get", send("GET"))
    monkeypatch.setattr(httpx, "post", send("POST"))
    return wired


def cli_run(*args, input=None):
    return runner.invoke(cli.app, list(args), input=input)


def no_secrets(output: str) -> None:
    for k in (ACCOUNT_KEY, MODELS_KEY):
        assert k not in output


# ---------------------------------------------------------------------------- login


def test_login_keeps_the_key_in_the_keychain(gateway, keychain, home):
    r = cli_run("login", "https://virelo.test/api/", "--key", ACCOUNT_KEY)
    assert r.exit_code == 0, r.output
    assert "Signed in as Ada at https://virelo.test" in r.output and "system keychain" in r.output
    no_secrets(r.output)
    assert keychain.items == {("virelo", "https://virelo.test account"): ACCOUNT_KEY}
    cfg = load_config()
    assert cfg == {"base_url": BASE, "api_key_store": "keychain"}  # no key in the file
    assert gateway.last("GET", "/api/auth/me").headers["authorization"] == f"Bearer {ACCOUNT_KEY}"
    # Later commands, and the library itself, find it there.
    assert resolve_settings(None, None).api_key == ACCOUNT_KEY
    r = cli_run("whoami")
    assert r.exit_code == 0 and "Ada" in r.output, r.output


def test_login_without_a_keychain_uses_the_private_config_file(gateway, home):
    r = cli_run("login", BASE, "--key", ACCOUNT_KEY, "-w", WS)
    assert r.exit_code == 0, r.output
    assert "no keychain" in r.output
    no_secrets(r.output)
    assert load_config() == {"base_url": BASE, "api_key": ACCOUNT_KEY, "api_key_store": "file", "workspace_id": WS}
    assert config_path().stat().st_mode & 0o777 == 0o600


def test_login_prompts_and_explains_a_models_only_key(gateway, keychain, home):
    gateway.on("GET", "/api/auth/me", lambda req, m: httpx.Response(401, json={"detail": "Not authenticated"}))
    r = cli_run("login", input=f"{BASE}\n{MODELS_KEY}\n")
    assert r.exit_code == 1
    assert '"Full API" key' in r.output and "virelo connect" in r.output
    assert f"{BASE}/settings#api-keys" in r.output
    no_secrets(r.output)
    assert keychain.items == {}
    r = cli_run("login", BASE, "--key", "sk-nope")
    assert r.exit_code == 1 and "start with vk_" in r.output


# ---------------------------------------------------------------------------- connect and disconnect


def test_connect_url_then_tools(gateway, keychain, home):
    r = cli_run("connect", BASE, "--key", MODELS_KEY)
    assert r.exit_code == 0, r.output
    assert "3 model(s) available" in r.output and "virelo connect TOOL" in r.output
    no_secrets(r.output)
    assert keychain.items[("virelo", BASE)] == MODELS_KEY

    # `claude` is Claude Code; its own settings are not touched.
    own = home / ".claude" / "settings.json"
    own.parent.mkdir()
    own.write_text('{"theme": "dark"}\n')
    r = cli_run("connect", "claude")
    assert r.exit_code == 0, r.output
    data = json.loads((home / ".claude" / "virelo-settings.json").read_text())
    assert data["apiKeyHelper"] == "virelo connect --print-key" and data["env"]["ANTHROPIC_MODEL"] == "virelo-coder"
    assert own.read_text() == '{"theme": "dark"}\n'
    no_secrets(r.output + (home / ".claude" / "virelo-settings.json").read_text())

    # opencode's file is the user's: Virelo's provider is added next to theirs, after a backup.
    oc = home / ".config" / "opencode" / "opencode.json"
    oc.parent.mkdir(parents=True)
    oc.write_text(json.dumps({"provider": {"mine": {"name": "Mine"}}}))
    r = cli_run("connect", "opencode", "-m", "virelo-chat")
    assert r.exit_code == 0, r.output
    assert set(json.loads(oc.read_text())["provider"]) == {"mine", "virelo"}
    assert len(list(oc.parent.glob("opencode.json.virelo-backup-*"))) == 1
    assert "virelo/virelo-chat" in r.output

    # The status lists them, without keys.
    r = cli_run("status")
    assert r.exit_code == 0, r.output
    assert "Tools      claude-code, opencode" in r.output and "3 alias(es); key in the system keychain" in r.output
    no_secrets(r.output)

    # Undo one tool: Virelo's parts go (backed up), the user's stay.
    r = cli_run("disconnect", "opencode")
    assert r.exit_code == 0, r.output
    assert json.loads(oc.read_text())["provider"] == {"mine": {"name": "Mine"}}
    r = cli_run("disconnect", "claude")
    assert r.exit_code == 0 and "removed (saved as virelo-settings.json.virelo-backup-" in r.output, r.output
    assert not (home / ".claude" / "virelo-settings.json").exists() and own.exists()
    assert cli_run("disconnect", "claude").output.strip() == "Nothing to remove."


def test_connect_editors(gateway, keychain, home):
    cli_run("connect", BASE, "--key", MODELS_KEY)
    r = cli_run("connect", "vscode")
    assert r.exit_code == 0, r.output
    assert f"export VIRELO_BASE_URL={BASE}\n" in r.output
    assert 'export VIRELO_INFERENCE_KEY="$(virelo connect --print-key)"' in r.output
    assert "code --install-extension" in r.output
    assert not (home / ".config" / "Code").exists() and not (home / "Library").exists()  # VS Code's files untouched
    r = cli_run("connect", "roo")
    assert r.exit_code == 0, r.output
    assert "OpenAI Compatible" in r.output and f"{BASE}/v1" in r.output and "archived" in r.output
    no_secrets(r.output)
    r = cli_run("connect", "cursor")
    assert r.exit_code == 1 and "Unknown tool 'cursor'" in r.output


def test_connect_tool_asks_to_connect_first(gateway, home):
    r = cli_run("connect", "codex")  # not a terminal, no key: nothing to ask
    assert r.exit_code == 1 and "virelo connect https://" in r.output
    r = cli_run("--base-url", BASE, "connect", "codex", "--key", MODELS_KEY)
    assert r.exit_code == 0, r.output
    assert (home / ".codex" / "virelo.config.toml").exists()


def test_disconnect_removes_both_keys(gateway, keychain, home):
    cli_run("login", BASE, "--key", ACCOUNT_KEY)
    cli_run("connect", BASE, "--key", MODELS_KEY)
    cli_run("connect", "codex")
    assert len(keychain.items) == 2
    r = cli_run("disconnect")
    assert r.exit_code == 0, r.output
    assert keychain.items == {}
    assert "Tools still set up for Virelo: codex" in r.output and "virelo disconnect TOOL" in r.output
    cfg = load_config()
    assert not {"api_key", "api_key_store", "inference_key", "inference_key_store"} & set(cfg)
    r = cli_run("connect", "--print-key")
    assert r.exit_code == 1 and "No models key saved" in r.output


# ---------------------------------------------------------------------------- models


def test_models_and_default_model(gateway, keychain, home):
    cli_run("connect", BASE, "--key", MODELS_KEY)
    r = cli_run("models")
    assert r.exit_code == 0, r.output
    assert "virelo-coder *" in r.output and "autocomplete" in r.output and "65536" in r.output
    assert cli_run("model").output.strip() == "virelo-coder (built-in default)"
    r = cli_run("model", "use", "virelo-autocomplete")
    assert r.exit_code == 1 and "coding tools need a chat model" in r.output
    r = cli_run("model", "use", "nope")
    assert r.exit_code == 1 and "virelo models" in r.output
    r = cli_run("model", "use", "virelo-chat")
    assert r.exit_code == 0 and load_config()["default_model"] == "virelo-chat"
    assert cli_run("model").output.strip() == "virelo-chat"
    assert "virelo-chat *" in cli_run("models").output
    # Tools set up from now on use it.
    cli_run("connect", "claude")
    data = json.loads((home / ".claude" / "virelo-settings.json").read_text())
    assert data["env"]["ANTHROPIC_MODEL"] == "virelo-chat"
    rows = json.loads(cli_run("models", "--json").output)
    assert [m["id"] for m in rows] == ["virelo-coder", "virelo-chat", "virelo-autocomplete"]


# ---------------------------------------------------------------------------- status and test


def test_status_and_test(gateway, keychain, home):
    r = cli_run("status")
    assert r.exit_code == 1 and "virelo login" in r.output
    cli_run("login", BASE, "--key", ACCOUNT_KEY)
    r = cli_run("status")
    assert r.exit_code == 0, r.output
    assert "Server     https://virelo.test: ready" in r.output
    assert "Account    Ada, 1 workspace(s); key in the system keychain" in r.output
    # The account key works on the gateway too, until a models key is connected.
    assert "key in the account key (virelo login)" in r.output
    r = cli_run("test")
    assert r.exit_code == 0, r.output
    assert "ok    account key accepted (Ada)" in r.output and "virelo-coder answered in" in r.output
    no_secrets(r.output)
    asked = gateway.last("POST", "/v1/chat/completions")
    assert json.loads(asked.content)["model"] == "virelo-coder" and "virelo test" in asked.headers["user-agent"]

    # Failures are reported and exit 1.
    gateway.on("GET", "/api/health/ready", lambda req, m: httpx.Response(503, json={"checks": {"db": "down"}}))
    gateway.on("POST", "/v1/chat/completions", lambda req, m: httpx.Response(503, text="no capacity"))
    r = cli_run("test", "-m", "virelo-chat")
    assert r.exit_code == 1
    assert "FAIL  server https://virelo.test: not ready (HTTP 503: db)" in r.output
    assert "FAIL  virelo-chat: HTTP 503" in r.output
    r = cli_run("test", "-m", "virelo-missing")
    assert r.exit_code == 1 and "virelo-missing is not available for this key" in r.output
    data = json.loads(cli_run("status", "--json").output)
    assert data["server"]["ready"] is False and data["account"]["signed_in"] is True
    no_secrets(json.dumps(data))


# ---------------------------------------------------------------------------- workspaces, sessions, cancel


def test_workspace_create_list_use(gateway, home):
    W2 = "99999999-9999-9999-9999-999999999999"
    gateway.on("POST", "/api/workspaces", lambda req, m: httpx.Response(201, json={
        "id": W2, "name": json.loads(req.content)["name"], "role": "owner"}))  # fmt: skip
    gateway.on("GET", f"/api/workspaces/{W2}", {"id": W2, "name": "Side", "role": "owner"})
    r = invoke("workspace", "create", "Side", "--use")
    assert r.exit_code == 0 and f"Created workspace Side ({W2}), now the default." in r.output, r.output
    assert load_config()["workspace_id"] == W2
    r = invoke("workspace", "list")
    assert r.exit_code == 0 and "Main" in r.output
    r = invoke("workspace", "use", W2)
    assert r.exit_code == 0 and "Default workspace: Side" in r.output


def test_sessions_resume_cancel(gateway):
    P2 = "55555555-5555-5555-5555-555555555555"
    gateway.on("GET", f"/api/workspaces/{WS}/code/projects", [
        {"id": PID, "name": "app", "status": "ready"}, {"id": P2, "name": "site", "status": "ready"}])  # fmt: skip
    gateway.on("GET", f"/api/code/projects/{PID}/sessions", [SESSION])
    newer = {**SESSION, "id": "s-new", "project_id": P2, "title": "Docs", "updated_at": "2026-12-02T00:00:00+00:00"}
    gateway.on("GET", f"/api/code/projects/{P2}/sessions", [newer])
    r = invoke("sessions")
    assert r.exit_code == 0, r.output
    lines = r.output.splitlines()
    assert "PROJECT" in lines[0] and lines[1].startswith("s-new") and "site" in lines[1] and "app" in lines[2]
    r = invoke("sessions", "--project", "app", "--json")
    assert [s["id"] for s in json.loads(r.output)] == [SID]

    gateway.on("POST", f"/api/code/sessions/{SID}/resume", lambda req, m: httpx.Response(
        201, json={"message": {"id": "m", "role": "user", "content": "go"}, "run": RUN}))  # fmt: skip
    r = invoke("resume", SID, "--no-watch")
    assert r.exit_code == 0 and "turn run-1" in r.output, r.output

    # cancel finds what the id is.
    gateway.on("GET", f"/api/code/sessions/{SID}", SESSION)
    gateway.on("POST", f"/api/code/sessions/{SID}/cancel", {"stopped": True})
    assert "Stopped the session's turn." in invoke("cancel", SID).output
    gateway.on("POST", f"/api/code/teams/{TID}/cancel", {**TEAM, "status": "cancelled"})
    assert "Team Items: cancelled." in invoke("cancel", TID).output
    JID = "66666666-6666-6666-6666-666666666666"
    gateway.on("GET", f"/api/jobs/{JID}", {"id": JID, "kind": "x", "status": "running"})
    gateway.on("POST", f"/api/jobs/{JID}/cancel", {"id": JID, "status": "cancelled"})
    assert "Cancelled the job." in invoke("cancel", JID).output
    assert gateway.last("POST", "/cancel$").url.path == f"/api/jobs/{JID}/cancel"
    r = invoke("cancel", "77777777-7777-7777-7777-777777777777")
    assert r.exit_code == 1 and "No session, team, job or turn" in r.output
    r = invoke("cancel", JID, "--kind", "planet")
    assert r.exit_code == 1 and "--kind is one of" in r.output


def test_tools_need_a_models_key_not_the_account_key(gateway, keychain, home, monkeypatch):
    cli_run("login", BASE, "--key", ACCOUNT_KEY)
    r = cli_run("connect", "--print-key")
    assert r.exit_code == 1 and '"Models only"' in r.output
    no_secrets(r.output)
    r = cli_run("connect", "codex")  # not interactive: no prompt, a clear message
    assert r.exit_code == 1 and "Settings → API keys" in r.output
    assert not (home / ".codex" / "virelo.config.toml").exists()

    # Interactive: asks for a models key and uses that.
    class Tty:
        def __getattr__(self, name):
            return getattr(sys, name)

        stdin = type("In", (), {"isatty": staticmethod(lambda: True)})()

    monkeypatch.setattr(cli, "sys", Tty())
    r = cli_run("connect", "codex", input=MODELS_KEY + "\n")
    assert r.exit_code == 0, r.output
    assert cli_run("connect", "--print-key").output.strip() == MODELS_KEY
