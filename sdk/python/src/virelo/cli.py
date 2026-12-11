# SPDX-License-Identifier: AGPL-3.0-or-later
"""`virelo` command line: sign in, connect coding tools, chat, coding sessions and teams, jobs.

Sign in once with `virelo login` (the key goes to the system keychain, or to ~/.config/virelo/config.json, mode
0600, where there is none), or pass --base-url/--api-key, or set VIRELO_BASE_URL / VIRELO_API_KEY.
"""

from __future__ import annotations

import json
import sys
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Annotated, Any

import typer

from virelo._core import (
    USER_AGENT,
    AuthenticationError,
    NotFoundError,
    ValidationError,
    VireloError,
    config_path,
    load_config,
    normalise_base_url,
    save_config,
)
from virelo.client import Client
from virelo.models import Process, Team

app = typer.Typer(no_args_is_help=True, add_completion=False, help="Virelo from the command line.")
jobs_app = typer.Typer(no_args_is_help=True, help="Background jobs.")
app.add_typer(jobs_app, name="jobs")
session_app = typer.Typer(
    no_args_is_help=True, help="Coding sessions: agents that each work on their own branch (docs/CODING_SESSIONS.md)."
)
app.add_typer(session_app, name="session")
env_app = typer.Typer(no_args_is_help=True, help="A coding project's variables (values are never shown).")
app.add_typer(env_app, name="env")
process_app = typer.Typer(
    no_args_is_help=True, help="Background processes of a coding project: dev servers, watchers (docs/PREVIEWS.md)."
)
app.add_typer(process_app, name="process")
team_app = typer.Typer(
    no_args_is_help=True,
    help="Coding teams: several agents on one goal, each task reviewed and merged (docs/CODING_TEAMS.md).",
)
app.add_typer(team_app, name="team")

JsonOpt = Annotated[bool, typer.Option("--json", help="Print JSON instead of a table.")]
WsOpt = Annotated[str | None, typer.Option("--workspace", "-w", help="Workspace id (default: your first).")]


class _State:
    base_url: str | None = None
    api_key: str | None = None
    workspace: str | None = None
    client: Client | None = None


STATE = _State()


@app.callback()
def main(
    base_url: Annotated[
        str | None, typer.Option("--base-url", envvar="VIRELO_BASE_URL", help="Your Virelo URL.")
    ] = None,
    api_key: Annotated[
        str | None, typer.Option("--api-key", envvar="VIRELO_API_KEY", help="API key (vk_...).", show_default=False)
    ] = None,
    workspace: Annotated[
        str | None, typer.Option("--workspace", envvar="VIRELO_WORKSPACE", help="Default workspace id.")
    ] = None,
) -> None:
    STATE.base_url, STATE.api_key, STATE.workspace = base_url, api_key, workspace


def client() -> Client:
    if STATE.client is None:
        try:
            STATE.client = Client(STATE.base_url, STATE.api_key, workspace_id=STATE.workspace)
        except VireloError as e:
            fail(str(e))
    return STATE.client


def fail(message: str, code: int = 1) -> None:
    typer.secho(f"Error: {message}", fg=typer.colors.RED, err=True)
    raise typer.Exit(code)


def info(message: str) -> None:
    typer.secho(message, dim=True, err=True)


def _plain(obj: Any) -> Any:
    if isinstance(obj, list):
        return [_plain(o) for o in obj]
    if is_dataclass(obj):
        raw = getattr(obj, "raw", None)
        return raw if raw else {k: v for k, v in asdict(obj).items() if k != "raw"}
    return obj


def print_json(obj: Any) -> None:
    typer.echo(json.dumps(_plain(obj), indent=2, default=str))


def table(rows: list[list[Any]], headers: list[str]) -> None:
    cells = [[str("" if c is None else c) for c in r] for r in rows]
    widths = [max([len(h)] + [len(r[i]) for r in cells]) for i, h in enumerate(headers)]
    typer.secho("  ".join(h.ljust(w) for h, w in zip(headers, widths, strict=True)).rstrip(), bold=True)
    for r in cells:
        typer.echo("  ".join(c.ljust(w) for c, w in zip(r, widths, strict=True)).rstrip())


def run(fn: Any) -> Any:
    try:
        return fn()
    except VireloError as e:
        fail(str(e))
    except TimeoutError as e:
        fail(str(e), 3)
    except KeyboardInterrupt:
        raise typer.Exit(130) from None


# ---------------------------------------------------------------------------- signing in and tools

DEFAULT_MODEL = "virelo-coder"
DEFAULT_FAST_MODEL = "virelo-coder-fast"
KEYS_PAGE = "/settings#api-keys"


def _url(given: str | None, prompt: str = "Virelo URL") -> str:
    cfg = load_config()
    url = given or STATE.base_url or typer.prompt(prompt, default=cfg.get("base_url") or cfg.get("gateway_url") or None)
    try:
        return normalise_base_url(url)
    except VireloError as e:
        fail(str(e))
        raise  # unreachable: fail() exits


def _login(base_url: str | None, key: str | None, workspace: str | None, verify: bool) -> None:
    from virelo import credentials

    url = _url(base_url)
    if not key:
        typer.echo(f'Create a key with access "Full API" at {url}{KEYS_PAGE}, then paste it here.')
        key = typer.prompt("API key (vk_...)", hide_input=True)
    key = key.strip()
    if not key.startswith("vk_"):
        fail("API keys start with vk_. Create one under Settings → API keys.")
    if verify:
        with Client(url, key, workspace_id=workspace) as c:
            try:
                me = c.me()
            except AuthenticationError:
                fail(
                    'The server refused the key. `virelo login` needs a "Full API" key; a "Models only" key is '
                    "for `virelo connect`."
                )
            except VireloError as e:
                fail(str(e))
        typer.echo(f"Signed in as {me.user.name or me.user.email} at {url} ({len(me.workspaces)} workspace(s)).")
    where = credentials.store_account(url, key, {"workspace_id": workspace} if workspace else None)
    typer.echo("Key saved in the system keychain." if where == "keychain" else f"Key saved in {where} (no keychain).")


@app.command()
def login(
    base_url: Annotated[str | None, typer.Argument(help="Your Virelo URL, e.g. https://virelo.example.org")] = None,
    key: Annotated[str | None, typer.Option("--key", help='A "Full API" key (vk_...); asked for when omitted.')] = None,
    workspace: Annotated[str | None, typer.Option("--workspace", "-w", help="Default workspace id.")] = None,
) -> None:
    """Sign in: check an API key with the server and keep it in the system keychain.

    Create the key under Settings → API keys, with access "Full API". Where there is no keychain (a server
    without a desktop session) it is kept in the CLI config file, readable by you only."""
    _login(base_url, key, workspace, verify=True)


@app.command()
def configure(
    base_url: Annotated[str | None, typer.Option("--base-url", help="e.g. https://virelo.example.org")] = None,
    api_key: Annotated[str | None, typer.Option("--api-key", help="Create one in Settings → API keys.")] = None,
    workspace: Annotated[str | None, typer.Option("--workspace", "-w", help="Default workspace id.")] = None,
    verify: Annotated[bool, typer.Option(help="Check the key against the server before saving.")] = True,
) -> None:
    """Save the server URL and API key for later commands (the same as `virelo login`)."""
    _login(base_url, api_key or STATE.api_key, workspace, verify)


NO_MODELS_KEY = (
    'No models key saved. Create a key with access "Models only" in Settings → API keys, then run '
    "`virelo connect https://your-virelo` (or pass it with --key). Tools are never given your account key."
)


def _connect_models(base_url: str | None, key: str | None) -> tuple[str, str]:
    """Check a models key with the gateway and keep it; returns (url, key)."""
    from virelo import credentials

    url = _url(base_url)
    if not key:
        typer.echo(f'Create a key with access "Models only" at {url}{KEYS_PAGE}, then paste it here.')
        key = typer.prompt("Key (vk_...)", hide_input=True)
    key = key.strip()
    if not key.startswith("vk_"):
        fail("Keys start with vk_.")
    models = _gateway_models(url, key)
    where = credentials.store(url, key)
    typer.echo(f"Connected to {url}: {len(models)} model(s) available ({', '.join(m['id'] for m in models)}).")
    typer.echo("Key saved in the system keychain." if where == "keychain" else f"Key saved in {where} (no keychain).")
    return url, key


@app.command()
def connect(
    target: Annotated[
        str | None,
        typer.Argument(
            help="Your Virelo URL, or a tool to set up: claude, codex, vscode, continue, aider, cline, roo, "
            "opencode, kilo, qwen-code, openhands."
        ),
    ] = None,
    key: Annotated[str | None, typer.Option("--key", help="A models key (vk_...); asked for when omitted.")] = None,
    model: Annotated[str | None, typer.Option("--model", "-m", help="Model alias for the tool.")] = None,
    fast_model: Annotated[
        str, typer.Option("--fast-model", help="Alias for the tool's quick background tasks, where it has them.")
    ] = DEFAULT_FAST_MODEL,
    dry_run: Annotated[bool, typer.Option("--print", help="With a tool: show what would be written.")] = False,
    status: Annotated[bool, typer.Option("--status", help="Show the saved connection and test it.")] = False,
    forget: Annotated[bool, typer.Option("--forget", help="Remove the saved key.")] = False,
    print_key: Annotated[
        bool, typer.Option("--print-key", help="Print the saved key (for tools that ask a command for it).")
    ] = False,
) -> None:
    """Connect coding tools and editors on this computer to Virelo's models.

    `virelo connect URL` keeps a "Models only" key (Settings → API keys) in the system keychain.
    `virelo connect TOOL` then configures that tool (docs/CODING_TOOLS.md): files that exist are backed up first,
    and only Virelo's parts of them are added or replaced. Tools read the key with `virelo connect --print-key`;
    it is not written into their files."""
    from virelo import credentials
    from virelo import setup_tools as S

    # Only a "Models only" key is handed to tools, never the account key.
    saved_url, saved_key = credentials.load(None, models_only=True)
    if print_key:
        if not saved_key:
            fail(NO_MODELS_KEY)
        typer.echo(saved_key)
        return
    if status or forget:
        if not saved_url or not saved_key:
            fail("Not connected. Run `virelo connect https://your-virelo`.")
        assert saved_url and saved_key
        if forget:
            credentials.forget(saved_url)
            typer.echo(f"Removed the models key for {saved_url}.")
            return
        models = _gateway_models(saved_url, saved_key)
        typer.echo(f"Connected to {saved_url}: {len(models)} model(s): {', '.join(m['id'] for m in models)}")
        return
    tool = None
    if target and not target.startswith(("http://", "https://")):
        try:
            tool = S.canonical(target)
        except S.SetupError as e:
            fail(f"{e} Or give your Virelo URL, starting with https://.")
    if tool is None:
        _connect_models(target, key)
        typer.echo("Next: virelo connect TOOL (claude, codex, vscode, ...), or start `virelo acp` from an editor.")
        return
    if key or not (saved_url and saved_key):
        if not sys.stdin.isatty() and not key:
            fail(NO_MODELS_KEY)
        _connect_models(STATE.base_url or saved_url, key)
    _setup(tool, model, fast_model, dry_run, env_only=False)


@app.command()
def disconnect(
    tool: Annotated[
        str | None, typer.Argument(help="Only undo this tool's setup (claude, codex, opencode, ...).")
    ] = None,
) -> None:
    """Sign out of this computer, or undo one tool's setup.

    Without a tool: remove the account key and the models key from the keychain and the CLI config file. Tools
    set up with `virelo connect TOOL` then stop working until you connect again. With a tool: remove the files
    `virelo connect TOOL` made, and Virelo's entry from files it shares with your own settings (backed up)."""
    from virelo import credentials
    from virelo import setup_tools as S

    if tool:
        try:
            p = S.unplan(tool)
        except S.SetupError as e:
            fail(str(e))
        for line in S.apply(p) or ["Nothing to remove."]:
            typer.echo(line)
        for note in p.notes:
            typer.echo(note)
        return
    cfg = load_config()
    urls = {u for u in (cfg.get("base_url"), cfg.get("gateway_url"), STATE.base_url) if u}
    if not urls and not (cfg.get("api_key") or cfg.get("inference_key")):
        typer.echo("Nothing to remove: not signed in or connected.")
        return
    for url in sorted(urls):
        credentials.forget(url)
        credentials.forget_account(url)
    typer.echo(f"Removed the saved keys for {', '.join(sorted(urls)) or 'this computer'}.")
    left = S.configured()
    if left:
        typer.echo(f"Tools still set up for Virelo: {', '.join(left)}. Undo one with: virelo disconnect TOOL")


def _get_models(url: str, key: str) -> Any:
    """GET /v1/models, tried three times: a proxy in front of the server can drop or stall one request."""
    import time

    import httpx

    for attempt in range(3):
        try:
            return httpx.get(f"{url}/v1/models", headers={"Authorization": f"Bearer {key}"}, timeout=20)
        except (httpx.TimeoutException, httpx.NetworkError):
            if attempt == 2:
                raise
            time.sleep(1 + attempt * 2)
    raise AssertionError("unreachable")


def _gateway_models(url: str, key: str) -> list[dict[str, Any]]:
    import httpx

    try:
        r = _get_models(url, key)
    except httpx.HTTPError as e:
        fail(f"Could not reach {url}: {e}")
    if r.status_code == 401:
        fail("The server refused the key (revoked, expired or mistyped).")
    if r.status_code >= 400:
        fail(f"The server answered {r.status_code}: {r.text[:200]}")
    return [m for m in r.json().get("data", []) if isinstance(m, dict) and m.get("id")]


def _context_length(url: str, key: str, model: str) -> int | None:
    """The alias's context window as the server reports it, or None (best effort: setup works without it)."""
    import httpx

    try:
        r = _get_models(url, key)
        for m in r.json().get("data", []) if r.status_code == 200 else []:
            n = (m.get("virelo") or {}).get("context_length")
            if m.get("id") == model and isinstance(n, int) and n > 0:
                return n
    except (httpx.HTTPError, ValueError, AttributeError):
        pass
    return None


def _default_model() -> str:
    return load_config().get("default_model") or DEFAULT_MODEL


def _setup(tool: str, model: str | None, fast_model: str, dry_run: bool, env_only: bool) -> None:
    from virelo import credentials
    from virelo import setup_tools as S

    url, key = credentials.load(STATE.base_url, models_only=True)
    if not url or not key:
        fail(NO_MODELS_KEY)
    assert url
    model = model or _default_model()
    try:
        base = normalise_base_url(url)
        extra = {}
        if S.canonical(tool) == "codex":  # Codex is told the model's context window, for its own context management
            extra["context_window"] = _context_length(base, key, model) or S.DEFAULT_CONTEXT_WINDOW
        p = S.plan(tool, base, model, fast_model, **extra)
    except (S.SetupError, VireloError) as e:
        fail(str(e))
    if env_only:
        typer.echo(S.shell_lines(p), nl=False)
        return
    if dry_run:
        for f in p.files:
            typer.echo(f"--- {f.path}\n{f.content}")
    else:
        try:
            for line in S.apply(p):
                typer.echo(line)
        except OSError as e:
            fail(f"Could not write the configuration: {e}")
    if p.env:
        typer.echo('\nIn the shell that starts it (or: eval "$(virelo setup ' + p.tool + ' --env)"):')
        typer.echo(S.shell_lines(p), nl=False)
    for note in p.notes:
        typer.echo(note)
    typer.echo(f"Start it with: {p.run}")


@app.command()
def setup(
    tool: Annotated[
        str,
        typer.Argument(
            help="claude-code, codex, opencode, kilo, continue, cline, qwen-code, aider, openhands, vscode or roo."
        ),
    ],
    model: Annotated[
        str | None, typer.Option("--model", "-m", help="Model alias for the tool (default: `virelo model`).")
    ] = None,
    fast_model: Annotated[
        str, typer.Option("--fast-model", help="Alias for the tool's quick background tasks, where it has them.")
    ] = DEFAULT_FAST_MODEL,
    dry_run: Annotated[bool, typer.Option("--print", help="Show what would be written; change nothing.")] = False,
    env_only: Annotated[
        bool, typer.Option("--env", help='Print only the shell lines (for: eval "$(virelo setup TOOL --env)").')
    ] = False,
) -> None:
    """Configure a coding tool on this computer to use Virelo's models (docs/CODING_TOOLS.md).

    Run `virelo connect` first. Files that exist are backed up before they change, and only Virelo's parts of
    them are added or replaced. The key stays in the keychain: tools ask `virelo connect --print-key` for it."""
    _setup(tool, model, fast_model, dry_run, env_only)


@app.command()
def acp(
    model: Annotated[
        str | None, typer.Option("--model", "-m", help="Model alias the agent uses (default: `virelo model`).")
    ] = None,
    remote: Annotated[
        bool, typer.Option("--remote", help="Work in a coding session on the server instead of your local files.")
    ] = False,
    project: Annotated[
        str | None, typer.Option("--project", "-p", help="With --remote: the project (default: found from the folder).")
    ] = None,
) -> None:
    """Run the coding agent for editors that speak the Agent Client Protocol (Zed, JetBrains, Neovim, Emacs).

    The editor starts this command and talks to it over stdin/stdout; see docs/ACP_INTEGRATION.md. By default
    the agent works in your local files with the server's model (`virelo connect` first). With --remote this
    command only relays: the agent runs on the server in a coding session, with the key from `virelo login`."""
    from virelo import credentials
    from virelo.acp import serve

    if remote:
        serve(STATE.base_url, STATE.api_key, "", remote=True, project=project)
        return
    url, key = credentials.load(STATE.base_url)
    serve(url and normalise_base_url(url), STATE.api_key or key, model or _default_model())


# ---------------------------------------------------------------------------- models


def _models_conn() -> tuple[str, str]:
    from virelo import credentials

    url, key = credentials.load(STATE.base_url)
    if not url or not key:
        fail("Not connected. Run `virelo connect https://your-virelo` (or `virelo login`) first.")
    assert url and key
    return normalise_base_url(url), key


@app.command()
def models(as_json: JsonOpt = False) -> None:
    """List the model aliases your key can use, with their kind and context window."""
    url, key = _models_conn()
    rows = _gateway_models(url, key)
    if as_json:
        print_json(rows)
        return
    default = _default_model()
    table(
        [
            [
                m["id"] + (" *" if m["id"] == default else ""),
                (m.get("virelo") or {}).get("kind", ""),
                (m.get("virelo") or {}).get("context_length") or "",
                "yes" if (m.get("virelo") or {}).get("available", True) else "no",
                ((m.get("virelo") or {}).get("description") or "")[:60],
            ]
            for m in rows
        ],
        ["ALIAS", "KIND", "CONTEXT", "AVAILABLE", "DESCRIPTION"],
    )
    info("* the default for `virelo connect TOOL`, `setup` and `acp` (change it with: virelo model use ALIAS)")


model_app = typer.Typer(
    no_args_is_help=False, invoke_without_command=True, help="The default model alias for tools and `acp`."
)
app.add_typer(model_app, name="model")


@model_app.callback()
def model_show(ctx: typer.Context) -> None:
    """Show the default model alias."""
    if ctx.invoked_subcommand is None:
        cfg = load_config()
        typer.echo(_default_model() + ("" if cfg.get("default_model") else " (built-in default)"))


@model_app.command("use")
def model_use(alias: Annotated[str, typer.Argument(help="A model alias from `virelo models`.")]) -> None:
    """Make ALIAS the default model for `virelo connect TOOL`, `setup` and `acp`.

    Tools set up before keep their model until you run `virelo connect TOOL` again."""
    url, key = _models_conn()
    found = {m["id"]: m for m in _gateway_models(url, key)}
    if alias not in found:
        fail(f"{url} has no model '{alias}' for this key. Run `virelo models` to see them.")
    kind = (found[alias].get("virelo") or {}).get("kind")
    if kind and kind != "chat":
        fail(f"{alias} is a {kind} model; coding tools need a chat model.")
    save_config({**load_config(), "default_model": alias})
    typer.echo(f"Default model: {alias}. Run `virelo connect TOOL` again for tools you set up before.")


# ---------------------------------------------------------------------------- status and checks


def _health(url: str) -> tuple[bool, str]:
    import httpx

    try:
        r = httpx.get(f"{url}/api/health/ready", timeout=15)
    except httpx.HTTPError as e:
        return False, f"not reachable ({type(e).__name__})"
    if r.status_code == 200:
        return True, "ready"
    try:
        detail = r.json()
    except ValueError:
        detail = r.text[:120]
    if isinstance(detail, dict):
        bad = [k for k, v in (detail.get("checks") or {}).items() if v not in (True, "ok")]
        detail = ", ".join(bad) or detail.get("status") or r.status_code
    return False, f"not ready (HTTP {r.status_code}: {detail})"


@app.command()
def status(as_json: JsonOpt = False) -> None:
    """Show the server, your account, the models key, the default model and the tools set up for Virelo.

    Keys are never shown, only where they are kept and whether the server accepts them."""
    from virelo import credentials
    from virelo import setup_tools as S

    cfg = load_config()
    out: dict[str, Any] = {}
    url = STATE.base_url or cfg.get("base_url") or cfg.get("gateway_url")
    if not url:
        fail("Not signed in. Run `virelo login https://your-virelo`.")
    url = normalise_base_url(url)
    ok, health = _health(url)
    out["server"] = {"url": url, "ready": ok, "state": health}
    acc_src = credentials.account_source()
    out["account"] = {"key_in": acc_src}
    if acc_src:
        try:
            me = client().me()
            out["account"].update(
                signed_in=True, user=me.user.name or me.user.email, workspaces=[w.name for w in me.workspaces]
            )
        except VireloError as e:
            out["account"].update(signed_in=False, error=str(e))
    m_url, m_key = credentials.load(STATE.base_url)
    out["models"] = {"key_in": credentials.models_source(), "default_model": _default_model()}
    if m_url and m_key:
        import httpx

        try:
            r = httpx.get(f"{normalise_base_url(m_url)}/v1/models", headers={"Authorization": f"Bearer {m_key}"},
                          timeout=20)  # fmt: skip
            out["models"]["accepted"] = r.status_code == 200
            if r.status_code == 200:
                out["models"]["aliases"] = [m.get("id") for m in r.json().get("data", [])]
            else:
                out["models"]["error"] = f"HTTP {r.status_code}"
        except httpx.HTTPError as e:
            out["models"].update(accepted=False, error=type(e).__name__)
    out["workspace"] = STATE.workspace or cfg.get("workspace_id")
    out["tools"] = S.configured()
    if as_json:
        print_json(out)
        return
    a, m = out["account"], out["models"]
    typer.echo(f"Server     {url}: {health}")
    if not acc_src:
        typer.echo("Account    not signed in (virelo login)")
    elif a.get("signed_in"):
        typer.echo(f"Account    {a['user']}, {len(a['workspaces'])} workspace(s); key in {acc_src}")
    else:
        typer.echo(f"Account    key in {acc_src} was not accepted: {a.get('error')}")
    if not m["key_in"]:
        typer.echo("Models     not connected (virelo connect)")
    elif m.get("accepted"):
        typer.echo(f"Models     {len(m.get('aliases', []))} alias(es); key in {m['key_in']}")
    else:
        typer.echo(f"Models     key in {m['key_in']} was not accepted: {m.get('error')}")
    typer.echo(f"Model      {m['default_model']}")
    if out["workspace"]:
        typer.echo(f"Workspace  {out['workspace']}")
    typer.echo(f"Tools      {', '.join(out['tools']) or 'none set up with virelo connect TOOL'}")


@app.command("test")
def test_connection(
    model: Annotated[str | None, typer.Option("--model", "-m", help="Alias to ask (default: `virelo model`).")] = None,
) -> None:
    """Check the connection end to end: the server, your keys, and a short answer from the model.

    Exits 1 if a check fails. Keys are never shown."""
    import time

    import httpx

    from virelo import credentials

    cfg = load_config()
    url = STATE.base_url or cfg.get("base_url") or cfg.get("gateway_url")
    if not url:
        fail("Not signed in or connected. Run `virelo login` or `virelo connect`.")
    url = normalise_base_url(url)
    failed = False

    def check(ok: bool, text: str) -> None:
        nonlocal failed
        failed = failed or not ok
        typer.secho(("ok    " if ok else "FAIL  ") + text, fg=None if ok else typer.colors.RED)

    ok, health = _health(url)
    check(ok, f"server {url}: {health}")
    if credentials.account_source():
        try:
            me = client().me()
            check(True, f"account key accepted ({me.user.name or me.user.email})")
        except VireloError as e:
            check(False, f"account key: {e}")
    m_url, m_key = credentials.load(STATE.base_url)
    if not m_key:
        check(False, "no models key: run `virelo connect`")
        raise typer.Exit(1)
    base = normalise_base_url(m_url or url)
    alias = model or _default_model()
    headers = {"Authorization": f"Bearer {m_key}"}
    try:
        r = _get_models(base, m_key)
        ids = [m.get("id") for m in r.json().get("data", [])] if r.status_code == 200 else []
        check(r.status_code == 200, f"models key {'accepted' if r.status_code == 200 else f'HTTP {r.status_code}'}")
        if r.status_code == 200:
            check(alias in ids, f"model {alias} {'is available' if alias in ids else 'is not available for this key'}")
        if r.status_code != 200 or alias not in ids:
            raise typer.Exit(1)
        for attempt in range(3):  # a connection that never opened sent nothing, so trying again is safe
            t0 = time.monotonic()
            try:
                r = httpx.post(
                    f"{base}/v1/chat/completions",
                    headers={**headers, "User-Agent": f"{USER_AGENT} (virelo test)"},
                    json={"model": alias, "messages": [{"role": "user", "content": "Reply with one word: ready"}],
                          "max_tokens": 256},
                    timeout=httpx.Timeout(180, connect=20),
                )  # fmt: skip
                break
            except (httpx.ConnectTimeout, httpx.ConnectError):
                if attempt == 2:
                    raise
                time.sleep(1 + attempt * 2)
        took = time.monotonic() - t0
        if r.status_code == 200:
            choice = (r.json().get("choices") or [{}])[0]
            text = ((choice.get("message") or {}).get("content") or "").strip()
            check(True, f"{alias} answered in {took:.1f} s" + (f": {text[:60]!r}" if text else ""))
        else:
            check(False, f"{alias}: HTTP {r.status_code} {r.text[:200]}")
    except httpx.HTTPError as e:
        check(False, f"model gateway: {type(e).__name__}: {e}")
    if failed:
        raise typer.Exit(1)


# ---------------------------------------------------------------------------- account and workspaces


@app.command()
def whoami(as_json: JsonOpt = False) -> None:
    """Show the account the API key belongs to."""
    me = run(client().me)
    if as_json:
        print_json(me)
        return
    typer.echo(f"{me.user.name or me.user.email} <{me.user.email}>  at {client().base_url}")
    table([[w.id, w.name, w.role] for w in me.workspaces], ["WORKSPACE", "NAME", "ROLE"])


@app.command()
def workspaces(as_json: JsonOpt = False) -> None:
    """List your workspaces (the same as `virelo workspace list`)."""
    ws = run(client().workspaces.list)
    if as_json:
        print_json(ws)
    else:
        default = STATE.workspace or load_config().get("workspace_id")
        table([[w.id + (" *" if w.id == default else ""), w.name, w.role] for w in ws], ["ID", "NAME", "ROLE"])


workspace_app = typer.Typer(no_args_is_help=True, help="Your workspaces.")
app.add_typer(workspace_app, name="workspace")


@workspace_app.command("list")
def workspace_list(as_json: JsonOpt = False) -> None:
    """List your workspaces; * marks the default."""
    workspaces(as_json)


@workspace_app.command("create")
def workspace_create(
    name: Annotated[str, typer.Argument(help="The new workspace's name.")],
    use: Annotated[bool, typer.Option("--use", help="Make it the default workspace.")] = False,
    as_json: JsonOpt = False,
) -> None:
    """Create a workspace; you are its owner."""
    w = run(lambda: client().workspaces.create(name))
    if use:
        save_config({**load_config(), "workspace_id": w.id})
    if as_json:
        print_json(w)
    else:
        typer.echo(f"Created workspace {w.name} ({w.id})" + (", now the default." if use else "."))


@workspace_app.command("use")
def workspace_use(
    workspace_id: Annotated[str, typer.Argument(help="A workspace id from `virelo workspace list`.")],
) -> None:
    """Make a workspace the default for commands that take --workspace."""
    w = run(lambda: client().workspaces.get(workspace_id))
    save_config({**load_config(), "workspace_id": w.id})
    typer.echo(f"Default workspace: {w.name} ({w.id}).")


# ---------------------------------------------------------------------------- chat


def _print_events(events: Any, thinking: bool, tools: bool) -> tuple[bool, Any]:
    """Print a run's events as they arrive (the answer on stdout, the rest on stderr). Returns whether text was
    written and the final run from the `done` event (None if the stream ended without one)."""
    wrote_text, final = False, None
    for ev in events:
        if ev.type == "done":
            final = ev.run
        if ev.type == "text":
            typer.echo(ev.delta, nl=False)
            sys.stdout.flush()
            wrote_text = True
        elif ev.type == "thinking" and thinking:
            typer.secho(ev.delta, dim=True, nl=False, err=True)
        elif ev.type == "tool_call" and tools:
            typer.secho(f"\n[tool] {ev.name}({json.dumps(ev.args)[:200]})", fg=typer.colors.CYAN, err=True)
        elif ev.type == "notice":
            info(f"\n{ev.message}")
    return wrote_text, final


def _chat_once(c: Client, message: str, ws: str | None, conv: str | None, thinking: bool, tools: bool) -> str:
    stream = c.chat.stream(message, conversation_id=conv, workspace_id=ws)
    wrote_text, _ = _print_events(stream, thinking, tools)
    run_ = stream.run
    if run_.status != "succeeded":
        if wrote_text:
            typer.echo()
        fail(f"The run ended {run_.status}: {run_.error or 'no details'}")
    if not wrote_text:  # stream dropped before any text arrived: show the saved answer
        detail = c.conversations.get(stream.conversation_id)
        saved = [m.content for m in detail.messages if m.run_id == run_.id and m.role == "assistant"]
        typer.echo(saved[-1] if saved else "", nl=False)
    typer.echo()
    return stream.conversation_id


@app.command()
def chat(
    message: Annotated[list[str] | None, typer.Argument(help="The message. Omit for an interactive session.")] = None,
    workspace: WsOpt = None,
    conversation: Annotated[
        str | None, typer.Option("--conversation", "-c", help="Continue this conversation.")
    ] = None,
    thinking: Annotated[bool, typer.Option(help="Show the model's reasoning (stderr).")] = False,
    tools: Annotated[bool, typer.Option(help="Show tool calls (stderr).")] = True,
) -> None:
    """Chat with Virelo; the answer streams as it is written."""
    c = client()
    text = " ".join(message or []).strip()
    if text or not sys.stdin.isatty():
        text = text or sys.stdin.read().strip()
        if not text:
            fail("Nothing to send.")
        conv = run(lambda: _chat_once(c, text, workspace, conversation, thinking, tools))
        info(f"conversation {conv} (continue with: virelo chat -c {conv} ...)")
        return
    info("Interactive chat. Empty line or Ctrl-D to quit.")
    conv = conversation
    while True:
        try:
            line = typer.prompt("you", default="", show_default=False, prompt_suffix="> ")
        except (EOFError, typer.Abort):
            break
        if not line.strip():
            break
        conv = run(lambda line=line, conv=conv: _chat_once(c, line, workspace, conv, thinking, tools))
    if conv:
        info(f"conversation {conv}")


# ---------------------------------------------------------------------------- files and search


@app.command()
def upload(
    files: Annotated[list[Path], typer.Argument(exists=True, dir_okay=False, readable=True)],
    workspace: WsOpt = None,
    collection: Annotated[
        str | None, typer.Option("--collection", help="Also index into this knowledge collection.")
    ] = None,
    wait: Annotated[bool, typer.Option(help="With --collection: wait until indexing finishes.")] = False,
    as_json: JsonOpt = False,
) -> None:
    """Upload files (large files use resumable chunked upload)."""
    c = client()
    out = []
    for f in files:

        def progress(sent: int, total: int, name: str = f.name) -> None:
            if total > 64 * 1024**2:
                info(f"{name}: {sent * 100 // max(total, 1)}%")

        asset = run(lambda f=f: c.assets.upload(f, workspace, on_progress=progress))
        row: dict[str, Any] = {"asset": asset.raw}
        if collection:
            doc = run(lambda asset=asset: c.knowledge.add_document(collection, asset_id=asset.id))
            row["document"] = doc.raw
            if wait and doc.job_id:
                job = run(lambda doc=doc: c.jobs.wait(doc.job_id))
                row["job"] = job.raw
                if job.status != "succeeded":
                    info(f"{f.name}: indexing {job.status}: {job.error}")
        out.append(row)
        if not as_json:
            typer.echo(f"{asset.id}  {asset.name}  {asset.size_bytes} bytes  {asset.kind}")
    if as_json:
        print_json(out)


@app.command()
def search(
    query: Annotated[list[str], typer.Argument(help="What to look for.")],
    workspace: WsOpt = None,
    k: Annotated[int, typer.Option("-k", help="Number of passages.")] = 5,
    collection: Annotated[list[str] | None, typer.Option("--collection", help="Limit to collection(s).")] = None,
    as_json: JsonOpt = False,
) -> None:
    """Search the workspace knowledge base."""
    hits = run(lambda: client().knowledge.search(" ".join(query), workspace, collection_ids=collection, k=k))
    if as_json:
        print_json(hits)
        return
    if not hits:
        typer.echo("No results.")
    for i, h in enumerate(hits, 1):
        typer.secho(f"[{i}] {h.citation}  (score {h.score:.3f})", bold=True)
        typer.echo("    " + " ".join(h.text.split())[:400])
        if h.source_url:
            typer.secho(f"    {h.source_url}", dim=True)


# ---------------------------------------------------------------------------- jobs


def _job_rows(jobs: list[Any]) -> None:
    table(
        [
            [j.id, j.kind, j.status, f"{round((j.progress or 0) * 100)}%", (j.created_at or "")[:19], j.error or ""]
            for j in jobs
        ],
        ["ID", "KIND", "STATUS", "PROGRESS", "CREATED", "ERROR"],
    )


@jobs_app.command("list")
def jobs_list(
    workspace: WsOpt = None,
    status: Annotated[str | None, typer.Option(help="queued, running, succeeded, failed or cancelled")] = None,
    kind: Annotated[str | None, typer.Option(help="Kind prefix, e.g. knowledge.")] = None,
    limit: int = 20,
    as_json: JsonOpt = False,
) -> None:
    """List recent jobs."""
    jobs = run(lambda: client().jobs.list(workspace, status=status, kind=kind, limit=limit))
    print_json(jobs) if as_json else _job_rows(jobs)


@jobs_app.command("get")
def jobs_get(job_id: str, as_json: JsonOpt = True) -> None:
    """Show one job."""
    job = run(lambda: client().jobs.get(job_id))
    print_json(job) if as_json else _job_rows([job])


@jobs_app.command("wait")
def jobs_wait(
    job_id: str,
    timeout: Annotated[float, typer.Option(help="Give up after this many seconds (exit code 3).")] = 3600,
    as_json: JsonOpt = False,
) -> None:
    """Wait for a job to finish; exits non-zero unless it succeeded."""
    last: dict[str, Any] = {}

    def update(j: Any) -> None:
        note = (j.output or {}).get("note", "")
        key = (j.status, round(j.progress or 0, 2), note)
        if key != last.get("k") and not as_json:
            info(f"{j.status} {round((j.progress or 0) * 100)}% {note}".rstrip())
            last["k"] = key

    job = run(lambda: client().jobs.wait(job_id, timeout=timeout, on_update=update))
    if as_json:
        print_json(job)
    else:
        typer.echo(f"{job.id} {job.status}" + (f": {job.error}" if job.error else ""))
    if job.status != "succeeded":
        raise typer.Exit(1)


@jobs_app.command("submit")
def jobs_submit(
    kind: str,
    input_json: Annotated[str, typer.Option("--input", help="JSON object, or @file.json")] = "{}",
    workspace: WsOpt = None,
    wait: bool = False,
) -> None:
    """Start a job of the given kind (see `virelo jobs kinds`)."""
    raw = Path(input_json[1:]).read_text() if input_json.startswith("@") else input_json
    try:
        payload = json.loads(raw)
    except ValueError as e:
        fail(f"--input is not valid JSON: {e}")
    job = run(lambda: client().jobs.submit(kind, payload, workspace))
    typer.echo(job.id)
    if wait:
        jobs_wait(job.id)


@jobs_app.command("kinds")
def jobs_kinds(as_json: JsonOpt = False) -> None:
    """List the job kinds this server runs."""
    kinds = run(client().jobs.kinds)
    print_json(kinds) if as_json else table([[k.kind, k.queue, k.about] for k in kinds], ["KIND", "QUEUE", "ABOUT"])


@jobs_app.command("cancel")
def jobs_cancel(job_id: str) -> None:
    """Cancel a queued or running job."""
    run(lambda: client().jobs.cancel(job_id))
    typer.echo("Cancel requested.")


# ---------------------------------------------------------------------------- coding sessions

ProjectArg = Annotated[str, typer.Argument(help="Coding project id (see `virelo projects`).")]
SessionArg = Annotated[str, typer.Argument(help="Session id (see `virelo session list PROJECT`).")]
ThinkingOpt = Annotated[bool, typer.Option(help="Show the model's reasoning (stderr).")]
ToolsOpt = Annotated[bool, typer.Option(help="Show tool calls (stderr).")]


@app.command()
def projects(workspace: WsOpt = None, as_json: JsonOpt = False) -> None:
    """List the workspace's coding projects."""
    rows = run(lambda: client().coding.projects(workspace))
    if as_json:
        print_json(rows)
    else:
        table([[p.id, p.name, p.status, p.default_branch or ""] for p in rows], ["ID", "NAME", "STATUS", "BRANCH"])


def _session_rows(rows: list[Any]) -> None:
    def state(s: Any) -> str:
        r = s.latest_run
        return s.status if s.status != "active" or r is None else f"active, {r.status}"

    table(
        [[s.id, s.title[:40], s.branch, state(s), (s.updated_at or "")[:19]] for s in rows],
        ["ID", "TITLE", "BRANCH", "STATE", "UPDATED"],
    )


def _follow(c: Client, run_id: str, thinking: bool, tools: bool) -> None:
    """Stream a turn until it ends (the stream resumes after a dropped connection); exit 1 unless it succeeded."""
    wrote_text, final = _print_events(c.runs.events(run_id), thinking, tools)
    if final is None or not final.done:  # the stream gave up before the end: wait for the outcome
        final = c.runs.wait(run_id, timeout=24 * 3600, poll_interval=3)
    if not wrote_text and final.conversation_id:  # a finished turn streams no text: show the saved answer
        detail = c.conversations.get(final.conversation_id)
        saved = [m.content for m in detail.messages if m.run_id == run_id and m.role == "assistant"]
        typer.echo(saved[-1] if saved else "", nl=False)
    typer.echo()
    if final.status != "succeeded":
        fail(f"The turn ended {final.status}: {final.error or 'no details'}")


@session_app.command("new")
def session_new(
    project: ProjectArg,
    title: Annotated[str, typer.Argument(help="What the session is for.")],
    prompt: Annotated[str | None, typer.Option("--prompt", "-p", help="Start the agent with this instruction.")] = None,
    base: Annotated[str | None, typer.Option("--base", help="Branch to start from (default: the checkout's).")] = None,
    branch: Annotated[
        str | None, typer.Option("--branch", help="New branch name (default: virelo/<title>-<id>).")
    ] = None,
    watch: Annotated[bool, typer.Option(help="With --prompt: stream the agent's answer.")] = True,
    thinking: ThinkingOpt = False,
    tools: ToolsOpt = True,
    as_json: JsonOpt = False,
) -> None:
    """Start a session on a new branch."""
    c = client()
    sess, started = run(lambda: c.coding.create_session(project, title, base_branch=base, branch=branch, prompt=prompt))
    if as_json:
        print_json(sess)
    else:
        info(f"session {sess.id} on branch {sess.branch} (from {sess.base_branch})")
    if started and watch and not as_json:
        run(lambda: _follow(c, started.id, thinking, tools))


@session_app.command("list")
def session_list(
    project: ProjectArg,
    status: Annotated[str, typer.Option(help="active, archived or all")] = "active",
    query: Annotated[str | None, typer.Option("--query", "-q", help="Search titles, branches and messages.")] = None,
    limit: int = 50,
    as_json: JsonOpt = False,
) -> None:
    """List a project's sessions, most recently active first."""
    rows = run(lambda: client().coding.sessions(project, status=status, query=query, limit=limit))
    print_json(rows) if as_json else _session_rows(rows)


@session_app.command("show")
def session_show(session: SessionArg, as_json: JsonOpt = False) -> None:
    """Show a session: branch, state of its worktree and latest turn."""
    s = run(lambda: client().coding.session(session))
    if as_json:
        print_json(s)
        return
    r = s.latest_run
    wt = s.worktree or {}
    typer.secho(s.title, bold=True)
    typer.echo(f"id            {s.id}\nproject       {s.project_id}\nconversation  {s.conversation_id}")
    typer.echo(f"branch        {s.branch} (from {s.base_branch} at {s.base_commit[:12]})")
    typer.echo(f"status        {s.status}" + (f", forked from {s.forked_from}" if s.forked_from else ""))
    if wt.get("present"):
        typer.echo(
            f"worktree      at {str(wt.get('head', ''))[:12]}" + (", uncommitted changes" if wt.get("dirty") else "")
        )
    elif wt.get("error"):
        typer.echo(f"worktree      unavailable: {wt['error']}")
    if r:
        typer.echo(f"latest turn   {r.id} {r.status}" + (f": {r.error}" if r.error else ""))


@session_app.command("send")
def session_send(
    session: SessionArg,
    message: Annotated[list[str] | None, typer.Argument(help="The instruction (or on stdin).")] = None,
    watch: Annotated[bool, typer.Option(help="Stream the agent's answer.")] = True,
    thinking: ThinkingOpt = False,
    tools: ToolsOpt = True,
) -> None:
    """Give the session's agent an instruction."""
    text = " ".join(message or []).strip() or ("" if sys.stdin.isatty() else sys.stdin.read().strip())
    if not text:
        fail("Nothing to send.")
    c = client()
    _, started = run(lambda: c.coding.send(session, text))
    info(f"turn {started.id}")
    if watch:
        run(lambda: _follow(c, started.id, thinking, tools))


@session_app.command("watch")
def session_watch(session: SessionArg, thinking: ThinkingOpt = False, tools: ToolsOpt = True) -> None:
    """Follow the session's latest turn from its start (reconnects after a dropped connection)."""
    c = client()
    s = run(lambda: c.coding.session(session))
    if s.latest_run is None:
        fail("The session has no turns yet.")
    assert s.latest_run
    rid = s.latest_run.id
    run(lambda: _follow(c, rid, thinking, tools))


@session_app.command("stop")
def session_stop(session: SessionArg) -> None:
    """Stop the agent's current turn (the files stay as they are)."""
    stopped = run(lambda: client().coding.cancel(session))
    typer.echo("Stopped." if stopped else "Nothing was running.")


@session_app.command("pause")
def session_pause(session: SessionArg) -> None:
    """Stop the current turn and save a checkpoint; `resume` continues, from any device."""
    cp = run(lambda: client().coding.pause(session))
    typer.echo(f"Paused. Checkpoint {cp.id}" + (" (nothing new since the last one)" if cp.unchanged else ""))


@session_app.command("resume")
def session_resume(
    session: SessionArg,
    message: Annotated[
        list[str] | None, typer.Argument(help="Instruction (default: continue where it left off).")
    ] = None,
    watch: Annotated[bool, typer.Option(help="Stream the agent's answer.")] = True,
    thinking: ThinkingOpt = False,
    tools: ToolsOpt = True,
) -> None:
    """Start the agent's next turn."""
    c = client()
    _, started = run(lambda: c.coding.resume(session, " ".join(message or []).strip() or None))
    info(f"turn {started.id}")
    if watch:
        run(lambda: _follow(c, started.id, thinking, tools))


@session_app.command("diff")
def session_diff(
    session: SessionArg,
    stat: Annotated[bool, typer.Option("--stat", help="Only the changed files and the summary.")] = False,
    as_json: JsonOpt = False,
) -> None:
    """What the session changed since it started (commits and uncommitted work), and merge conflicts."""
    ch = run(lambda: client().coding.changes(session, patch=not stat))
    if as_json:
        print_json(ch)
        return
    if stat or not ch.get("patch"):
        for f in ch.get("files", []):
            typer.echo(f"{f['status']}  {f.get('from', '') + ' -> ' if f.get('from') else ''}{f['path']}")
    else:
        typer.echo(ch["patch"], nl=not ch["patch"].endswith("\n"))
        if ch.get("patch_truncated"):
            info("(the diff was cut short: it is too long to send at once)")
    info(f"{ch.get('summary') or 'No changes.'} {ch.get('commits', 0)} commit(s) on {ch.get('branch')}.")
    conflicts = ch.get("conflicts")
    if conflicts is None:
        info(f"The base branch {ch.get('base_branch')} no longer exists.")
    elif conflicts:
        typer.secho(
            f"Would conflict with {ch.get('base_branch')}: {', '.join(conflicts)}", fg=typer.colors.YELLOW, err=True
        )


@session_app.command("checkpoints")
def session_checkpoints(session: SessionArg, as_json: JsonOpt = False) -> None:
    """List the session's checkpoints, newest first."""
    cps = run(lambda: client().coding.checkpoints(session))
    if as_json:
        print_json(cps)
    else:
        table(
            [[cp.id, (cp.at or "")[:19], cp.sha[:12], cp.message] for cp in cps], ["ID", "SAVED", "COMMIT", "MESSAGE"]
        )


@session_app.command("checkpoint")
def session_checkpoint(
    session: SessionArg, message: Annotated[str, typer.Option("--message", "-m")] = "Checkpoint"
) -> None:
    """Save the session's files as a checkpoint."""
    cp = run(lambda: client().coding.checkpoint(session, message))
    typer.echo(cp.id + ("  (nothing changed since this one)" if cp.unchanged else ""))


@session_app.command("restore")
def session_restore(
    session: SessionArg, checkpoint: Annotated[str, typer.Argument(help="Checkpoint id (see `checkpoints`).")]
) -> None:
    """Put the files back as they were at a checkpoint (the current state is saved first)."""
    res = run(lambda: client().coding.restore(session, checkpoint))
    typer.echo(f"Restored {res.get('restored')}. To undo: virelo session restore {session} {res.get('saved_before')}")


@session_app.command("fork")
def session_fork(
    session: SessionArg,
    title: Annotated[str | None, typer.Option("--title", help="Title of the new session.")] = None,
    as_json: JsonOpt = False,
) -> None:
    """Start a new session from this one's files and conversation, on a new branch."""
    s = run(lambda: client().coding.fork(session, title))
    print_json(s) if as_json else typer.echo(f"{s.id}  {s.branch}")


@session_app.command("rename")
def session_rename(session: SessionArg, title: Annotated[list[str], typer.Argument()]) -> None:
    """Change the session's title."""
    s = run(lambda: client().coding.rename_session(session, " ".join(title)))
    typer.echo(s.title)


@session_app.command("archive")
def session_archive(session: SessionArg) -> None:
    """Save a checkpoint and remove the worktree; the branch and checkpoints stay."""
    run(lambda: client().coding.archive(session))
    typer.echo("Archived.")


@session_app.command("unarchive")
def session_unarchive(session: SessionArg) -> None:
    """Bring an archived session's worktree back."""
    run(lambda: client().coding.unarchive(session))
    typer.echo("Active again.")


@session_app.command("delete")
def session_delete(
    session: SessionArg,
    keep_branch: Annotated[
        bool, typer.Option("--keep-branch", help="Keep the git branch (merged or pushed work).")
    ] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Do not ask.")] = False,
) -> None:
    """Delete the session: worktree, checkpoints, conversation and (unless --keep-branch) its branch."""
    c = client()
    if not yes:
        s = run(lambda: c.coding.session(session))
        what = "" if keep_branch else f" and branch {s.branch}"
        if not typer.confirm(f"Delete session {s.title!r}{what}? This cannot be undone."):
            raise typer.Exit(1)
    run(lambda: c.coding.delete_session(session, keep_branch=keep_branch))
    typer.echo("Deleted.")


@env_app.command("list")
def env_list(project: ProjectArg, as_json: JsonOpt = False) -> None:
    """List the project's variables (names only)."""
    rows = run(lambda: client().coding.env(project))
    if as_json:
        print_json(rows)
    else:
        table(
            [[e.name, "secret" if e.secret else "plain", (e.updated_at or "")[:19]] for e in rows],
            ["NAME", "KIND", "UPDATED"],
        )


@env_app.command("set")
def env_set(
    project: ProjectArg,
    name: Annotated[str, typer.Argument(help="e.g. DATABASE_URL")],
    value: Annotated[
        str | None, typer.Argument(help="Omit to type it hidden, or pipe it on stdin (keeps it out of shell history).")
    ] = None,
    plain: Annotated[bool, typer.Option("--plain", help="Not a secret: do not mask it in command output.")] = False,
) -> None:
    """Set a variable for the project's commands, terminals and agent (masked in output unless --plain)."""
    if value is None:
        if sys.stdin.isatty():
            value = typer.prompt(f"{name}", hide_input=not plain)
        else:
            value = sys.stdin.read()
            value = value[:-1] if value.endswith("\n") else value
    assert value is not None
    run(lambda: client().coding.set_env(project, name, value, secret=not plain))
    typer.echo(f"Set {name}.")


@env_app.command("unset")
def env_unset(project: ProjectArg, name: str) -> None:
    """Remove a variable."""
    run(lambda: client().coding.delete_env(project, name))
    typer.echo(f"Removed {name}.")


# ---------------------------------------------------------------------------- processes and previews

SessionOpt = Annotated[
    str | None, typer.Option("--session", "-s", help="A coding session's worktree instead of the project's checkout.")
]


def _proc_state(p: Any) -> str:
    if p.running:
        return "running"
    return "stopped" if p.stopped else f"exit {p.exit_code}"


@process_app.command("list")
def process_list(project: ProjectArg, session: SessionOpt = None, as_json: JsonOpt = False) -> None:
    """List the background processes, newest first."""
    rows = run(lambda: client().coding.processes(project, session=session))
    if as_json:
        print_json(rows)
    else:
        table(
            [[p.id, p.name[:30], _proc_state(p), (p.started_at or "")[:19], p.command[:60]] for p in rows],
            ["ID", "NAME", "STATE", "STARTED", "COMMAND"],
        )


@process_app.command("start")
def process_start(
    project: ProjectArg,
    command: Annotated[list[str], typer.Argument(help="The command line, e.g. -- npm run dev -- --port 3000")],
    name: Annotated[str | None, typer.Option("--name", "-n", help="A short name, e.g. web.")] = None,
    session: SessionOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Start a command in the background; it keeps running until it ends or you stop it."""
    p = run(lambda: client().coding.start_process(project, " ".join(command), name=name, session=session))
    if as_json:
        print_json(p)
    else:
        typer.echo(f"Started {p.id} ({p.name}): {_proc_state(p)}.")
        info(f"Output: virelo process logs {project} {p.id}" + (f" --session {session}" if session else ""))


@process_app.command("logs")
def process_logs(
    project: ProjectArg,
    process_id: Annotated[str, typer.Argument(help="Process id (see `virelo process list`).")],
    tail: Annotated[int, typer.Option(help="Bytes from the end.")] = 65536,
    follow: Annotated[bool, typer.Option("--follow", "-f", help="Keep printing new output until it ends.")] = False,
    session: SessionOpt = None,
) -> None:
    """Print the end of a process's output (secret values are masked)."""
    import time

    c = client()
    res = run(lambda: c.coding.process_log(project, process_id, tail=tail, session=session))
    text = res["log"]
    typer.echo(text, nl=False)
    if not follow:
        return
    total = res["process"].get("log_bytes", len(text.encode()))
    try:
        while True:
            time.sleep(1.5)
            res = run(lambda: c.coding.process_log(project, process_id, tail=512 * 1024, session=session))
            now = res["process"].get("log_bytes", 0)
            if now > total:
                data = res["log"].encode()
                typer.echo(data[-(now - total) :].decode("utf-8", "replace"), nl=False)
            elif now < total:  # the log was rotated
                typer.echo(res["log"][-4096:], nl=False)
            total = now
            if not res["process"].get("running"):
                info(f"[{_proc_state(Process.from_dict(res['process']))}]")
                return
    except KeyboardInterrupt:
        raise typer.Exit(130) from None


@process_app.command("stop")
def process_stop(project: ProjectArg, process_id: str, session: SessionOpt = None) -> None:
    """Stop a process and everything it started."""
    stopped = run(lambda: client().coding.stop_process(project, process_id, session=session))
    typer.echo("Stopped." if stopped else "It was not running.")


@app.command()
def ports(project: ProjectArg, session: SessionOpt = None, as_json: JsonOpt = False) -> None:
    """List the TCP ports something listens on in a project's sandbox."""
    rows = run(lambda: client().coding.ports(project, session=session))
    if as_json:
        print_json(rows)
    else:
        table(
            [
                [
                    e.port,
                    ", ".join(e.addresses),
                    f"{e.process['id']} ({e.process['name']})" if e.process else "",
                    "yes" if e.reachable else "no: bind 0.0.0.0 or 127.0.0.1",
                ]
                for e in rows
            ],
            ["PORT", "ADDRESSES", "PROCESS", "FORWARDABLE"],
        )


@app.command()
def preview(
    project: ProjectArg,
    port: Annotated[int, typer.Argument(help="The port in the sandbox, e.g. 3000.")],
    local_port: Annotated[
        int | None, typer.Option("--local-port", "-l", help="Port on this computer (default: the same; 0: any free).")
    ] = None,
    host: Annotated[str, typer.Option(help="Address to listen on here. Keep 127.0.0.1 unless you mean it.")] = (
        "127.0.0.1"
    ),
    session: SessionOpt = None,
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Print each connection.")] = False,
) -> None:
    """Open a port of the project's sandbox on this computer, e.g. a dev server at http://127.0.0.1:3000.

    Runs until you press Ctrl+C. Every connection goes through Virelo with your API key."""
    import asyncio

    from virelo.preview import Forwarder

    if not 1 <= port <= 65535:
        fail("Give a port between 1 and 65535.")
    c = client()
    st = run(lambda: c.coding.check_forward(project, port, session=session))
    if not st.listening:
        info(f"Nothing listens on port {port} in the sandbox yet; connections fail until something does.")
    elif not st.reachable:
        info(f"Port {port} listens on {', '.join(st.addresses)} only: bind the server to 0.0.0.0 or 127.0.0.1.")
    seen: set[str] = set()

    def on_error(msg: str) -> None:
        if msg not in seen or verbose:
            seen.add(msg)
            typer.secho(msg, fg=typer.colors.YELLOW, err=True)

    fwd = Forwarder(
        c.coding.forward_url(project, port, session=session),
        c.api_key,
        on_error=on_error,
        on_connection=(lambda m: info(m)) if verbose else None,
    )

    async def main() -> None:
        try:
            bound = await fwd.start(host, port if local_port is None else local_port)
        except OSError as e:
            fail(f"Could not listen on {host}:{port if local_port is None else local_port} ({e.strerror}). "
                 "Pick another with --local-port.")  # fmt: skip
        shown = f"[{host}]" if ":" in host else host
        typer.echo(f"Forwarding http://{shown}:{bound} -> port {port} in the sandbox. Press Ctrl+C to stop.")
        try:
            await asyncio.Event().wait()
        finally:
            await fwd.close()

    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        info(f"Stopped ({fwd.total} connections).")


# ---------------------------------------------------------------------------- coding teams

TeamArg = Annotated[str, typer.Argument(help="Team id (see `virelo team list PROJECT`).")]
TaskArg = Annotated[str, typer.Argument(help="The task's key (see `virelo team show TEAM`).")]


def _counts(counts: dict[str, int]) -> str:
    return ", ".join(f"{n} {k}" for k, n in sorted(counts.items())) or "no tasks"


def _show_team(t: Team) -> None:
    typer.secho(t.title, bold=True)
    typer.echo(f"id            {t.id}\nproject       {t.project_id}")
    typer.echo(f"branch        {t.branch} (from {t.base_branch}{' at ' + t.base_commit[:12] if t.base_commit else ''})")
    typer.echo(f"status        {t.status}" + (f": {t.error}" if t.error else ""))
    if t.note:
        typer.echo(f"note          {t.note}")
    if t.integration_session_id:
        typer.echo(f"integration   session {t.integration_session_id}")
    if t.models:
        typer.echo("models        " + ", ".join(f"{k}={v}" for k, v in sorted(t.models.items())))
    if t.merge.get("commit"):
        m = t.merge
        typer.echo(f"merged into   {m.get('into')} ({m.get('strategy')}, {str(m.get('commit'))[:12]})")
    for w in t.warnings:
        typer.secho(f"warning       {w}", fg="yellow")
    tasks = t.tasks
    if tasks:
        typer.echo()
        table(
            [
                [
                    x.key + (f" x{x.attempts}" if x.attempts > 1 else ""),
                    x.role,
                    x.status + (f" (round {x.rounds})" if x.rounds else ""),
                    ", ".join(x.depends_on),
                    x.title[:50],
                ]
                for x in tasks
            ],
            ["TASK", "ROLE", "STATUS", "WAITS FOR", "TITLE"],
        )
        for x in tasks:
            if x.error:
                typer.secho(f"{x.key}: {x.error}", fg="red", err=True)
            for cand in x.candidates:
                why = f": {cand['reason']}" if cand.get("reason") else ""
                typer.echo(f"{x.key} attempt {cand.get('n')}: {cand.get('status')}{why}")
    if t.qa:
        verdict = "passed" if t.qa.get("passed") else ("running" if t.qa.get("status") == "running" else "did not pass")
        typer.echo(f"\nQA            {verdict}")
        cmd = t.qa.get("command")
        if isinstance(cmd, dict):
            typer.echo(f"QA command    {cmd.get('command')}: exit {cmd.get('exit_code')}")


def _models(pairs: list[str] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in pairs or []:
        role, sep, value = p.partition("=")
        if not sep or not role.strip() or not value.strip():
            fail(f"--model {p!r}: give ROLE=MODEL, e.g. reviewer=local")
        out[role.strip().lower()] = value.strip()
    return out


def _read_tasks(path: str) -> list[dict[str, Any]]:
    """Tasks from a JSON file (`-` for stdin): a list, or an object with a "tasks" list."""
    text = sys.stdin.read() if path == "-" else Path(path).read_text()
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        fail(f"{path}: not JSON ({e})")
    tasks = data.get("tasks") if isinstance(data, dict) else data
    if not isinstance(tasks, list):
        fail(f'{path}: give a list of tasks, or an object with a "tasks" list.')
    return tasks


def _wait_team(c: Client, team_id: str) -> Team:
    seen: dict[str, str] = {}

    def update(t: Team) -> None:
        if seen.get("") != t.status:
            info(f"team {t.status}")
            seen[""] = t.status
        for x in t.tasks:
            if seen.get(x.key) != x.status:
                info(f"  {x.key}: {x.status}" + (f" ({x.error})" if x.error else ""))
                seen[x.key] = x.status

    return c.coding.wait_team(team_id, timeout=24 * 3600, poll_interval=5, on_update=update)


@team_app.command("new")
def team_new(
    project: ProjectArg,
    title: Annotated[str, typer.Argument(help="A short name for the team's work.")],
    goal: Annotated[
        str | None, typer.Option("--goal", "-g", help="What the team should achieve (or on stdin).")
    ] = None,
    tasks_file: Annotated[
        str | None, typer.Option("--tasks", help="JSON file with the tasks (`-` for stdin); default: planned.")
    ] = None,
    base: Annotated[str | None, typer.Option("--base", help="Branch to start from (default: the checkout's).")] = None,
    parallel: Annotated[int, typer.Option("--parallel", min=1, max=4, help="Agents at work at once.")] = 2,
    review: Annotated[bool, typer.Option(help="Have each task's changes reviewed before merging.")] = True,
    qa_command: Annotated[str, typer.Option("--qa-command", help="A command QA runs, e.g. the tests.")] = "",
    start: Annotated[bool, typer.Option(help="Start at once; --no-start: plan and wait for `team start`.")] = True,
    model: Annotated[
        list[str] | None,
        typer.Option(
            "--model",
            help="ROLE=MODEL, repeatable: a role (backend, frontend, ..., planner, reviewer, integration) and "
            "`local` or an external model id.",
        ),
    ] = None,
    wait: Annotated[bool, typer.Option(help="Follow the team until it stops.")] = False,
    as_json: JsonOpt = False,
) -> None:
    """Start a team on a goal; without --tasks a planner splits the goal into tasks."""
    text = (goal or "").strip()
    if not text and tasks_file != "-" and not sys.stdin.isatty():
        text = sys.stdin.read().strip()
    if not text:
        fail("Give the goal with --goal (or on stdin).")
    tasks = _read_tasks(tasks_file) if tasks_file else None
    models = _models(model)
    c = client()
    t = run(
        lambda: c.coding.create_team(
            project, title, text, tasks=tasks, base_branch=base, max_parallel=parallel, review=review,
            qa_command=qa_command, start=start, models=models or None,
        )
    )  # fmt: skip
    if wait:
        t = run(lambda: _wait_team(c, t.id))
    if as_json:
        print_json(t)
    else:
        info(f"team {t.id} on branch {t.branch} ({t.status})")
        if wait:
            _show_team(t)


@team_app.command("list")
def team_list(project: ProjectArg, limit: int = 50, as_json: JsonOpt = False) -> None:
    """List a project's teams, most recently changed first."""
    rows = run(lambda: client().coding.teams(project, limit=limit))
    if as_json:
        print_json(rows)
        return
    table(
        [[t.id, t.title[:40], t.status, _counts(t.task_counts), (t.updated_at or "")[:19]] for t in rows],
        ["ID", "TITLE", "STATUS", "TASKS", "UPDATED"],
    )


@team_app.command("show")
def team_show(team: TeamArg, as_json: JsonOpt = False) -> None:
    """Show a team, its tasks and its QA result."""
    t = run(lambda: client().coding.team(team))
    print_json(t) if as_json else _show_team(t)


@team_app.command("plan")
def team_plan(
    team: TeamArg,
    tasks_file: Annotated[str, typer.Argument(help="JSON file with the tasks (`-` for stdin).")],
    as_json: JsonOpt = False,
) -> None:
    """Replace the plan of a team that has not started."""
    tasks = _read_tasks(tasks_file)
    t = run(lambda: client().coding.set_team_tasks(team, tasks))
    print_json(t) if as_json else _show_team(t)


@team_app.command("start")
def team_start(team: TeamArg, wait: Annotated[bool, typer.Option(help="Follow it until it stops.")] = False) -> None:
    """Start a planned team, or carry on with one that needs attention."""
    c = client()
    t = run(lambda: c.coding.start_team(team))
    info(f"team {t.id}: {t.status}")
    if wait:
        _show_team(run(lambda: _wait_team(c, team)))


@team_app.command("watch")
def team_watch(team: TeamArg) -> None:
    """Follow a team until it stops working; exit 1 unless it is done."""
    t = run(lambda: _wait_team(client(), team))
    _show_team(t)
    if t.status != "done":
        raise typer.Exit(1)


@team_app.command("cancel")
def team_cancel(team: TeamArg) -> None:
    """Stop the team, its agents and its unfinished tasks (branches and sessions stay)."""
    t = run(lambda: client().coding.cancel_team(team))
    typer.echo(f"Team {t.id}: {t.status}.")


@team_app.command("retry")
def team_retry(
    team: TeamArg,
    task: TaskArg,
    instructions: Annotated[
        str | None, typer.Option("--instructions", "-i", help="Added to the task's instructions.")
    ] = None,
    start: Annotated[bool, typer.Option(help="Carry on with the team at once.")] = True,
) -> None:
    """Run a failed, blocked or cancelled task again, in a new session."""
    t = run(lambda: client().coding.retry_task(team, task, instructions=instructions, start=start))
    typer.echo(f"Task {task} will run again; team {t.status}.")


@team_app.command("approve")
def team_approve(
    team: TeamArg, task: TaskArg, start: Annotated[bool, typer.Option(help="Carry on with the team at once.")] = True
) -> None:
    """Approve a failed task's changes yourself: the team merges them as they are."""
    t = run(lambda: client().coding.approve_task(team, task, start=start))
    typer.echo(f"Task {task} approved; team {t.status}.")


@team_app.command("qa")
def team_qa(team: TeamArg) -> None:
    """Run QA again once every task is merged."""
    t = run(lambda: client().coding.rerun_team_qa(team))
    typer.echo(f"QA runs again; team {t.status}.")


@team_app.command("models")
def team_models(
    team: TeamArg,
    model: Annotated[list[str], typer.Argument(help="ROLE=MODEL pairs (`local`, `default` or a model id).")],
) -> None:
    """Choose the models of a team's roles while it is not at work."""
    t = run(lambda: client().coding.set_team_models(team, _models(model)))
    typer.echo("models: " + (", ".join(f"{k}={v}" for k, v in sorted(t.models.items())) or "the workspace default"))


@team_app.command("merge")
def team_merge(
    team: TeamArg,
    into: Annotated[str | None, typer.Option("--into", help="Your branch (default: the team's base branch).")] = None,
    squash: Annotated[bool, typer.Option("--squash", help="One commit with all the changes.")] = False,
    message: Annotated[str | None, typer.Option("--message", "-m", help="The commit message.")] = None,
    force: Annotated[bool, typer.Option("--force", help="Merge a team that is not done.")] = False,
) -> None:
    """Merge the team's branch into your branch. A conflict changes nothing."""
    t = run(
        lambda: client().coding.merge_team(
            team, into=into, strategy="squash" if squash else "merge", message=message, force=force
        )
    )
    typer.echo(f"Merged into {t.merge.get('into')}: {str(t.merge.get('commit'))[:12]}")


@team_app.command("delete")
def team_delete(team: TeamArg) -> None:
    """Delete a team that is not at work (its sessions and branches stay)."""
    run(lambda: client().coding.delete_team(team))
    typer.echo("Deleted.")


# ---------------------------------------------------------------------------- across projects


@app.command()
def sessions(
    project: Annotated[str | None, typer.Option("--project", "-p", help="Only this project's sessions.")] = None,
    workspace: WsOpt = None,
    status_: Annotated[str, typer.Option("--status", help="active, archived or all")] = "active",
    limit: int = 50,
    as_json: JsonOpt = False,
) -> None:
    """List coding sessions across the workspace's projects, most recently active first."""
    c = client()
    projs = run(lambda: c.coding.projects(workspace))
    if project:
        projs = [p for p in projs if project in (p.id, p.name)]
        if not projs:
            fail(f"No project '{project}' in the workspace.")
    names = {p.id: p.name for p in projs}
    rows = []
    for p in projs:
        rows += run(lambda p=p: c.coding.sessions(p.id, status=status_, limit=limit))
    rows.sort(key=lambda s: s.updated_at or "", reverse=True)
    rows = rows[:limit]
    if as_json:
        print_json(rows)
        return

    def state(s: Any) -> str:
        r = s.latest_run
        return s.status if s.status != "active" or r is None else f"active, {r.status}"

    table(
        [[s.id, names.get(s.project_id, "")[:20], s.title[:36], s.branch, state(s), (s.updated_at or "")[:19]]
         for s in rows],
        ["ID", "PROJECT", "TITLE", "BRANCH", "STATE", "UPDATED"],
    )  # fmt: skip


@app.command()
def resume(
    session: SessionArg,
    message: Annotated[
        list[str] | None, typer.Argument(help="Instruction (default: continue where it left off).")
    ] = None,
    watch: Annotated[bool, typer.Option(help="Stream the agent's answer.")] = True,
    thinking: ThinkingOpt = False,
    tools: ToolsOpt = True,
) -> None:
    """Continue a coding session: start its agent's next turn (the same as `virelo session resume`)."""
    session_resume(session, message, watch, thinking, tools)


CANCEL_KINDS = ("session", "team", "job", "run")


@app.command()
def cancel(
    item: Annotated[str, typer.Argument(help="The id of a coding session, team, job or chat turn (run).")],
    kind: Annotated[
        str | None, typer.Option("--kind", help="session, team, job or run (default: found from the id).")
    ] = None,
) -> None:
    """Stop work in progress: a coding session's turn, a coding team, a background job or a chat turn.

    Files and results stay as they are."""
    if kind and kind not in CANCEL_KINDS:
        fail(f"--kind is one of {', '.join(CANCEL_KINDS)}.")
    c = client()
    for k in [kind] if kind else CANCEL_KINDS:
        try:
            if k == "session":
                c.coding.session(item)
                stopped = c.coding.cancel(item)
                typer.echo("Stopped the session's turn." if stopped else "The session had no turn running.")
            elif k == "team":
                t = c.coding.cancel_team(item)
                typer.echo(f"Team {t.title}: {t.status}.")
            elif k == "job":
                c.jobs.get(item)
                c.jobs.cancel(item)
                typer.echo("Cancelled the job.")
            else:
                c.runs.get(item)
                c.runs.cancel(item)
                typer.echo("Stopped the turn.")
            return
        except (NotFoundError, ValidationError):  # not this kind (or not an id at all)
            continue
        except VireloError as e:
            fail(str(e))
    fail(f"No {kind or 'session, team, job or turn'} with id {item} that you can see.")


@app.command("config-path", hidden=True)
def show_config_path() -> None:
    typer.echo(str(config_path()))


if __name__ == "__main__":  # pragma: no cover
    app()
