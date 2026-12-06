# SPDX-License-Identifier: AGPL-3.0-or-later
"""`virelo` command line: chat, upload, search and jobs from a terminal.

Configure once with `virelo configure` (stored in ~/.config/virelo/config.json, mode 0600), or pass
--base-url/--api-key, or set VIRELO_BASE_URL / VIRELO_API_KEY.
"""

from __future__ import annotations

import json
import sys
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Annotated, Any

import typer

from virelo._core import VireloError, config_path, load_config, normalise_base_url, save_config
from virelo.client import Client

app = typer.Typer(no_args_is_help=True, add_completion=False, help="Virelo from the command line.")
jobs_app = typer.Typer(no_args_is_help=True, help="Background jobs.")
app.add_typer(jobs_app, name="jobs")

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


# ---------------------------------------------------------------------------- setup


@app.command()
def configure(
    base_url: Annotated[str | None, typer.Option("--base-url", help="e.g. https://virelo.example.org")] = None,
    api_key: Annotated[str | None, typer.Option("--api-key", help="Create one in Settings → API keys.")] = None,
    workspace: Annotated[str | None, typer.Option("--workspace", "-w", help="Default workspace id.")] = None,
    verify: Annotated[bool, typer.Option(help="Check the key against the server before saving.")] = True,
) -> None:
    """Save the server URL and API key for later commands."""
    cfg = load_config()
    url = base_url or STATE.base_url or typer.prompt("Virelo URL", default=cfg.get("base_url") or None)
    key = api_key or STATE.api_key or typer.prompt("API key (vk_...)", hide_input=True)
    try:
        url = normalise_base_url(url)
    except VireloError as e:
        fail(str(e))
    if not key.startswith("vk_"):
        fail("API keys start with vk_. Create one under Settings → API keys.")
    values = {**cfg, "base_url": url, "api_key": key}
    if workspace:
        values["workspace_id"] = workspace
    if verify:
        with Client(url, key, workspace_id=workspace) as c:
            me = run(c.me)
        typer.echo(f"Signed in as {me.user.email} ({len(me.workspaces)} workspace(s)).")
    path = save_config(values)
    typer.echo(f"Saved to {path}")


@app.command()
def connect(
    base_url: Annotated[str | None, typer.Argument(help="Your Virelo URL, e.g. https://virelo.example.org")] = None,
    key: Annotated[str | None, typer.Option("--key", help="A models key (vk_...); asked for when omitted.")] = None,
    status: Annotated[bool, typer.Option("--status", help="Show the saved connection and test it.")] = False,
    forget: Annotated[bool, typer.Option("--forget", help="Remove the saved key.")] = False,
    print_key: Annotated[
        bool, typer.Option("--print-key", help="Print the saved key (for tools that ask a command for it).")
    ] = False,
) -> None:
    """Connect editors and coding agents on this computer to Virelo's models (`virelo acp`, docs/ACP.md).

    Create a "Models only" key under Settings → API keys first. It is kept in the system keychain where there
    is one, otherwise in the CLI config file (readable by you only)."""
    from virelo import credentials

    saved_url, saved_key = credentials.load(None)
    if print_key:
        if not saved_key:
            fail("Not connected. Run `virelo connect https://your-virelo`.")
        typer.echo(saved_key)
        return
    if status or forget:
        if not saved_url or not saved_key:
            fail("Not connected. Run `virelo connect https://your-virelo`.")
        assert saved_url and saved_key
        if forget:
            credentials.forget(saved_url)
            typer.echo(f"Removed the key for {saved_url}.")
            return
        models = _gateway_models(saved_url, saved_key)
        typer.echo(f"Connected to {saved_url}: {len(models)} model(s): {', '.join(models)}")
        return
    url = base_url or typer.prompt("Virelo URL", default=saved_url or None)
    try:
        url = normalise_base_url(url)
    except VireloError as e:
        fail(str(e))
    if not key:
        typer.echo(f'Create a "Models only" key at {url}/settings#api-keys, then paste it here.')
        key = typer.prompt("Key (vk_...)", hide_input=True)
    key = key.strip()
    if not key.startswith("vk_"):
        fail("Keys start with vk_.")
    models = _gateway_models(url, key)
    where = credentials.store(url, key)
    typer.echo(f"Connected to {url}: {len(models)} model(s) available ({', '.join(models)}).")
    typer.echo("Key saved in the system keychain." if where == "keychain" else f"Key saved in {where} (no keychain).")
    typer.echo("Editors that speak ACP can now start the agent with: virelo acp")


def _gateway_models(url: str, key: str) -> list[str]:
    import httpx

    try:
        r = httpx.get(f"{url}/v1/models", headers={"Authorization": f"Bearer {key}"}, timeout=20)
    except httpx.HTTPError as e:
        fail(f"Could not reach {url}: {e}")
    if r.status_code == 401:
        fail("The server refused the key (revoked, expired or mistyped).")
    if r.status_code >= 400:
        fail(f"The server answered {r.status_code}: {r.text[:200]}")
    return [m["id"] for m in r.json().get("data", [])]


def _context_length(url: str, key: str, model: str) -> int | None:
    """The alias's context window as the server reports it, or None (best effort: setup works without it)."""
    import httpx

    try:
        r = httpx.get(f"{url}/v1/models", headers={"Authorization": f"Bearer {key}"}, timeout=20)
        for m in r.json().get("data", []) if r.status_code == 200 else []:
            n = (m.get("virelo") or {}).get("context_length")
            if m.get("id") == model and isinstance(n, int) and n > 0:
                return n
    except (httpx.HTTPError, ValueError, AttributeError):
        pass
    return None


@app.command()
def setup(
    tool: Annotated[
        str, typer.Argument(help="claude-code, codex, opencode, kilo, continue, cline, qwen-code, aider or openhands.")
    ],
    model: Annotated[str, typer.Option("--model", "-m", help="Model alias for the tool.")] = "virelo-coder",
    fast_model: Annotated[
        str, typer.Option("--fast-model", help="Alias for the tool's quick background tasks, where it has them.")
    ] = "virelo-coder-fast",
    dry_run: Annotated[bool, typer.Option("--print", help="Show what would be written; change nothing.")] = False,
    env_only: Annotated[
        bool, typer.Option("--env", help='Print only the shell lines (for: eval "$(virelo setup TOOL --env)").')
    ] = False,
) -> None:
    """Configure a coding tool on this computer to use Virelo's models (docs/CODING_TOOLS.md).

    Run `virelo connect` first. Files that exist are backed up before they change, and only Virelo's parts of
    them are added or replaced. The key stays in the keychain: tools ask `virelo connect --print-key` for it."""
    from virelo import credentials
    from virelo import setup_tools as S

    url, key = credentials.load(STATE.base_url)
    if not url or not key:
        fail("Not connected. Run `virelo connect https://your-virelo` first.")
    assert url
    try:
        base = normalise_base_url(url)
        extra = {}
        if tool == "codex":  # Codex is told the model's context window, for its own context management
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
        typer.echo('\nIn the shell that starts it (or: eval "$(virelo setup ' + tool + ' --env)"):')
        typer.echo(S.shell_lines(p), nl=False)
    for note in p.notes:
        typer.echo(note)
    typer.echo(f"Start it with: {p.run}")


@app.command()
def acp(
    model: Annotated[str, typer.Option("--model", "-m", help="Model alias the agent uses.")] = "virelo-coder",
) -> None:
    """Run the coding agent for editors that speak the Agent Client Protocol (Zed, JetBrains, Neovim, Emacs).

    The editor starts this command and talks to it over stdin/stdout; see docs/ACP.md for each editor's
    settings. Run `virelo connect` once first."""
    from virelo import credentials
    from virelo.acp import serve

    url, key = credentials.load(STATE.base_url)
    serve(url and normalise_base_url(url), STATE.api_key or key, model)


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
    """List your workspaces."""
    ws = run(client().workspaces.list)
    if as_json:
        print_json(ws)
    else:
        table([[w.id, w.name, w.role] for w in ws], ["ID", "NAME", "ROLE"])


# ---------------------------------------------------------------------------- chat


def _chat_once(c: Client, message: str, ws: str | None, conv: str | None, thinking: bool, tools: bool) -> str:
    stream = c.chat.stream(message, conversation_id=conv, workspace_id=ws)
    wrote_text = False
    for ev in stream:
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


@app.command("config-path", hidden=True)
def show_config_path() -> None:
    typer.echo(str(config_path()))


if __name__ == "__main__":  # pragma: no cover
    app()
