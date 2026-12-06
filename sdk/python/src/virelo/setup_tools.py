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
KEY_COMMAND = ["virelo", "connect", "--print-key"]


class SetupError(Exception):
    pass


@dataclass
class FileChange:
    path: Path
    content: str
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


def _replace_toml_table(text: str, header: str, body: str) -> str:
    """Replace the TOML table `[header]` (up to the next table header) with body, or append it. Other tables,
    including sub-tables such as `[header.auth]`, are only touched when they are named here."""
    lines = text.splitlines()
    out: list[str] = []
    skipping = False
    for line in lines:
        m = re.match(r"\s*\[\[?\s*([^\]]+?)\s*\]\]?\s*(#.*)?$", line)
        if m:
            skipping = m.group(1) == header
        if not skipping:
            out.append(line)
    while out and not out[-1].strip():
        out.pop()
    block = f"[{header}]\n{body}".rstrip("\n")
    return ("\n".join(out) + "\n\n" if out else "") + block + "\n"


def _toml_str(s: str) -> str:
    return json.dumps(s)  # a JSON string is a valid TOML basic string


def plan(tool: str, base_url: str, model: str = "virelo-coder", fast_model: str = "virelo-coder-fast",
         home: Path | None = None) -> Plan:  # fmt: skip
    home = home or Path.home()
    v1 = f"{base_url}/v1"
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
        path = home / ".codex" / "config.toml"
        text = path.read_text() if path.exists() else ""
        cmd = key_command()
        text = _replace_toml_table(
            text,
            "model_providers.virelo",
            f'name = "Virelo"\nbase_url = {_toml_str(v1)}\nwire_api = "responses"\n',
        )
        text = _replace_toml_table(
            text,
            "model_providers.virelo.auth",
            f"command = {_toml_str(cmd[0])}\nargs = [{', '.join(_toml_str(a) for a in cmd[1:])}]\n",
        )
        text = _replace_toml_table(text, "profiles.virelo", f'model = {_toml_str(model)}\nmodel_provider = "virelo"\n')
        p.files.append(FileChange(path, text))
        p.run = "codex --profile virelo"
        p.notes.append("Your default model and provider are not changed; Virelo is the `virelo` profile.")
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
        if path.exists():
            raise SetupError(
                f"{path} exists and this command does not edit YAML. Add this model to its `models:` list:\n"
                + _continue_model(v1, model)
            )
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
    else:
        raise SetupError(f"Unknown tool '{tool}'. Known: {', '.join(TOOLS)}.")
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


def apply(p: Plan) -> list[str]:
    """Write the plan's files (backing up the ones that exist); return what was done, one line each."""
    done = []
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for f in p.files:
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
