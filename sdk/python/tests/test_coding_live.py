# SPDX-License-Identifier: AGPL-3.0-or-later
"""Coding sessions through the SDK and `virelo session` / `virelo env`, against a real server.

Skipped unless VIRELO_LIVE_BASE_URL, VIRELO_LIVE_API_KEY and VIRELO_LIVE_CODE_PROJECT (a ready coding project
the key's user can change) are set; infrastructure/tests/sdk-live.sh sets all three for a throwaway account.
The agent turn needs the language model (VIRELO_LIVE_CHAT=0 skips it). Everything it creates is removed.
"""

from __future__ import annotations

import json
import os

import pytest
from typer.testing import CliRunner

import virelo
from virelo import cli

BASE = os.environ.get("VIRELO_LIVE_BASE_URL")
KEY = os.environ.get("VIRELO_LIVE_API_KEY")
PROJECT = os.environ.get("VIRELO_LIVE_CODE_PROJECT", "")
CHAT = os.environ.get("VIRELO_LIVE_CHAT", "1") != "0"
pytestmark = pytest.mark.skipif(
    not (BASE and KEY and PROJECT), reason="set VIRELO_LIVE_BASE_URL, VIRELO_LIVE_API_KEY and VIRELO_LIVE_CODE_PROJECT"
)
runner = CliRunner()


def cmd(*args: str, input: str | None = None, ok: bool = True):
    cli.STATE.client = None
    r = runner.invoke(cli.app, ["--base-url", BASE or "", "--api-key", KEY or "", *args], input=input)
    if ok:
        assert r.exit_code == 0, f"virelo {' '.join(args)}: {r.output}"
    return r


@pytest.fixture(scope="module")
def v():
    with virelo.Client(BASE, KEY) as c:
        yield c


def test_sessions_from_the_cli(v):
    assert PROJECT in {p.id for p in v.coding.projects(v.coding.project(PROJECT).workspace_id)}
    created = json.loads(cmd("session", "new", PROJECT, "SDK live session", "--json").stdout)
    sid = created["id"]
    try:
        assert created["branch"].startswith("virelo/sdk-live-session-") and created["status"] == "active"
        assert sid in cmd("session", "list", PROJECT).stdout
        assert "SDK live session" in cmd("session", "show", sid).stdout
        assert cmd("session", "diff", sid, "--stat").stderr.startswith("No changes.")

        first = cmd("session", "checkpoint", sid, "-m", "empty").stdout.split()[0]
        assert v.coding.checkpoints(sid)[0].id == first

        if CHAT:
            r = cmd(
                "session",
                "send",
                sid,
                "Create a file named hello.txt that contains exactly `virelo-cli-ok` and nothing else. "
                "Do not create, change or run anything else, and do not commit.",
            )
            assert "turn " in r.stderr
            ch = v.coding.changes(sid)
            assert {"status": "A", "path": "hello.txt"} in ch["files"], ch
            assert "+virelo-cli-ok" in cmd("session", "diff", sid).stdout
            watched = cmd("session", "watch", sid)  # a finished turn: its saved answer
            assert watched.stdout.strip()
            # automatic checkpoints around the turn, then back to the empty state and forward again
            cps = v.coding.checkpoints(sid)
            assert any(c.message.startswith("After") for c in cps), [c.message for c in cps]
            out = cmd("session", "restore", sid, first).stdout
            assert v.coding.changes(sid)["files"] == []
            undo = out.rsplit(" ", 1)[-1].strip()
            cmd("session", "restore", sid, undo)
            assert {"status": "A", "path": "hello.txt"} in v.coding.changes(sid)["files"]

        fork = cmd("session", "fork", sid, "--title", "SDK live fork").stdout.split()[0]
        try:
            assert v.coding.session(fork).forked_from == sid
        finally:
            cmd("session", "delete", fork, "--yes")

        assert cmd("session", "archive", sid).stdout.strip() == "Archived."
        assert v.coding.session(sid).status == "archived"
        assert sid in cmd("session", "list", PROJECT, "--status", "archived").stdout
        assert cmd("session", "unarchive", sid).stdout.strip() == "Active again."
        r = cmd("session", "stop", sid)
        assert r.stdout.strip() == "Nothing was running."
    finally:
        cmd("session", "delete", sid, "--yes", ok=False)
    with pytest.raises(virelo.NotFoundError):
        v.coding.session(sid)


def test_env_from_the_cli(v):
    try:
        cmd("env", "set", PROJECT, "SDK_LIVE_TOKEN", input="live-secret-value\n")
        cmd("env", "set", PROJECT, "SDK_LIVE_DEBUG", "1", "--plain")
        listed = {e.name: e.secret for e in v.coding.env(PROJECT)}
        assert listed["SDK_LIVE_TOKEN"] is True and listed["SDK_LIVE_DEBUG"] is False
        assert "live-secret-value" not in cmd("env", "list", PROJECT, "--json").stdout
        bad = cmd("env", "set", PROJECT, "PATH", "x", ok=False)
        assert bad.exit_code == 1
    finally:
        for name in ("SDK_LIVE_TOKEN", "SDK_LIVE_DEBUG"):
            cmd("env", "unset", PROJECT, name, ok=False)
    assert not {"SDK_LIVE_TOKEN", "SDK_LIVE_DEBUG"} & {e.name for e in v.coding.env(PROJECT)}


def test_preview_forwards_a_dev_server(v):
    """A background dev server in the sandbox, reached from here through `virelo.preview.Forwarder`."""
    import asyncio
    import time

    from virelo.preview import Forwarder

    started = json.loads(
        cmd("process", "start", PROJECT, "--name", "sdk-live-web", "--json", "--",
            "python3", "-m", "http.server", "8791", "--bind", "127.0.0.1").stdout
    )  # fmt: skip
    pid = started["id"]
    try:
        deadline = time.time() + 60
        while time.time() < deadline and 8791 not in {p.port for p in v.coding.ports(PROJECT)}:
            time.sleep(1)
        assert "8791" in cmd("ports", PROJECT).stdout
        assert pid in cmd("process", "list", PROJECT).stdout
        assert v.coding.check_forward(PROJECT, 8791).listening

        async def fetch() -> bytes:
            errors: list[str] = []
            fwd = Forwarder(v.coding.forward_url(PROJECT, 8791), KEY, on_error=errors.append)
            local = await fwd.start("127.0.0.1", 0)
            try:
                reader, writer = await asyncio.open_connection("127.0.0.1", local)
                writer.write(b"GET / HTTP/1.0\r\nHost: localhost\r\n\r\n")
                await writer.drain()
                data = await asyncio.wait_for(reader.read(), 60)
                writer.close()
                assert errors == [], errors
                return data
            finally:
                await fwd.close()

        data = asyncio.run(fetch())
        assert data.startswith(b"HTTP/1.0 200") and b"Directory listing" in data, data[:300]
        assert '"GET / HTTP/1.0" 200' in cmd("process", "logs", PROJECT, pid).stdout
    finally:
        cmd("process", "stop", PROJECT, pid)
    assert not next(p for p in v.coding.processes(PROJECT) if p.id == pid).running
