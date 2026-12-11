# SPDX-License-Identifier: AGPL-3.0-or-later
"""Background processes and port relay, run by Virelo *inside* a project sandbox (python3 -I procs.py ...).

    procs.py start --cwd DIR [--name NAME] -- COMMAND   start COMMAND (bash -lc) in the background
    procs.py list [--root DIR]                          the processes, newest first
    procs.py log ID [--tail BYTES]                      the end of a process's output
    procs.py stop ID                                    stop a process and everything it started
    procs.py ports                                      TCP ports something listens on in the sandbox
    procs.py relay PORT                                 pipe stdin/stdout to 127.0.0.1:PORT (previews)

Every command but `relay` prints one JSON object; errors print {"error", "code"} and exit 2. `relay` is a raw
byte pipe; it reports a refused connection on stderr and exits 3.

A started process is detached (its own session), so it outlives the command that started it, until it ends, is
stopped, or the sandbox stops. A small supervisor stays with it: it writes the output to a log that is rotated
at LOG_MAX bytes (the previous part is kept), and records the exit code. State lives in PROCS_DIR, inside the
project's .git directory, so it never shows up among the project's files.

This is a convenience layer, not the security boundary: the sandbox is. Output is treated as untrusted.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import selectors
import signal
import socket
import subprocess
import sys
import time

ROOT = os.environ.get("PROCS_ROOT", "/workspace")
PROCS_DIR = os.environ.get("PROCS_DIR", f"{ROOT}/.git/virelo/procs")
LOG_MAX = int(os.environ.get("PROCS_LOG_MAX", str(2 * 1024 * 1024)))
MAX_RUNNING = 10
KEEP_FINISHED = 20
MAX_TAIL = 512 * 1024
ID_RE = re.compile(r"^[0-9a-f]{12}$")
_LINE_BREAKS = str.maketrans({"\x85": "\\u0085", "\u2028": "\\u2028", "\u2029": "\\u2029"})


class Fail(Exception):
    def __init__(self, message: str, code: str = "error") -> None:
        super().__init__(message)
        self.code = code


def emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False).translate(_LINE_BREAKS) + "\n")


def _read(path: str, default: str = "") -> str:
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return default


def _alive(pid: int) -> bool:
    """True if pid exists and is not a zombie."""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    stat = _read(f"/proc/{pid}/stat")
    return not (stat and stat.rpartition(")")[2].split()[:1] == ["Z"])


def _starttime(pid: int) -> str:
    """When the process started (clock ticks since the sandbox booted): with the pid, it names one process, even
    after the sandbox restarted and the pid was given to another."""
    fields = _read(f"/proc/{pid}/stat").rpartition(")")[2].split()
    return fields[19] if len(fields) > 19 else ""


def _supervisor(d: str) -> int:
    """The supervisor's pid if it is still the process that was recorded, else 0."""
    parts = _read(os.path.join(d, "supervisor")).split()
    if not parts or not parts[0].isdigit():
        return 0
    pid = int(parts[0])
    if not _alive(pid):
        return 0
    if len(parts) > 1 and _starttime(pid) != parts[1]:
        return 0  # the sandbox restarted since: that pid is someone else now
    return pid


def _group_alive(pgid: int) -> bool:
    if pgid <= 0:
        return False
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _dir(pid: str) -> str:
    if not ID_RE.match(pid or ""):
        raise Fail("Unknown process.", "not_found")
    d = os.path.join(PROCS_DIR, pid)
    if not os.path.isdir(d):
        raise Fail("Unknown process.", "not_found")
    return d


def _info(d: str) -> dict | None:
    try:
        meta = json.loads(_read(os.path.join(d, "meta.json")) or "null")
    except ValueError:
        return None
    if not isinstance(meta, dict):
        return None
    exit_raw = _read(os.path.join(d, "exit")).strip()
    running = not exit_raw and _supervisor(d) > 0
    exit_code: int | None = None
    if exit_raw.lstrip("-").isdigit():
        exit_code = int(exit_raw)
    size = 0
    for name in ("log", "log.1"):
        try:
            size += os.path.getsize(os.path.join(d, name))
        except OSError:
            pass
    ended = None
    if not running:
        try:
            ended = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(os.path.getmtime(os.path.join(d, "exit"))))
        except OSError:
            ended = None
    return {
        **meta,
        "running": running,
        "exit_code": exit_code,
        "stopped": exit_raw == "stopped" or meta.get("stopped", False),
        "ended_at": ended,
        "log_bytes": size,
    }


def _all() -> list[dict]:
    try:
        names = os.listdir(PROCS_DIR)
    except OSError:
        return []
    out = []
    for n in names:
        if ID_RE.match(n):
            info = _info(os.path.join(PROCS_DIR, n))
            if info:
                out.append(info)
    out.sort(key=lambda p: p.get("started_at", ""), reverse=True)
    return out


def _prune() -> None:
    finished = [p for p in _all() if not p["running"]]
    for p in finished[KEEP_FINISHED:]:
        d = os.path.join(PROCS_DIR, p["id"])
        for name in ("meta.json", "exit", "supervisor", "pgid", "log", "log.1"):
            try:
                os.unlink(os.path.join(d, name))
            except OSError:
                pass
        try:
            os.rmdir(d)
        except OSError:
            pass


def _inside(path: str) -> str:
    p = os.path.realpath(path)
    if p != ROOT and not p.startswith(ROOT + "/"):
        raise Fail("The working directory must be inside the project.", "bad_path")
    if not os.path.isdir(p):
        raise Fail("The working directory does not exist.", "not_found")
    return p


# ---------------------------------------------------------------------------- start


def _supervise(d: str, command: str, cwd: str) -> None:
    """Run in the detached grandchild: start the command, copy its output to the log, record its exit."""
    devnull = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1, 2):
        os.dup2(devnull, fd)
    log_path = os.path.join(d, "log")
    try:
        child = subprocess.Popen(
            ["bash", "-lc", command],
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,  # its own process group, so stop() reaches everything it starts
        )
    except OSError as e:
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(f"Could not start: {e}\n")
        _write(os.path.join(d, "exit"), "127")
        return
    _write(os.path.join(d, "pgid"), str(child.pid))
    log = open(log_path, "ab", buffering=0)
    written = os.path.getsize(log_path)
    assert child.stdout is not None
    while True:
        chunk = child.stdout.read1(65536) if hasattr(child.stdout, "read1") else child.stdout.read(65536)
        if not chunk:
            break
        # A read can be up to 64 KB: split it at the limit so no part grows past LOG_MAX.
        while chunk:
            if written >= LOG_MAX:
                log.close()
                os.replace(log_path, log_path + ".1")
                log = open(log_path, "ab", buffering=0)
                written = 0
            piece, chunk = chunk[: LOG_MAX - written], chunk[LOG_MAX - written :]
            log.write(piece)
            written += len(piece)
    code = child.wait()
    log.close()
    exit_path = os.path.join(d, "exit")
    if not os.path.exists(exit_path):  # stop() writes "stopped" itself
        _write(exit_path, str(code if code >= 0 else 128 - code))


def _write(path: str, text: str) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def start(args: argparse.Namespace) -> dict:
    command = " ".join(args.command).strip()
    if not command:
        raise Fail("No command given.", "bad_request")
    if len(command) > 8192 or "\x00" in command:
        raise Fail("The command is too long.", "bad_request")
    name = (args.name or command)[:200]
    cwd = _inside(args.cwd)
    if sum(1 for p in _all() if p["running"]) >= MAX_RUNNING:
        raise Fail(f"{MAX_RUNNING} processes are already running in this project. Stop one first.", "too_many")
    _prune()
    os.makedirs(PROCS_DIR, mode=0o700, exist_ok=True)
    pid = secrets.token_hex(6)
    d = os.path.join(PROCS_DIR, pid)
    os.mkdir(d, 0o700)
    meta = {
        "id": pid,
        "name": name,
        "command": command,
        "cwd": cwd,
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    _write(os.path.join(d, "meta.json"), json.dumps(meta))
    r, w = os.pipe()
    first = os.fork()
    if first == 0:  # child: new session, then fork the supervisor and leave
        os.close(r)
        os.setsid()
        second = os.fork()
        if second == 0:
            os.close(w)
            me = os.getpid()
            _write(os.path.join(d, "supervisor"), f"{me} {_starttime(me)}")
            try:
                _supervise(d, command, cwd)
            finally:
                os._exit(0)
        os.write(w, str(second).encode())
        os._exit(0)
    os.close(w)
    os.waitpid(first, 0)
    sup = os.read(r, 32).decode() or "0"
    os.close(r)
    for _ in range(50):  # until the command has its process group (or failed to start)
        if os.path.exists(os.path.join(d, "pgid")) or os.path.exists(os.path.join(d, "exit")):
            break
        time.sleep(0.02)
    info = _info(d) or meta
    info["supervisor_pid"] = int(sup)
    return {"process": info}


# ---------------------------------------------------------------------------- list, log, stop


def list_(args: argparse.Namespace) -> dict:
    procs = _all()
    if args.root:
        root = os.path.realpath(args.root)
        procs = [p for p in procs if p.get("cwd") == root or str(p.get("cwd", "")).startswith(root + "/")]
        if root == ROOT:  # the project's checkout: not the sessions' worktrees under .git
            procs = [p for p in procs if not str(p.get("cwd", "")).startswith(ROOT + "/.git/")]
    return {"processes": procs}


def log(args: argparse.Namespace) -> dict:
    d = _dir(args.id)
    want = max(1, min(int(args.tail), MAX_TAIL))
    data = b""
    for name in ("log", "log.1"):  # newest part first
        try:
            with open(os.path.join(d, name), "rb") as f:
                f.seek(0, os.SEEK_END)
                size = f.tell()
                f.seek(max(0, size - (want - len(data))))
                data = f.read() + data
        except OSError:
            continue
        if len(data) >= want:
            break
    info = _info(d) or {}
    total = info.get("log_bytes", len(data))
    return {"log": data.decode("utf-8", "replace"), "truncated": total > len(data), "process": info}


def stop(args: argparse.Namespace) -> dict:
    d = _dir(args.id)
    info = _info(d) or {}
    if not info.get("running"):
        return {"stopped": False, "process": info}
    pgid = int(_read(os.path.join(d, "pgid")).strip() or 0)
    _write(os.path.join(d, "exit"), "stopped")
    for sig, wait in ((signal.SIGTERM, 5.0), (signal.SIGKILL, 2.0)):
        try:
            os.killpg(pgid, sig)
        except (ProcessLookupError, PermissionError):
            break
        end = time.monotonic() + wait
        while time.monotonic() < end and _group_alive(pgid):
            time.sleep(0.05)
        if not _group_alive(pgid):
            break
    sup = _supervisor(d)
    end = time.monotonic() + 3
    while time.monotonic() < end and sup and _alive(sup):
        time.sleep(0.05)
    return {"stopped": True, "process": _info(d) or info}


# ---------------------------------------------------------------------------- ports and relay


def _listening() -> dict[int, dict]:
    ports: dict[int, dict] = {}
    for fname, v6 in (("/proc/net/tcp", False), ("/proc/net/tcp6", True)):
        for line in _read(fname).splitlines()[1:]:
            parts = line.split()
            if len(parts) < 10 or parts[3] != "0A":  # 0A: LISTEN
                continue
            addr_hex, _, port_hex = parts[1].partition(":")
            port = int(port_hex, 16)
            if v6:
                addr = "::" if set(addr_hex) == {"0"} else ("::1" if addr_hex.endswith("01000000") else "ipv6")
            else:
                b = bytes.fromhex(addr_hex)[::-1]
                addr = ".".join(str(x) for x in b)
            entry = ports.setdefault(port, {"port": port, "addresses": [], "inodes": set()})
            if addr not in entry["addresses"]:
                entry["addresses"].append(addr)
            entry["inodes"].add(parts[9])
    return ports


def _owners(inodes: set[str]) -> dict[str, int]:
    """socket inode -> process group, for the sandbox's own processes."""
    out: dict[str, int] = {}
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        return out
    for p in pids:
        try:
            fds = os.listdir(f"/proc/{p}/fd")
        except OSError:
            continue
        for fd in fds:
            try:
                target = os.readlink(f"/proc/{p}/fd/{fd}")
            except OSError:
                continue
            if target.startswith("socket:[") and target[8:-1] in inodes:
                stat = _read(f"/proc/{p}/stat")
                fields = stat.rpartition(")")[2].split()
                if len(fields) > 2 and fields[2].isdigit():
                    out[target[8:-1]] = int(fields[2])
    return out


def ports(args: argparse.Namespace) -> dict:
    found = _listening()
    inodes = {i for e in found.values() for i in e["inodes"]}
    owner_of = _owners(inodes) if inodes else {}
    by_pgid = {}
    for p in _all():
        if p["running"]:
            pg = _read(os.path.join(PROCS_DIR, p["id"], "pgid")).strip()
            if pg.isdigit():
                by_pgid[int(pg)] = p
    out = []
    for port in sorted(found):
        e = found[port]
        proc = next((by_pgid.get(owner_of[i]) for i in e["inodes"] if owner_of.get(i) in by_pgid), None)
        out.append(
            {
                "port": port,
                "addresses": e["addresses"],
                "process": {"id": proc["id"], "name": proc["name"], "cwd": proc["cwd"]} if proc else None,
            }
        )
    return {"ports": out}


def relay(port: int) -> int:
    """Pipe stdin to 127.0.0.1:port (or [::1]:port) and its replies to stdout until either side ends."""
    sock = None
    for family, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
        try:
            s = socket.socket(family, socket.SOCK_STREAM)
            s.settimeout(5)
            s.connect((host, port))
            sock = s
            break
        except OSError:
            continue
    if sock is None:
        sys.stderr.write(f"Nothing is listening on port {port} in the sandbox.\n")
        sys.stderr.flush()
        return 3
    sock.setblocking(False)
    stdin, stdout = sys.stdin.buffer.raw, sys.stdout.buffer.raw
    os.set_blocking(stdin.fileno(), False)
    sel = selectors.DefaultSelector()
    sel.register(stdin.fileno(), selectors.EVENT_READ, "in")
    sel.register(sock, selectors.EVENT_READ, "sock")
    in_open = True
    while True:
        for key, _ in sel.select():
            if key.data == "in":
                try:
                    data = os.read(stdin.fileno(), 65536)
                except BlockingIOError:
                    continue
                if not data:  # the client went away: let the server finish, then stop
                    sel.unregister(stdin.fileno())
                    in_open = False
                    try:
                        sock.shutdown(socket.SHUT_WR)
                    except OSError:
                        return 0
                    continue
                view = memoryview(data)
                while view:
                    try:
                        n = sock.send(view)
                        view = view[n:]
                    except BlockingIOError:
                        time.sleep(0.005)
                    except OSError:
                        return 0
            else:
                try:
                    data = sock.recv(65536)
                except BlockingIOError:
                    continue
                except OSError:
                    data = b""
                if not data:
                    return 0
                view = memoryview(data)
                while view:
                    try:
                        n = os.write(stdout.fileno(), view)
                        view = view[n:]
                    except BlockingIOError:
                        time.sleep(0.005)
                    except OSError:
                        return 0
        if not in_open and not sel.get_map():
            return 0


# ---------------------------------------------------------------------------- main


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="procs.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("start")
    p.add_argument("--cwd", required=True)
    p.add_argument("--name")
    p.add_argument("command", nargs=argparse.REMAINDER)
    p = sub.add_parser("list")
    p.add_argument("--root")
    p = sub.add_parser("log")
    p.add_argument("id")
    p.add_argument("--tail", type=int, default=64 * 1024)
    p = sub.add_parser("stop")
    p.add_argument("id")
    sub.add_parser("ports")
    p = sub.add_parser("relay")
    p.add_argument("port", type=int)
    args = ap.parse_args(argv)
    if args.cmd == "relay":
        if not 1 <= args.port <= 65535:
            sys.stderr.write("Invalid port.\n")
            return 3
        return relay(args.port)
    if args.cmd == "start" and args.command[:1] == ["--"]:
        args.command = args.command[1:]
    try:
        out = {"start": start, "list": list_, "log": log, "stop": stop, "ports": ports}[args.cmd](args)
    except Fail as e:
        emit({"error": str(e), "code": e.code})
        return 2
    emit(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
