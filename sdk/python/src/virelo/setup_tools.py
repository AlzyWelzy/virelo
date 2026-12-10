# SPDX-License-Identifier: AGPL-3.0-or-later
"""`virelo setup TOOL`: configure a third-party coding tool to use this server's models.

Each configuration is the one `infrastructure/tests/clients/clients.sh` runs against a real server
(docs/CODING_TOOLS.md). Where a tool can ask a command for its key (Claude Code's apiKeyHelper, Codex's
provider `auth.command`), it asks `virelo connect --print-key`, so the key stays in the system keychain. Where a
tool reads its key from an environment variable, the generated shell lines fill that variable from the same
command. No key is written into another tool's files.

A file that exists is backed up next to itself (`<name>.virelo-backup-<time>`) before it is changed, and only
the parts that belong to Virelo are added or replaced.
"""

from __future__ import annotations

import json
import re
import shlex
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

TOOLS = ("claude-code", "codex", "opencode", "kilo", "continue", "cline", "qwen-code", "aider", "openhands")
# `virelo connect TOOL` also knows the editors: Virelo's VS Code extension, and Roo Code (settings by hand).
CONNECT_TOOLS = (*TOOLS, "vscode", "roo")
ALIASES = {"claude": "claude-code", "qwen": "qwen-code", "code": "vscode", "roo-code": "roo"}
KEY_COMMAND = ["virelo", "connect", "--print-key"]
DEFAULT_CONTEXT_WINDOW = 65536  # used when the server does not say


# Codex knows the models in its own catalog; for any other model it falls back to defaults that leave out its
# file-editing tool (apply_patch) while its instructions still mention it, and that assume a much larger context
# window. `virelo setup codex` therefore gives the profile a one-model catalog. The instructions below are
# Virelo's own; Codex requires an entry to have some.
CODEX_INSTRUCTIONS = """You are a coding agent working in the user's workspace through the Codex CLI. Do the task
the user gives you completely: look at the relevant files, make the change, check it, and then report briefly.

- Run commands with exec_command (in the workspace directory). Prefer fast tools such as rg and fd for searching.
- Change files with apply_patch. Its input is plain text, not JSON:
  *** Begin Patch
  *** Update File: path/to/file.py
  @@ def function_name
   unchanged line
  -old line
  +new line
  *** End Patch
  Use "*** Add File: path" with every line starting with "+" for a new file and "*** Delete File: path" to
  remove one. Give a few unchanged lines around each change so the place is unambiguous.
- Keep changes focused on the task, follow the code's existing style, and do not change unrelated code or tests
  you were told to keep.
- After a change, run the project's tests or the command the user named, and fix what fails.
- Do not commit or push unless the user asks.
- Finish with a short summary of what you changed and how you checked it.
"""


def codex_catalog(model: str, context_window: int) -> dict:
    """A Codex model catalog (model_catalog_json) with one entry for `model`."""
    return {
        "models": [
            {
                "slug": model,
                "display_name": model,
                "description": "Virelo model gateway",
                "base_instructions": CODEX_INSTRUCTIONS,
                "apply_patch_tool_type": "freeform",
                "shell_type": "shell_command",
                "context_window": context_window,
                "input_modalities": ["text"],
                "supports_parallel_tool_calls": True,
                "support_verbosity": False,
                "experimental_supported_tools": [],
                "visibility": "list",
                "supported_in_api": True,
                "priority": 1,
                "default_reasoning_level": "medium",
                "supported_reasoning_levels": [
                    {"effort": e, "description": d}
                    for e, d in (("low", "Faster"), ("medium", "Balanced"), ("high", "More reasoning"))
                ],
                "truncation_policy": {"mode": "tokens", "limit": 10000},
                "supports_reasoning_summaries": False,
                "supports_reasoning_summary_parameter": False,
                "default_reasoning_summary": "none",
            }
        ]
    }


class SetupError(Exception):
    pass


@dataclass
class FileChange:
    path: Path
    content: str | None  # None: remove the file (it is backed up first)
    mode: int = 0o644


@dataclass
class Plan:
    tool: str
    files: list[FileChange] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)  # name -> shell expression (already quoted)
    run: str = ""  # how to start the tool afterwards
    notes: list[str] = field(default_factory=list)


def key_command() -> list[str]:
    """`virelo connect --print-key`, with the full path to this `virelo` when it is not on PATH."""
    exe = shutil.which("virelo")
    return [exe or "virelo", *KEY_COMMAND[1:]]


def _key_expr() -> str:
    return '"$(' + shlex.join(key_command()) + ')"'


def _read_json(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text() or "{}")
    except ValueError:
        raise SetupError(
            f"{path} is not plain JSON (comments?), so it is left alone. Add the settings shown by --print by hand."
        ) from None
    if not isinstance(data, dict):
        raise SetupError(f"{path} does not hold a JSON object; it is left alone.")
    return data


def _json(data: dict) -> str:
    return json.dumps(data, indent=2) + "\n"


def _toml_str(s: str) -> str:
    return json.dumps(s)  # a JSON string is a valid TOML basic string


def canonical(tool: str) -> str:
    """The tool's name as `virelo setup` knows it ('claude' -> 'claude-code'); SetupError if unknown."""
    name = ALIASES.get(tool.strip().lower(), tool.strip().lower())
    if name not in CONNECT_TOOLS:
        raise SetupError(f"Unknown tool '{tool}'. Known: {', '.join(CONNECT_TOOLS)} (and claude for claude-code).")
    return name


def plan(tool: str, base_url: str, model: str = "virelo-coder", fast_model: str = "virelo-coder-fast",
         home: Path | None = None, context_window: int = DEFAULT_CONTEXT_WINDOW) -> Plan:  # fmt: skip
    home = home or Path.home()
    v1 = f"{base_url}/v1"
    tool = canonical(tool)
    p = Plan(tool)
    if tool == "claude-code":
        path = home / ".claude" / "virelo-settings.json"
        p.files.append(
            FileChange(
                path,
                _json(
                    {
                        "apiKeyHelper": shlex.join(key_command()),
                        "env": {
                            "ANTHROPIC_BASE_URL": f"{base_url}/anthropic",
                            "ANTHROPIC_MODEL": model,
                            "ANTHROPIC_DEFAULT_HAIKU_MODEL": fast_model,
                            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                        },
                    }
                ),
            )
        )
        p.run = f"claude --settings {shlex.quote(str(path))}"
        p.notes.append("Your own ~/.claude/settings.json is not changed; Virelo is used when you pass --settings.")
    elif tool == "codex":
        # Codex 0.174+: a profile is its own file, ~/.codex/<name>.config.toml, layered over config.toml.
        path = home / ".codex" / "virelo.config.toml"
        catalog = home / ".codex" / "virelo-models.json"
        cmd = key_command()
        p.files.append(FileChange(catalog, _json(codex_catalog(model, context_window))))
        p.files.append(
            FileChange(
                path,
                f"# Written by `virelo setup codex`; used with `codex --profile virelo`.\n"
                f"model = {_toml_str(model)}\n"
                'model_provider = "virelo"\n'
                f"model_catalog_json = {_toml_str(str(catalog))}\n\n"
                "[model_providers.virelo]\n"
                'name = "Virelo"\n'
                f"base_url = {_toml_str(v1)}\n"
                'wire_api = "responses"\n\n'
                "[model_providers.virelo.auth]\n"
                f"command = {_toml_str(cmd[0])}\n"
                f"args = [{', '.join(_toml_str(a) for a in cmd[1:])}]\n",
            )
        )
        p.run = "codex --profile virelo"
        p.notes.append("Your ~/.codex/config.toml is not changed; Virelo is the `virelo` profile.")
        base = home / ".codex" / "config.toml"
        if base.exists() and re.search(r'(?m)^\s*(\[profiles\.virelo\]|profile\s*=\s*"virelo")', base.read_text()):
            p.notes.append(
                f'{base} has an old-style `virelo` profile ([profiles.virelo] or profile = "virelo"); Codex refuses '
                "--profile virelo until you remove it."
            )
    elif tool in ("opencode", "kilo"):
        path = home / ".config" / tool / ("opencode.json" if tool == "opencode" else "kilo.json")
        data = _read_json(path)
        if tool == "opencode":
            data.setdefault("$schema", "https://opencode.ai/config.json")
        data.setdefault("provider", {})["virelo"] = {
            "npm": "@ai-sdk/openai-compatible",
            "name": "Virelo",
            "options": {"baseURL": v1, "apiKey": "{env:VIRELO_API_KEY}"},
            "models": {
                model: {"name": model, "tool_call": True},
                fast_model: {"name": fast_model, "tool_call": True},
            },
        }
        p.files.append(FileChange(path, _json(data)))
        p.env["VIRELO_API_KEY"] = _key_expr()
        exe = "opencode" if tool == "opencode" else "kilo"
        p.run = f"{exe} -m virelo/{model}"
    elif tool == "continue":
        path = home / ".continue" / "config.yaml"
        if path.exists():  # YAML is not edited: show the entry to add instead
            if f"apiBase: {v1}" not in path.read_text():
                p.notes.append(
                    f"{path} exists and is not edited by this command. Add this to its `models:` list:\n"
                    + _continue_model(v1, model).rstrip("\n")
                )
        else:
            p.files.append(
                FileChange(path, "name: Virelo\nversion: 1.0.0\nschema: v1\nmodels:\n" + _continue_model(v1, model))
            )
        p.env["VIRELO_API_KEY"] = _key_expr()
        p.run = "cn"
    elif tool == "cline":
        p.run = f"cline auth -p openai -b {shlex.quote(v1)} -m {shlex.quote(model)} -k {_key_expr()} && cline"
        p.notes.append("Cline keeps the key in its own settings (~/.cline) once `cline auth` has run.")
    elif tool == "qwen-code":
        path = home / ".qwen" / "settings.json"
        data = _read_json(path)
        data.setdefault("security", {}).setdefault("auth", {})["selectedType"] = "openai"
        p.files.append(FileChange(path, _json(data)))
        p.env.update(
            {
                "OPENAI_BASE_URL": shlex.quote(v1),
                "OPENAI_MODEL": shlex.quote(model),
                "OPENAI_API_KEY": _key_expr(),
            }
        )
        p.run = "qwen"
    elif tool == "aider":
        p.env.update({"OPENAI_API_BASE": shlex.quote(v1), "OPENAI_API_KEY": _key_expr()})
        p.run = f"aider --model openai/{model} --no-show-model-warnings"
    elif tool == "openhands":
        p.env.update(
            {
                "LLM_MODEL": shlex.quote(f"openai/{model}"),
                "LLM_BASE_URL": shlex.quote(v1),
                "LLM_API_KEY": _key_expr(),
            }
        )
        p.run = "openhands --override-with-envs"
    elif tool == "vscode":
        # The extension reads these when VS Code starts from this shell; "Virelo: Connect to a Virelo server" in
        # VS Code keeps the key in VS Code's own secret storage instead. Nothing is written to VS Code's files.
        p.env.update({"VIRELO_BASE_URL": shlex.quote(base_url), "VIRELO_INFERENCE_KEY": _key_expr()})
        p.run = "code ."
        p.notes.append(
            "The Virelo extension (inline completion, docs/VS_CODE_EXTENSION.md) must be installed: "
            "code --install-extension virelo-<version>.vsix, with the .vsix from the release. Or, in VS Code, run "
            '"Virelo: Connect to a Virelo server" and paste the key from `virelo connect --print-key`.'
        )
        p.notes.append(
            "For an agent inside VS Code, use Continue or Cline with Virelo: virelo connect continue, or "
            "virelo connect cline."
        )
    elif tool == "roo":
        # Roo Code keeps its provider settings in VS Code's extension storage, which no file here can set safely.
        p.notes.append(
            "Roo Code is set up in its own settings panel, not by this command. Choose the API provider "
            f"OpenAI Compatible, base URL {v1}, model {model}, and paste the key from `virelo connect --print-key`."
        )
        p.notes.append(
            "Roo Code's repository was archived after 3.54.0, and 3.54.0 does not work in recent VS Code "
            "releases (docs/CODING_TOOLS.md). Continue and Cline are maintained: virelo connect continue."
        )
        p.run = "Roo Code in VS Code"
    if p.env:
        p.notes.append(
            "These variables are for the shell that starts the tool; the key is read from the keychain each time."
        )
    return p


def _continue_model(v1: str, model: str) -> str:
    return (
        f"  - name: Virelo ({model})\n"
        "    provider: openai\n"
        f"    model: {model}\n"
        f"    apiBase: {v1}\n"
        "    apiKey: ${{ secrets.VIRELO_API_KEY }}\n"
        "    roles: [chat, edit, apply]\n"
        "    capabilities: [tool_use]\n"
    )


def unplan(tool: str, home: Path | None = None) -> Plan:
    """What `virelo disconnect TOOL` does: remove the files `plan` made for the tool, and Virelo's entry from the
    files it shares with your own settings. Your own settings stay; everything is backed up first."""
    home = home or Path.home()
    tool = canonical(tool)
    p = Plan(tool)
    if tool == "claude-code":
        p.files.append(FileChange(home / ".claude" / "virelo-settings.json", None))
    elif tool == "codex":
        p.files += [
            FileChange(home / ".codex" / "virelo.config.toml", None),
            FileChange(home / ".codex" / "virelo-models.json", None),
        ]
    elif tool in ("opencode", "kilo"):
        path = home / ".config" / tool / ("opencode.json" if tool == "opencode" else "kilo.json")
        try:
            data = _read_json(path)
        except SetupError as e:
            p.notes.append(str(e))
            data = {}
        providers = data.get("provider")
        if isinstance(providers, dict) and "virelo" in providers:
            del providers["virelo"]
            if not providers:
                del data["provider"]
            p.files.append(FileChange(path, _json(data)))
    elif tool == "continue":
        path = home / ".continue" / "config.yaml"
        if path.exists():
            text = path.read_text()
            if text.startswith("name: Virelo\n") and text.count("  - name:") == 1:  # the file `setup` made
                p.files.append(FileChange(path, None))
            elif "Virelo (" in text:
                p.notes.append(f"{path} is yours: remove its `Virelo (...)` model entry by hand.")
    elif tool == "qwen-code":
        p.notes.append(
            "~/.qwen/settings.json is left as it is (its auth type `openai` may be yours too). Stop exporting "
            "OPENAI_BASE_URL, OPENAI_MODEL and OPENAI_API_KEY."
        )
    elif tool == "cline":
        p.notes.append("Cline keeps its own copy of the key: run `cline auth` with another provider to replace it.")
    elif tool == "roo":
        p.notes.append("Remove the OpenAI Compatible provider with Virelo's URL in Roo Code's settings.")
    if tool in ("opencode", "kilo", "continue", "aider", "openhands", "vscode"):
        p.notes.append("Remove the `export` lines from `virelo setup " + tool + " --env` where you added them.")
    return p


def configured(home: Path | None = None) -> list[str]:
    """Tools that have Virelo's files or entries on this computer (for `virelo status`)."""
    home = home or Path.home()
    found = []
    if (home / ".claude" / "virelo-settings.json").exists():
        found.append("claude-code")
    if (home / ".codex" / "virelo.config.toml").exists():
        found.append("codex")
    for tool, name in (("opencode", "opencode.json"), ("kilo", "kilo.json")):
        path = home / ".config" / tool / name
        try:
            if "virelo" in (_read_json(path).get("provider") or {}):
                found.append(tool)
        except (SetupError, AttributeError, OSError):
            pass
    cont = home / ".continue" / "config.yaml"
    try:
        if cont.exists() and "Virelo (" in cont.read_text():
            found.append("continue")
    except OSError:
        pass
    return found


def apply(p: Plan) -> list[str]:
    """Write the plan's files (backing up the ones that exist); return what was done, one line each."""
    done = []
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for f in p.files:
        if f.content is None:  # removal: keep it as a backup instead
            if f.path.exists():
                backup = f.path.with_name(f"{f.path.name}.virelo-backup-{stamp}")
                f.path.replace(backup)
                done.append(f"{f.path}: removed (saved as {backup.name})")
            continue
        f.path.parent.mkdir(parents=True, exist_ok=True)
        if f.path.exists():
            if f.path.read_text() == f.content:
                done.append(f"{f.path}: already up to date")
                continue
            backup = f.path.with_name(f"{f.path.name}.virelo-backup-{stamp}")
            shutil.copy2(f.path, backup)
            done.append(f"{f.path}: updated (previous version saved as {backup.name})")
        else:
            done.append(f"{f.path}: created")
        tmp = f.path.with_name(f".{f.path.name}.virelo-tmp")
        tmp.write_text(f.content)
        tmp.chmod(f.mode)
        tmp.replace(f.path)
    return done


def shell_lines(p: Plan) -> str:
    return "".join(f"export {k}={v}\n" for k, v in p.env.items())
