# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the background process helper and port relay (procs.py), run as the API runs it: a subprocess.

Linux only (it reads /proc), like the sandbox it runs in.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

HELPER = Path(__file__).resolve().parents[1] / "procs.py"
pytestmark = pytest.mark.skipif(not Path("/proc/net/tcp").exists(), reason="needs Linux /proc")


@pytest.fixture
def root(tmp_path: Path) -> Path:
    r = tmp_path.resolve() / "workspace"
    (r / ".git").mkdir(parents=True)
    yield r
    # stop whatever a failed test left running
    for p in procs(r, "list")["processes"]:
        if p["running"]:
            procs(r, "stop", p["id"])


def procs(root: Path, *args: str, env: dict | None = None, ok: bool = True) -> dict:
    r = subprocess.run(
        [sys.executable, "-I", str(HELPER), *args],
        env={"PATH": os.environ["PATH"], "PROCS_ROOT": str(root), **(env or {})},
        capture_output=True,
        text=True,
        timeout=60,
    )
    out = json.loads(r.stdout.strip().splitlines()[-1])
    assert (r.returncode == 0) is ok, (r.returncode, r.stdout, r.stderr)
    return out


def until(fn, what: str, secs: float = 15):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.1)
    raise AssertionError(f"timed out waiting for {what}")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_start_log_stop(root: Path):
    t0 = time.monotonic()
    p = procs(root, "start", "--cwd", str(root), "--name", "sleeper", "--", "echo hello; echo err >&2; sleep 60")[
        "process"
    ]
    assert time.monotonic() - t0 < 5, "start must return while the process keeps running"
    assert p["running"] and p["name"] == "sleeper" and p["cwd"] == str(root)
    assert until(lambda: "err" in procs(root, "log", p["id"])["log"], "output")
    log = procs(root, "log", p["id"])["log"]
    assert "hello" in log and "err" in log  # stderr goes to the same log
    [listed] = procs(root, "list")["processes"]
    assert listed["id"] == p["id"] and listed["running"] and listed["exit_code"] is None
    pgid = int((root / ".git/virelo/procs" / p["id"] / "pgid").read_text())
    res = procs(root, "stop", p["id"])
    assert res["stopped"] and not res["process"]["running"] and res["process"]["stopped"]
    with pytest.raises(ProcessLookupError):
        os.killpg(pgid, 0)  # the whole group is gone, the sleep included
    assert procs(root, "stop", p["id"])["stopped"] is False  # already stopped


def test_exit_code_and_refusals(root: Path):
    p = procs(root, "start", "--cwd", str(root), "--", "exit 3")["process"]
    done = until(
        lambda: next(x for x in procs(root, "list")["processes"] if x["id"] == p["id"])["exit_code"] is not None, "exit"
    )
    assert done
    [x] = procs(root, "list")["processes"]
    assert x["exit_code"] == 3 and not x["running"] and not x["stopped"] and x["ended_at"]
    bad = procs(root, "start", "--cwd", "/etc", "--", "true", ok=False)
    assert bad["code"] == "bad_path"
    assert procs(root, "start", "--cwd", str(root), "--", ok=False)["code"] == "bad_request"
    assert procs(root, "log", "../../etc", ok=False)["code"] == "not_found"
    assert procs(root, "stop", "000000000000", ok=False)["code"] == "not_found"


def test_limit_on_running(root: Path):
    ids = [procs(root, "start", "--cwd", str(root), "--", "sleep 60")["process"]["id"] for _ in range(10)]
    assert procs(root, "start", "--cwd", str(root), "--", "sleep 60", ok=False)["code"] == "too_many"
    for i in ids:
        procs(root, "stop", i)
    assert procs(root, "start", "--cwd", str(root), "--", "true")["process"]


def test_log_rotation_and_tail(root: Path):
    env = {"PROCS_LOG_MAX": "4000"}
    p = procs(root, "start", "--cwd", str(root), "--", "for i in $(seq 1 2000); do echo line-$i; done", env=env)[
        "process"
    ]
    until(lambda: procs(root, "list")["processes"][0]["exit_code"] is not None, "the loop to finish")
    info = procs(root, "list")["processes"][0]
    assert info["log_bytes"] <= 8000  # the current part and the previous one
    out = procs(root, "log", p["id"], "--tail", "100")
    assert out["truncated"] and out["log"].rstrip().endswith("line-2000") and len(out["log"]) <= 100
    whole = procs(root, "log", p["id"], "--tail", "100000")
    assert "line-2000" in whole["log"] and "line-1\n" not in whole["log"]  # the oldest part was dropped


def test_list_by_root(root: Path):
    wt = root / ".git/virelo/worktrees/abc"
    wt.mkdir(parents=True)
    a = procs(root, "start", "--cwd", str(root), "--", "sleep 30")["process"]["id"]
    b = procs(root, "start", "--cwd", str(wt), "--", "sleep 30")["process"]["id"]
    assert [p["id"] for p in procs(root, "list", "--root", str(root))["processes"]] == [a]
    assert [p["id"] for p in procs(root, "list", "--root", str(wt))["processes"]] == [b]
    assert {p["id"] for p in procs(root, "list")["processes"]} == {a, b}


def test_ports_and_relay(root: Path):
    port = free_port()
    p = procs(
        root, "start", "--cwd", str(root), "--name", "web", "--", f"exec python3 -m http.server {port} --bind 127.0.0.1"
    )["process"]
    (root / "hello.txt").write_text("hello from the sandbox\n")
    entry = until(lambda: next((x for x in procs(root, "ports")["ports"] if x["port"] == port), None), "the port")
    assert entry["addresses"] == ["127.0.0.1"]
    assert entry["process"] and entry["process"]["id"] == p["id"] and entry["process"]["name"] == "web"

    r = subprocess.run(
        [sys.executable, "-I", str(HELPER), "relay", str(port)],
        input=b"GET /hello.txt HTTP/1.0\r\nHost: x\r\n\r\n",
        capture_output=True,
        timeout=30,
        env={"PATH": os.environ["PATH"], "PROCS_ROOT": str(root)},
    )
    assert r.returncode == 0, r.stderr
    assert r.stdout.startswith(b"HTTP/1.0 200") and b"hello from the sandbox" in r.stdout

    # Interleaved: a keep-alive connection carrying two requests, read as they are answered.
    relay = subprocess.Popen(
        [sys.executable, "-I", str(HELPER), "relay", str(port)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env={"PATH": os.environ["PATH"], "PROCS_ROOT": str(root)},
    )
    assert relay.stdin and relay.stdout
    relay.stdin.write(b"GET /hello.txt HTTP/1.1\r\nHost: x\r\n\r\n")
    relay.stdin.flush()
    first = relay.stdout.read1(65536)
    assert first.startswith(b"HTTP/1.0 200")  # http.server answers 1.0 and closes
    relay.stdin.close()
    assert relay.wait(10) == 0

    closed = free_port()
    r = subprocess.run(
        [sys.executable, "-I", str(HELPER), "relay", str(closed)],
        input=b"x",
        capture_output=True,
        timeout=30,
        env={"PATH": os.environ["PATH"], "PROCS_ROOT": str(root)},
    )
    assert r.returncode == 3 and b"Nothing is listening" in r.stderr and r.stdout == b""
    procs(root, "stop", p["id"])
    until(lambda: all(x["port"] != port for x in procs(root, "ports")["ports"]), "the port to close")


def test_restart_does_not_revive_a_process(root: Path):
    """After the sandbox restarted, a recorded supervisor pid may belong to another process: not 'running'."""
    p = procs(root, "start", "--cwd", str(root), "--", "sleep 300")["process"]
    procs(root, "stop", p["id"])
    d = root / ".git" / "virelo" / "procs" / p["id"]
    (d / "exit").unlink()  # as if the sandbox had stopped while it ran
    (d / "supervisor").write_text(f"{os.getpid()} 1")  # a live pid with another start time
    info = next(x for x in procs(root, "list")["processes"] if x["id"] == p["id"])
    assert info["running"] is False
    assert procs(root, "stop", p["id"])["stopped"] is False  # nothing is signalled


def test_one_large_write_is_split_at_the_limit(root: Path):
    # A single read can bring in up to 64 KB: no log part may grow past PROCS_LOG_MAX because of it.
    env = {"PROCS_LOG_MAX": "4000"}
    procs(root, "start", "--cwd", str(root), "--", "python3 -c \"import sys; sys.stdout.write('x' * 20000)\"", env=env)
    until(lambda: procs(root, "list")["processes"][0]["exit_code"] is not None, "the write to finish")
    assert procs(root, "list")["processes"][0]["log_bytes"] == 8000  # two full parts of 4000
