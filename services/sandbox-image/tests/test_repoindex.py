# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the in-sandbox code index helper.

Needs the pinned parsers: pip install --require-hashes -r services/sandbox-image/repoindex-requirements.txt
(into the running Python, or into a folder named by REPOINDEX_PYLIB). Run: python -m pytest -q services/sandbox-image/tests
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

HELPER = Path(__file__).resolve().parents[1] / "repoindex.py"


def write(root: Path, files: dict[str, str | bytes]) -> None:
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            p.write_bytes(content)
        else:
            p.write_text(content)


def git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=t@example.org", "-c", "user.name=t", *args],
        cwd=root,
        check=True,
        capture_output=True,
    )


def ri(root: Path, *args: str, ok: bool = True) -> dict:
    env = {**os.environ, "VFS_ROOT": str(root)}
    env.pop("REPOINDEX_DB", None)
    p = subprocess.run(
        check=False,
        args=[sys.executable, "-I", str(HELPER), *args],
        env=env,
        capture_output=True,
        timeout=120,
    )
    assert p.stderr == b"", p.stderr.decode()
    data = json.loads(p.stdout.decode().strip().splitlines()[-1])
    assert (p.returncode == 0) == ok, data
    return data


def defs(data: dict) -> list[tuple]:
    return [(d["name"], d["kind"], d["path"], d["line"], d["parent"]) for d in data["definitions"]]


PY = {
    "pkg/__init__.py": "",
    "pkg/util.py": (
        "def clamp(x, lo=0, hi=100):\n"
        "    if x < lo:\n"
        "        return lo\n"
        "    if x > hi:\n"
        "        return hi\n"
        "    return x\n"
    ),
    "pkg/inventory.py": (
        "from .util import clamp\n\n\n"
        "class Inventory:\n"
        "    def total(self, items):\n"
        "        return clamp(sum(i['price'] * i['qty'] for i in items))\n"
    ),
    "pkg/copy.py": (
        "# a copy under another name\n"
        "def limit(x, lo=0, hi=100):\n"
        "    if x < lo:\n"
        "        return lo  # low\n"
        "    if x > hi:\n"
        "        return hi\n"
        "    return x\n"
    ),
    "app.py": "import pkg.inventory\nfrom pkg import util\n\nprint(pkg.inventory.Inventory().total([]))\n",
    "tests/test_inventory.py": "from pkg.inventory import Inventory\n\n\ndef test_total():\n    assert Inventory().total([]) == 0\n",
    "tests/test_util.py": "def test_nothing():\n    pass\n",
}


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    root.mkdir()
    write(root, PY)
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "init")
    return root


def test_python_definitions_references_and_imports(repo: Path):
    st = ri(repo, "update")
    assert st["index"]["complete"] and st["index"]["files"] == 7 and st["languages"] == {"python": 7}
    assert defs(ri(repo, "symbol", "--name=total")) == [
        ("total", "method", "pkg/inventory.py", 5, "Inventory")
    ]
    # An exact name first; only when nothing has it, the same name in another case.
    assert defs(ri(repo, "symbol", "--name=INVENTORY"))[0][:3] == ("Inventory", "class", "pkg/inventory.py")
    refs = ri(repo, "refs", "--name=clamp")
    assert [(r["path"], r["line"]) for r in refs["references"]] == [
        ("pkg/inventory.py", 1),
        ("pkg/inventory.py", 6),
    ]
    assert refs["references"][1]["text"].startswith("return clamp(") and refs["files"] == 1
    deps = ri(repo, "deps", "--path=pkg/inventory.py")
    assert deps["imports"] == [{"module": ".util", "line": 1, "files": ["pkg/util.py"]}]
    assert [d["path"] for d in deps["imported_by"]] == ["app.py", "tests/test_inventory.py"]
    app = ri(repo, "deps", "--path=app.py")["imports"]
    assert app == [
        {"module": "pkg.inventory", "line": 1, "files": ["pkg/inventory.py"]},
        {"module": "pkg", "line": 2, "files": ["pkg/__init__.py", "pkg/util.py"]},
    ]


def test_tests_affected_and_incremental_update(repo: Path):
    ri(repo, "update")
    tests = ri(repo, "tests", "--path=pkg/util.py")["tests"]
    assert tests == [
        {"path": "tests/test_inventory.py", "reason": "depends on it through pkg/inventory.py"},
        {"path": "tests/test_util.py", "reason": "named after pkg/util.py"},
    ]
    (repo / "pkg/util.py").write_text(PY["pkg/util.py"] + "\n\ndef extra():\n    return 1\n")
    (repo / "pkg/new.py").write_text("from .util import extra\n")
    res = ri(repo, "affected")
    assert res["index"]["parsed"] == 2  # only the changed and the new file are read again
    assert res["changed"] == ["pkg/new.py", "pkg/util.py"]
    paths = {a["path"]: a for a in res["affected"]}
    assert set(paths) == {"pkg/inventory.py", "app.py", "tests/test_inventory.py"}
    assert paths["tests/test_inventory.py"]["via"] == "pkg/inventory.py"
    assert {t["path"] for t in res["tests"]} == {"tests/test_inventory.py", "tests/test_util.py"}
    assert ri(repo, "affected", "--path=app.py")["affected"] == []
    (repo / "pkg/new.py").unlink()
    st = ri(repo, "update")["index"]
    assert st["removed"] == 1 and st["parsed"] == 0
    os.utime(repo / "app.py")  # touched, not changed: not parsed again
    assert ri(repo, "update")["index"]["parsed"] == 0


def test_duplicates_search_and_map(repo: Path):
    dupes = ri(repo, "dupes", "--min-lines=4")
    assert [[(m["name"], m["path"]) for m in g["members"]] for g in dupes["functions"]] == [
        [("limit", "pkg/copy.py"), ("clamp", "pkg/util.py")]
    ]  # comments and the function's own name do not matter
    found = ri(repo, "search", "--query=inventory total")["results"]
    assert found[0]["name"] == "total" and found[0]["parent"] == "Inventory"
    m = ri(repo, "map", "--max-chars=2000")
    assert m["map"].startswith("pkg/util.py:") or m["map"].startswith("pkg/inventory.py:")
    assert "  class Inventory:\n    def total(self, items):" in m["map"]
    assert "pkg/__init__.py" not in m["map"]  # nothing defined there
    focused = ri(repo, "map", "--focus=app.py", "--max-chars=2000")["map"]
    assert focused.startswith("app.py:")
    small = ri(repo, "map", "--max-chars=500")
    assert small["truncated"] and len(small["map"]) <= 520
    assert ri(repo, "map", "--path=tests")["map"].startswith("tests/")


def test_ignored_secret_binary_and_large_files(repo: Path):
    write(
        repo,
        {
            ".gitignore": "build/\n",
            "build/gen.py": "def generated(): pass\n",
            ".vireloignore": "vendor/\n*.min.js\n",
            "vendor/lib.py": "def vendored(): pass\n",
            "static/app.min.js": "function minified(){}\n",
            "secrets.py": "API = 'x'\ndef hidden(): pass\n",
            "keys.py": "KEY = '''-----BEGIN RSA PRIVATE KEY-----\nabc\n'''\ndef also_hidden(): pass\n",
            "blob.py": b"\x00\x01binary",
            "huge.py": "def big(): pass\n" + "#" * (1024 * 1024),
        },
    )
    st = ri(repo, "update")
    assert st["skipped"] == {"binary": 1, "secret": 2, "too_large": 1}
    for name in ("generated", "vendored", "minified", "hidden", "also_hidden", "big"):
        assert ri(repo, "symbol", f"--name={name}")["definitions"] == [], name
    db = sqlite3.connect(repo / ".git/virelo/index.sqlite")
    paths = {p for (p,) in db.execute("SELECT path FROM files")}
    assert not paths & {"build/gen.py", "vendor/lib.py", "static/app.min.js"}
    # Nothing from a skipped file is stored, and the index holds no file contents.
    assert db.execute(
        "SELECT COUNT(*) FROM symbols s JOIN files f ON f.id=s.file_id WHERE f.skipped!=''"
    ).fetchone() == (0,)
    assert (
        "sqlite"
        not in subprocess.run(
            ["git", "status", "--short"], check=True, cwd=repo, capture_output=True, text=True
        ).stdout
    )


LANGS = {
    "web/app.ts": 'import { helper } from "./lib/helper.js";\nimport def from "./lib";\nexport interface Props { a: number }\n'
    'export type Mode = "a" | "b";\nexport enum Color { Red }\nexport class App { run(): number { return helper(1); } }\n',
    "web/lib/helper.ts": "export function helper(x: number): number { return x + 1; }\n",
    "web/lib/index.ts": "export default 1;\n",
    "web/view.tsx": 'import { App } from "./app";\nexport const View = () => <div>{new App().run()}</div>;\n',
    "web/old.js": 'const h = require("./lib/helper");\nfunction legacy() { return h; }\nmodule.exports = { legacy };\n',
    "web/app.test.ts": 'import { App } from "./app";\ntest("x", () => new App());\n',
    "go.mod": "module example.org/shop\n\ngo 1.24\n",
    "store/store.go": "package store\n\ntype Store struct{}\n\nfunc (s Store) Count() int { return 1 }\n",
    "store/store_test.go": 'package store\n\nimport "testing"\n\nfunc TestCount(t *testing.T) {}\n',
    "cmd/main.go": 'package main\n\nimport (\n\t"fmt"\n\t"example.org/shop/store"\n)\n\nfunc main() { fmt.Println(store.Store{}.Count()) }\n',
    "rs/src/lib.rs": "mod parser;\nuse crate::parser::parse;\npub fn run() -> u8 { parse() }\n",
    "rs/src/parser.rs": "pub fn parse() -> u8 { 1 }\npub struct Token;\nimpl Token { pub fn len(&self) -> usize { 0 } }\n",
    "java/src/com/ex/Main.java": "package com.ex;\nimport com.ex.util.Helper;\nclass Main { void go() { Helper.help(); } }\n",
    "java/src/com/ex/util/Helper.java": "package com.ex.util;\npublic class Helper { public static void help() {} }\n",
    "c/main.c": '#include "util.h"\n#include <stdio.h>\nint main(void) { return add(1, 2); }\n',
    "c/util.h": "int add(int a, int b);\n",
    "c/util.c": '#include "util.h"\nint add(int a, int b) { return a + b; }\n',
    "rb/app.rb": "require_relative 'lib/shop'\nclass App < Base\n  def run\n    Shop.new\n  end\nend\n",
    "rb/lib/shop.rb": "class Shop\nend\n",
    "php/src/Controller/Home.php": "<?php\nnamespace App\\Controller;\nuse App\\Service\\Mailer;\nclass Home { function index() { return new Mailer(); } }\n",
    "php/src/Service/Mailer.php": "<?php\nnamespace App\\Service;\nclass Mailer {}\n",
    "cs/Program.cs": "using System;\nnamespace Shop { public class Program { static void Main() { Run(); } static void Run() {} } interface IThing {} }\n",
    "sh/deploy.sh": 'source ./lib.sh\ndeploy() { log "go"; }\ndeploy\n',
    "sh/lib.sh": 'log() { echo "$1"; }\n',
}


def test_other_languages(tmp_path: Path):
    root = tmp_path / "ws"
    root.mkdir()
    write(root, LANGS)
    git(root, "init", "-q")
    st = ri(root, "update")
    assert st["skipped"] == {}
    assert set(st["languages"]) == {
        "typescript",
        "tsx",
        "javascript",
        "go",
        "rust",
        "java",
        "c",
        "ruby",
        "php",
        "csharp",
        "bash",
    }

    def kinds(name: str) -> set[tuple[str, str]]:
        return {(d["kind"], d["path"]) for d in ri(root, "symbol", f"--name={name}")["definitions"]}

    assert kinds("Props") == {("interface", "web/app.ts")}
    assert kinds("Mode") == {("type", "web/app.ts")}
    assert kinds("Color") == {("enum", "web/app.ts")}
    assert kinds("run") == {("method", "web/app.ts"), ("method", "rb/app.rb"), ("function", "rs/src/lib.rs")}
    assert kinds("Count") == {("method", "store/store.go")}
    assert kinds("len") == {("method", "rs/src/parser.rs")}
    assert kinds("help") == {("method", "java/src/com/ex/util/Helper.java")}
    assert kinds("add") == {("function", "c/util.c"), ("function", "c/util.h")}  # the prototype too
    assert kinds("index") == {("method", "php/src/Controller/Home.php")}
    assert kinds("Run") == {("method", "cs/Program.cs")} and kinds("IThing") == {
        ("interface", "cs/Program.cs")
    }
    assert kinds("deploy") == {("function", "sh/deploy.sh")}

    def files(path: str) -> list[str]:
        return sorted(f for i in ri(root, "deps", f"--path={path}")["imports"] for f in i["files"])

    assert files("web/app.ts") == [
        "web/lib/helper.ts",
        "web/lib/index.ts",
    ]  # "./lib/helper.js" is the .ts file
    assert files("web/view.tsx") == ["web/app.ts"]
    assert files("web/old.js") == ["web/lib/helper.ts"]
    assert files("cmd/main.go") == ["store/store.go"]  # the package's files, not its tests
    assert files("rs/src/lib.rs") == ["rs/src/parser.rs", "rs/src/parser.rs"]
    assert files("java/src/com/ex/Main.java") == ["java/src/com/ex/util/Helper.java"]
    assert files("c/main.c") == ["c/util.h"]
    assert files("rb/app.rb") == ["rb/lib/shop.rb"]
    assert files("php/src/Controller/Home.php") == ["php/src/Service/Mailer.php"]
    assert files("sh/deploy.sh") == ["sh/lib.sh"]
    assert {t["path"] for t in ri(root, "tests", "--path=web/app.ts")["tests"]} == {"web/app.test.ts"}
    assert ri(root, "tests", "--path=store/store.go")["tests"] == [
        {"path": "store/store_test.go", "reason": "named after store/store.go"}
    ]
    assert {r["path"] for r in ri(root, "refs", "--name=log")["references"]} == {"sh/deploy.sh"}


def test_errors_non_git_and_schema_rebuild(tmp_path: Path, repo: Path):
    assert ri(repo, "deps", "--path=missing.py", ok=False)["code"] == "not_found"
    assert ri(repo, "deps", "--path=../etc/passwd", ok=False)["code"] == "bad_path"
    assert ri(repo, "affected", "--base=--output=x", ok=False)["code"] == "bad_request"
    assert ri(repo, "search", "--query=!!", ok=False)["code"] == "bad_query"
    db = repo / ".git/virelo/index.sqlite"
    con = sqlite3.connect(db)
    con.execute("PRAGMA user_version=0")
    con.commit()
    con.close()
    assert ri(repo, "update")["index"]["parsed"] == 7  # an index from another version is rebuilt
    plain = tmp_path / "plain"
    plain.mkdir()
    write(plain, {"a.py": "def f():\n    pass\n", "node_modules/x.js": "function g(){}\n", ".vireloignore": "skip/\n",
                  "skip/s.py": "def s(): pass\n"})  # fmt: skip
    os.environ["REPOINDEX_DB"] = str(tmp_path / "plain.sqlite")
    try:
        env = {**os.environ, "VFS_ROOT": str(plain)}
        p = subprocess.run(
            [sys.executable, "-I", str(HELPER), "update"],
            check=False,
            env=env,
            capture_output=True,
            timeout=60,
        )
        st = json.loads(p.stdout)
        # node_modules and folders in .vireloignore are skipped
        assert st["index"]["files"] == 1 and st["symbols"] == 1
        p = subprocess.run(
            [sys.executable, "-I", str(HELPER), "affected"],
            check=False,
            env=env,
            capture_output=True,
            timeout=60,
        )
        assert p.returncode == 2 and "not a git repository" in p.stdout.decode()
    finally:
        os.environ.pop("REPOINDEX_DB")


def test_budget_keeps_progress(tmp_path: Path):
    root = tmp_path / "ws"
    root.mkdir()
    write(root, {f"m{i}.py": f"def f{i}():\n    return {i}\n" for i in range(450)})
    git(root, "init", "-q")
    first = ri(root, "update", "--budget-s=0.000001")["index"]
    # The first batch is always written; the rest is left for the next call.
    assert not first["complete"] and first["parsed"] == 200 and first["pending"] == 250
    assert len(ri(root, "symbol", "--name=f1", "--no-update")["definitions"]) == 1
    second = ri(root, "update")["index"]
    assert second["complete"] and second["parsed"] == 250


def test_docs_config_architecture_and_nearest_package(tmp_path: Path):
    root = tmp_path / "ws"
    root.mkdir()
    write(
        root,
        {
            "README.md": "# Shop\n\nIntro.\n\n## Install\n\n```sh\n# not a heading\n```\n\n### From source\n\n## Usage\n",
            "pyproject.toml": '[project]\nname = "shop"\npassword = "hunter2"\n\n[tool.ruff]\nline-length = 100\n',
            "config.yaml": "server:\n  port: 8080\n  token: abc123\nlogging:\n  level: info\n",
            "package.json": '{\n  "name": "shop",\n  "scripts": {"test": "jest", "build": "tsc"},\n  "private": true\n}\n',
            "setup.cfg": "[metadata]\nname = shop\n",
            "Dockerfile": "FROM debian\n",
            # Two services with their own top-level "app" package (one a namespace package, no __init__.py).
            "api/app/__init__.py": "",
            "api/app/main.py": "from app.db import connect\n\nconnect()\n",
            "api/app/db.py": "def connect():\n    pass\n",
            "worker/app/main.py": "from app import jobs\nfrom app.jobs import run\n",
            "worker/app/jobs.py": "def run():\n    pass\n",
            "worker/main.py": "print(1)\n",
        },
    )
    git(root, "init", "-q")
    ri(root, "update")
    readme = ri(root, "symbol", "--name=From source")["definitions"]
    assert [(d["kind"], d["line"], d["parent"]) for d in readme] == [("section", 11, "Install")]
    assert ri(root, "symbol", "--name=not a heading")["definitions"] == []  # inside a code block
    keys = {
        (d["name"], d["parent"]) for d in ri(root, "search", "--query=line length port scripts")["results"]
    }
    assert {("line-length", "tool.ruff"), ("port", "server"), ("scripts", None)} <= keys
    db = sqlite3.connect(root / ".git/virelo/index.sqlite")
    stored = " ".join(str(v) for row in db.execute("SELECT * FROM symbols") for v in row)
    assert (
        "hunter2" not in stored and "abc123" not in stored and "8080" not in stored
    )  # names only, never values
    assert ri(root, "symbol", "--name=test")["definitions"][0]["parent"] == "scripts"
    assert ri(root, "deps", "--path=api/app/main.py")["imports"][0]["files"] == ["api/app/db.py"]
    worker = ri(root, "deps", "--path=worker/app/main.py")["imports"]
    assert {f for i in worker for f in i["files"]} == {"worker/app/jobs.py"}  # never api/app/...
    arch = ri(root, "architecture", "--depth=1")
    assert {a["path"] for a in arch["areas"]} == {".", "api", "worker"}
    assert arch["dependencies"] == []
    assert arch["entry_points"] == ["api/app/main.py", "worker/app/main.py", "worker/main.py"]
    assert arch["manifests"] == ["Dockerfile", "package.json", "pyproject.toml", "setup.cfg"]
    m = ri(root, "map", "--max-chars=4000")["map"]
    assert m.index("api/app/db.py:") < m.index("README.md:")  # code before documentation
    assert "  # Shop\n    ## Install\n      ### From source" in m


def test_output_is_one_line_whatever_the_code_contains(tmp_path: Path):
    """U+2028, U+2029 and U+0085 in code are escaped: splitlines() (and JavaScript) would break the JSON there."""
    root = tmp_path / "ws"
    root.mkdir()
    write(root, {"odd.py": 'def header():\n    return "a b c\x85d"\n'})
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    data = ri(root, "chunks", "--path=odd.py")  # ri() parses the last line that splitlines() gives
    (chunk,) = data["files"][0]["chunks"]
    assert "a b c\x85d" in chunk["text"]
