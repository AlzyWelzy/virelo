# SPDX-License-Identifier: AGPL-3.0-or-later
"""File helper that the Virelo API runs *inside* a project sandbox (python3 -I vfs.py <command> ...).

Every command prints one JSON object on stdout. Errors print {"error": "...", "code": "..."} and exit 2.
Paths are relative to the project root (/workspace). They are normalised, may not leave the root (also not
through symbolic links), and the repository metadata directory (.git) cannot be modified through this helper.

This is a convenience and correctness layer, not the security boundary: the sandbox (gVisor, no network,
read-only root, one project mounted) is. Output is treated as untrusted by the caller.

Uploads arrive on stdin with an explicit byte count (--size), so the caller never has to half-close the
stream.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import posixpath
import shutil
import stat
import subprocess
import sys
import tempfile

ROOT = os.environ.get("VFS_ROOT", "/workspace")
TEMPLATES = os.environ.get("VFS_TEMPLATES", "/usr/local/share/virelo/templates")
COLLAPSED = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".next",
    ".cache",
    "dist",
    "build",
    "target",
}
MAX_TREE = 5000
MAX_READ = 2 * 1024 * 1024
MAX_WRITE = 8 * 1024 * 1024
# sandboxd keeps at most 1 MiB of a command's output (SANDBOX_MAX_OUTPUT_BYTES) and cuts the middle out of
# anything longer, which would leave the caller with half a JSON line. Every answer stays below this.
OUT_BUDGET = 900 * 1024


class Fail(Exception):
    def __init__(self, message: str, code: str = "error") -> None:
        super().__init__(message)
        self.code = code


# json.dumps(ensure_ascii=False) leaves these as they are; str.splitlines() (and JavaScript) break lines there.
_LINE_BREAKS = str.maketrans({"\x85": "\\u0085", "\u2028": "\\u2028", "\u2029": "\\u2029"})


def _encode(obj: object) -> bytes:
    # File names that are not valid UTF-8 (a Latin-1 name from an unzip) come back from the OS with lone
    # surrogates; those characters are shown as "?" instead of breaking the whole answer.
    return json.dumps(obj, ensure_ascii=False).translate(_LINE_BREAKS).encode("utf-8", "replace")


def out(obj: object) -> None:
    sys.stdout.buffer.write(_encode(obj) + b"\n")
    sys.stdout.flush()


def rel_path(p: str, *, allow_root: bool = True) -> str:
    """Normalise a user path to a root-relative POSIX path ('' is the root)."""
    if "\x00" in p:
        raise Fail("Path contains a NUL byte.", "bad_path")
    p = p.replace("\\", "/").strip()
    if p.startswith(ROOT + "/") or p == ROOT:
        p = p[len(ROOT) :]
    p = p.lstrip("/")
    norm = posixpath.normpath(p) if p else ""
    if norm == ".":
        norm = ""
    if norm == ".." or norm.startswith("../"):
        raise Fail("Path is outside the project.", "bad_path")
    if not norm and not allow_root:
        raise Fail("A file path is required.", "bad_path")
    if len(norm) > 1024:
        raise Fail("Path is too long.", "bad_path")
    return norm


def _inside(real: str) -> bool:
    root = os.path.realpath(ROOT)
    return real == root or real.startswith(root + os.sep)


def _in_git_dir(real: str) -> bool:
    git = os.path.join(os.path.realpath(ROOT), ".git")
    return real == git or real.startswith(git + os.sep)


def abs_path(rel: str, *, for_write: bool = False, link_itself: bool = False) -> str:
    full = os.path.join(ROOT, rel) if rel else ROOT
    if for_write:
        if rel.split("/", 1)[0] == ".git":
            raise Fail("The .git directory can't be changed this way; use the git tools.", "forbidden")
        parent = os.path.dirname(full)
        # The parent may not exist yet (mkdirs); check the deepest existing ancestor.
        probe = parent
        while not os.path.exists(probe) and probe != ROOT:
            probe = os.path.dirname(probe)
        if not _inside(os.path.realpath(probe)):
            raise Fail("Path is outside the project.", "bad_path")
        # Removing a link only touches the link, never its target, so it is allowed wherever the link points.
        if os.path.islink(full) and not link_itself and not _inside(os.path.realpath(full)):
            raise Fail("Path is a link to outside the project.", "bad_path")
        # Not into .git through a link either (`h -> .git`, then `h/config`): a changed git config (for
        # example core.fsmonitor) runs commands the next time anyone, even a viewer, looks at git status.
        if _in_git_dir(os.path.realpath(probe)) or (
            not link_itself and _in_git_dir(os.path.realpath(full))
        ):
            raise Fail("The .git directory can't be changed this way; use the git tools.", "forbidden")
        return full
    if not _inside(os.path.realpath(full)):
        raise Fail("Path is outside the project.", "bad_path")
    return full


def sha256_file(path: str, limit: int = 64 * 1024 * 1024) -> str | None:
    h = hashlib.sha256()
    n = 0
    with open(path, "rb") as f:
        while chunk := f.read(1024 * 1024):
            n += len(chunk)
            if n > limit:
                return None
            h.update(chunk)
    return h.hexdigest()


def read_stdin_exact(size: int) -> bytes:
    if size < 0 or size > MAX_WRITE:
        raise Fail(f"Content is larger than {MAX_WRITE // (1024 * 1024)} MB.", "too_large")
    buf = bytearray()
    stream = sys.stdin.buffer
    while len(buf) < size:
        chunk = stream.read(size - len(buf))
        if not chunk:
            raise Fail("Content ended early.", "short_read")
        buf += chunk
    return bytes(buf)


# ---------------------------------------------------------------------------- commands


def cmd_tree(a: argparse.Namespace) -> None:
    base_rel = rel_path(a.path)
    base = abs_path(base_rel)
    if not os.path.isdir(base):
        raise Fail("Not a directory.", "not_found")
    entries: list[dict] = []
    truncated = False
    budget = OUT_BUDGET - 1024
    # Breadth-first so a truncated listing still shows the top of the tree.
    queue: list[tuple[str, int]] = [(base_rel, 0)]
    while queue:
        cur, depth = queue.pop(0)
        full = os.path.join(ROOT, cur) if cur else ROOT
        try:
            with os.scandir(full) as it:
                items = sorted(it, key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()))
        except OSError:
            continue
        for e in items:
            rp = f"{cur}/{e.name}" if cur else e.name
            if len(entries) >= a.max:
                truncated = True
                break
            try:
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISLNK(st.st_mode):
                kind = "symlink"
            elif stat.S_ISDIR(st.st_mode):
                kind = "dir"
            elif stat.S_ISREG(st.st_mode):
                kind = "file"
            else:
                continue
            item = {"path": rp, "type": kind, "size": st.st_size if kind == "file" else 0}
            if kind == "dir" and e.name in COLLAPSED:
                item["collapsed"] = True
            budget -= len(_encode(item)) + 2
            if budget < 0:
                truncated = True
                break
            entries.append(item)
            if kind == "dir" and e.name not in COLLAPSED and depth + 1 < a.depth:
                queue.append((rp, depth + 1))
        if truncated:
            break
    out({"path": base_rel, "entries": entries, "truncated": truncated})


def cmd_read(a: argparse.Namespace) -> None:
    rel = rel_path(a.path, allow_root=False)
    full = abs_path(rel)
    if not os.path.exists(full):
        raise Fail("File not found.", "not_found")
    if not os.path.isfile(full):
        raise Fail("Not a regular file.", "not_file")
    size = os.path.getsize(full)
    limit = max(0, min(a.max_bytes, MAX_READ))
    with open(full, "rb") as f:
        data = f.read(limit)
    binary = b"\x00" in data[:8192]
    text = None
    if not binary:
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as e:
            # A cut in the middle of a multi-byte character is not binary content.
            if size > limit and e.start >= len(data) - 4:
                text = data[: e.start].decode("utf-8", errors="replace")
            else:
                binary = True
    truncated = size > limit
    if text is not None:
        # JSON escaping can make text much longer than its bytes (control characters take 6 bytes each).
        room = OUT_BUDGET - 1024 - 2 * len(rel.encode("utf-8", "replace"))
        while text and len(_encode(text)) > room:
            text = text[: max(0, int(len(text) * room / len(_encode(text)) * 0.95))]
            truncated = True
    out(
        {
            "path": rel,
            "size": size,
            "binary": binary,
            "truncated": truncated,
            "content": None if binary else text,
            "sha256": sha256_file(full),
        }
    )


def cmd_write(a: argparse.Namespace) -> None:
    rel = rel_path(a.path, allow_root=False)
    full = abs_path(rel, for_write=True)
    data = read_stdin_exact(a.size)
    exists = os.path.exists(full)
    if exists and not os.path.isfile(full):
        raise Fail("A directory or special file already has that name.", "not_file")
    if a.create_only and exists:
        raise Fail("A file with that name already exists.", "exists")
    if a.expect_sha256:
        current = sha256_file(full) if exists else ""
        if current != a.expect_sha256:
            raise Fail("The file changed since it was opened. Reload it and try again.", "conflict")
    parent = os.path.dirname(full)
    os.makedirs(parent, exist_ok=True)
    mode = stat.S_IMODE(os.stat(full).st_mode) if exists else 0o644
    fd, tmp = tempfile.mkstemp(prefix=".vfs-", dir=parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, mode)
        os.replace(tmp, full)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    out({"path": rel, "size": len(data), "sha256": hashlib.sha256(data).hexdigest(), "created": not exists})


def cmd_rm(a: argparse.Namespace) -> None:
    rel = rel_path(a.path, allow_root=False)
    full = abs_path(rel, for_write=True, link_itself=True)
    if not os.path.lexists(full):
        raise Fail("Not found.", "not_found")
    if os.path.isdir(full) and not os.path.islink(full):
        if not a.recursive and os.listdir(full):
            raise Fail("The folder is not empty.", "not_empty")
        shutil.rmtree(full)
    else:
        os.unlink(full)
    out({"path": rel, "deleted": True})


def cmd_mkdir(a: argparse.Namespace) -> None:
    rel = rel_path(a.path, allow_root=False)
    full = abs_path(rel, for_write=True)
    os.makedirs(full, exist_ok=True)
    out({"path": rel, "created": True})


def cmd_mv(a: argparse.Namespace) -> None:
    src = rel_path(a.src, allow_root=False)
    dst = rel_path(a.dst, allow_root=False)
    fsrc, fdst = abs_path(src, for_write=True), abs_path(dst, for_write=True)
    if not os.path.lexists(fsrc):
        raise Fail("Not found.", "not_found")
    if os.path.lexists(fdst):
        raise Fail("Something already exists at the destination.", "exists")
    os.makedirs(os.path.dirname(fdst), exist_ok=True)
    os.rename(fsrc, fdst)
    out({"from": src, "to": dst})


def cmd_stat(a: argparse.Namespace) -> None:
    rel = rel_path(a.path)
    full = abs_path(rel)
    if not os.path.lexists(full):
        out({"path": rel, "exists": False})
        return
    st = os.lstat(full)
    kind = "dir" if stat.S_ISDIR(st.st_mode) else "symlink" if stat.S_ISLNK(st.st_mode) else "file"
    out({"path": rel, "exists": True, "type": kind, "size": st.st_size})


def cmd_search(a: argparse.Namespace) -> None:
    rel = rel_path(a.path)
    abs_path(rel)
    if not a.query:
        raise Fail("Empty search.", "bad_query")
    target = rel or "."
    argv = [
        "rg",
        "--json",
        "--max-count",
        "20",
        "--max-filesize",
        "1M",
        "--max-columns",
        "400",
        "--glob",
        "!.git",
    ]
    if not a.regex:
        argv.append("--fixed-strings")
    if a.ignore_case:
        argv.append("--ignore-case")
    for g in a.glob or []:
        argv += ["--glob", g]
    argv += ["-e", a.query, "--", target]
    try:
        proc = subprocess.Popen(argv, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    except FileNotFoundError as e:
        raise Fail("ripgrep is not installed in this sandbox.", "unavailable") from e
    results: list[dict] = []
    truncated = False
    assert proc.stdout is not None
    for line in proc.stdout:
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("type") != "match":
            continue
        d = ev["data"]
        path = d["path"].get("text", "")
        path = path.removeprefix("./")
        text = (d.get("lines", {}).get("text") or "").rstrip("\n")
        results.append({"path": path, "line": d.get("line_number"), "text": text[:400]})
        if len(results) >= a.max:
            truncated = True
            proc.kill()
            break
    _, err = proc.communicate()
    if proc.returncode not in (0, 1, -9) and not results:
        raise Fail((err or "search failed").strip()[:500], "bad_query")
    out({"query": a.query, "results": results, "truncated": truncated})


def _prefixed(data: bytes) -> bool:
    """True when every file name in the patch's ---/+++ lines (other than /dev/null) starts with a/ or b/."""
    names = []
    for line in data.decode("utf-8", "replace").splitlines():
        if line.startswith(("--- ", "+++ ")):
            name = line[4:].split("\t")[0].strip()
            if name != "/dev/null":
                names.append(name)
    return bool(names) and all(n.startswith(("a/", "b/")) for n in names)


def cmd_apply_patch(a: argparse.Namespace) -> None:
    data = read_stdin_exact(a.size)
    if not data.strip():
        raise Fail("The patch is empty.", "bad_patch")
    with tempfile.NamedTemporaryFile("wb", suffix=".patch", delete=False) as f:
        f.write(data if data.endswith(b"\n") else data + b"\n")
        tmp = f.name
    try:
        git = os.path.exists(os.path.join(ROOT, ".git"))  # a directory, or a file in a linked worktree
        # With a/ and b/ prefixes, only -p1 is right: -p0 would create "b/app/x.py" when -p1 fails for another
        # reason (such as a "new file" that already exists).
        levels = ("-p1",) if _prefixed(data) else ("-p1", "-p0")
        attempts: list[list[str]] = []
        if git:
            for p in levels:
                attempts.append(["git", "apply", "--recount", "--whitespace=nowarn", p, tmp])
        else:
            for p in levels:
                attempts.append(["patch", p, "--forward", "--batch", "--no-backup-if-mismatch", "-i", tmp])
        errors: list[str] = []
        for argv in attempts:
            check = (
                [*argv[:2], "--check", *argv[2:]] if argv[0] == "git" else [*argv[:1], "--dry-run", *argv[1:]]
            )
            r = subprocess.run(check, cwd=ROOT, capture_output=True, text=True, timeout=60, check=False)
            if r.returncode != 0:
                errors.append((r.stderr or r.stdout).strip())
                continue
            if a.check:
                out({"ok": True, "applied": False, "output": (r.stdout or "").strip()[:4000]})
                return
            r = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True, timeout=60, check=False)
            if r.returncode == 0:
                stat_out = ""
                if git:
                    s = subprocess.run(
                        ["git", "apply", "--numstat", argv[-2], tmp],
                        cwd=ROOT,
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    stat_out = s.stdout.strip()
                out({"ok": True, "applied": True, "output": ((r.stdout or "") + stat_out).strip()[:4000]})
                return
            errors.append((r.stderr or r.stdout).strip())
        out({"ok": False, "applied": False, "output": "\n".join(e for e in errors if e)[:4000]})
    finally:
        os.unlink(tmp)


def cmd_template(a: argparse.Namespace) -> None:
    name = a.name
    if not name or "/" in name or name.startswith("."):
        raise Fail("Unknown template.", "not_found")
    src = os.path.join(TEMPLATES, name)
    if not os.path.isdir(src):
        raise Fail("Unknown template.", "not_found")
    existing = [n for n in os.listdir(ROOT) if n != ".git"]
    if existing:
        raise Fail("The project is not empty.", "not_empty")
    shutil.copytree(src, ROOT, dirs_exist_ok=True)
    out({"template": name, "ok": True})


def cmd_templates(_: argparse.Namespace) -> None:
    names = sorted(n for n in os.listdir(TEMPLATES) if os.path.isdir(os.path.join(TEMPLATES, n)))
    out({"templates": names})


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="vfs")
    sub = p.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("tree")
    t.add_argument("--path", default="")
    t.add_argument("--depth", type=int, default=3)
    t.add_argument("--max", type=int, default=MAX_TREE)
    r = sub.add_parser("read")
    r.add_argument("--path", required=True)
    r.add_argument("--max-bytes", type=int, default=MAX_READ)
    w = sub.add_parser("write")
    w.add_argument("--path", required=True)
    w.add_argument("--size", type=int, required=True)
    w.add_argument("--expect-sha256", default="")
    w.add_argument("--create-only", action="store_true")
    d = sub.add_parser("rm")
    d.add_argument("--path", required=True)
    d.add_argument("--recursive", action="store_true")
    m = sub.add_parser("mkdir")
    m.add_argument("--path", required=True)
    mv = sub.add_parser("mv")
    mv.add_argument("--src", required=True)
    mv.add_argument("--dst", required=True)
    st = sub.add_parser("stat")
    st.add_argument("--path", default="")
    s = sub.add_parser("search")
    s.add_argument("--query", required=True)
    s.add_argument("--path", default="")
    s.add_argument("--regex", action="store_true")
    s.add_argument("--ignore-case", action="store_true")
    s.add_argument("--glob", action="append")
    s.add_argument("--max", type=int, default=100)
    ap = sub.add_parser("apply-patch")
    ap.add_argument("--size", type=int, required=True)
    ap.add_argument("--check", action="store_true")
    tp = sub.add_parser("template")
    tp.add_argument("--name", required=True)
    sub.add_parser("templates")
    return p


COMMANDS = {
    "tree": cmd_tree,
    "read": cmd_read,
    "write": cmd_write,
    "rm": cmd_rm,
    "mkdir": cmd_mkdir,
    "mv": cmd_mv,
    "stat": cmd_stat,
    "search": cmd_search,
    "apply-patch": cmd_apply_patch,
    "template": cmd_template,
    "templates": cmd_templates,
}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        COMMANDS[args.cmd](args)
    except Fail as e:
        out({"error": str(e), "code": e.code})
        return 2
    except PermissionError:
        out({"error": "Permission denied.", "code": "forbidden"})
        return 2
    except OSError as e:
        out({"error": e.strerror or str(e), "code": "os_error"})
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
