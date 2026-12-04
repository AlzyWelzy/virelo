# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit tests for the in-sandbox file helper. Run: python -m pytest -q services/sandbox-image/tests"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

VFS = Path(__file__).resolve().parents[1] / "vfs.py"
TEMPLATES = Path(__file__).resolve().parents[1] / "templates"


@pytest.fixture
def root(tmp_path):
    r = tmp_path / "ws"
    r.mkdir()
    return r


def vfs(root: Path, *args: str, stdin: bytes | None = None) -> tuple[int, dict]:
    env = {**os.environ, "VFS_ROOT": str(root), "VFS_TEMPLATES": str(TEMPLATES)}
    p = subprocess.run(
        [sys.executable, "-I", str(VFS), *args],
        input=stdin,
        capture_output=True,
        env=env,
        cwd=root,
        check=False,
    )
    return p.returncode, json.loads(p.stdout.decode() or "{}")


def test_write_read_roundtrip(root):
    data = "print('héllo')\n".encode()
    code, out = vfs(root, "write", "--path", "src/app.py", "--size", str(len(data)), stdin=data)
    assert code == 0 and out["created"] and out["sha256"] == hashlib.sha256(data).hexdigest()
    code, out = vfs(root, "read", "--path", "./src//app.py")
    assert code == 0 and out["content"] == data.decode() and not out["binary"]
    # Optimistic concurrency: a stale hash is refused.
    code, out = vfs(
        root, "write", "--path", "src/app.py", "--size", "1", "--expect-sha256", "0" * 64, stdin=b"x"
    )
    assert code == 2 and out["code"] == "conflict"


@pytest.mark.parametrize(
    "path", ["../x", "/../../etc/passwd", "a/../../x", ".git/config", ".git/hooks/pre-commit"]
)
def test_paths_outside_or_into_git_are_refused(root, path):
    (root / ".git").mkdir()
    code, out = vfs(root, "write", "--path", path, "--size", "1", stdin=b"x")
    assert code == 2 and out["code"] in ("bad_path", "forbidden")


def test_symlink_escape_refused(root, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret").write_text("s")
    os.symlink(outside, root / "link")
    assert vfs(root, "read", "--path", "link/secret")[1]["code"] == "bad_path"
    assert vfs(root, "write", "--path", "link/new", "--size", "1", stdin=b"x")[1]["code"] == "bad_path"
    # Writing through the link (replacing its target) is refused, and so is removing a file behind it.
    assert vfs(root, "write", "--path", "link", "--size", "1", stdin=b"x")[1]["code"] == "bad_path"
    assert vfs(root, "rm", "--path", "link/secret")[1]["code"] == "bad_path"
    # Removing the link itself is allowed and leaves its target alone.
    code, out = vfs(root, "rm", "--path", "link")
    assert code == 0 and out["deleted"], out
    assert not os.path.lexists(root / "link") and (outside / "secret").read_text() == "s"


def test_tree_collapses_heavy_dirs(root):
    (root / "node_modules" / "x").mkdir(parents=True)
    (root / "src").mkdir()
    (root / "src" / "a.txt").write_text("a")
    _code, out = vfs(root, "tree", "--depth", "3")
    paths = {e["path"]: e for e in out["entries"]}
    assert paths["node_modules"].get("collapsed") and "node_modules/x" not in paths
    assert paths["src/a.txt"]["size"] == 1


def test_binary_detection(root):
    (root / "b.bin").write_bytes(b"\x00\x01\x02")
    assert vfs(root, "read", "--path", "b.bin")[1]["binary"] is True


def test_rm_mkdir_mv(root):
    vfs(root, "mkdir", "--path", "d/e")
    (root / "d" / "e" / "f").write_text("f")
    assert vfs(root, "rm", "--path", "d")[1]["code"] == "not_empty"
    assert vfs(root, "mv", "--src", "d/e/f", "--dst", "g/f")[0] == 0
    assert (root / "g" / "f").read_text() == "f"
    assert vfs(root, "rm", "--path", "d", "--recursive")[0] == 0 and not (root / "d").exists()


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_apply_patch_with_git(root):
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    (root / "a.txt").write_text("one\ntwo\n")
    patch = b"--- a/a.txt\n+++ b/a.txt\n@@ -1,2 +1,2 @@\n one\n-two\n+three\n"
    code, out = vfs(root, "apply-patch", "--size", str(len(patch)), stdin=patch)
    assert code == 0 and out["ok"], out
    assert (root / "a.txt").read_text() == "one\nthree\n"
    code, out = vfs(root, "apply-patch", "--size", str(len(patch)), stdin=patch)
    assert out["ok"] is False  # no longer applies


def test_template(root):
    _code, out = vfs(root, "templates")
    assert {"python", "node", "static-web"} <= set(out["templates"])
    assert vfs(root, "template", "--name", "python")[0] == 0
    assert (root / "app" / "__init__.py").exists()
    assert vfs(root, "template", "--name", "node")[1]["code"] == "not_empty"
    assert vfs(root, "template", "--name", "../etc")[1]["code"] == "not_found"
