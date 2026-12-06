# SPDX-License-Identifier: AGPL-3.0-or-later
"""Code index that the Virelo API runs *inside* a project sandbox (python3 -I repoindex.py <command> ...).

It parses the project's source files with tree-sitter and keeps, in a SQLite file under .git/virelo/, the
definitions (classes, functions, methods, types ...), the identifiers each file uses, and the imports between
files. Every command first brings the index up to date, re-reading only files whose size or modification time
changed, and then answers from it:

    update                         bring the index up to date (and report what it holds)
    map [--path P] [--focus F]     a ranked outline of the project: the most-used files and their definitions
    symbol --name N                where a name is defined
    refs --name N                  where it is defined and used
    deps --path F                  what a file imports and what imports it
    affected [--path F ...]        files that depend on changed files (default: the uncommitted changes), and
                                   the tests that cover them
    tests --path F                 the tests that cover a file
    dupes                          functions with the same body, and files with the same content
    search --query Q               definitions ranked by how well their name and path match some words
    architecture [--depth N]       folders with their languages, size and tests, the imports between them,
                                   entry points and build manifests
    files / chunks --path F        for semantic search: the files it covers with their content hashes, and
                                   the text of each definition in some files (configuration files never)

Each command prints one JSON object on stdout; errors print {"error": "...", "code": "..."} and exit 2.

Files come from `git ls-files` (tracked and untracked, without what .gitignore excludes), minus what the
project's .vireloignore excludes (same syntax as .gitignore). Files over 1 MB, binary files and files that
usually hold secrets (.env, private keys, credential files) are never read. The index stores names, line
numbers and each definition's first line, not file contents.

Imports are found per language and resolved to files where the language makes that possible (relative imports,
Python modules, Go packages under go.mod, Java/PHP class paths, C includes, Rust modules); the result is
best-effort and says so. This helper is a convenience inside the sandbox, which is the security boundary.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import posixpath
import re
import sqlite3
import subprocess
import sys
import time
from collections import defaultdict, deque
from collections.abc import Iterable

# The pinned tree-sitter wheels live next to this helper in the sandbox image (python3 -I ignores PYTHONPATH).
for _lib in (os.environ.get("REPOINDEX_PYLIB", ""), "/usr/local/lib/virelo/pylib"):
    if _lib and os.path.isdir(_lib) and _lib not in sys.path:
        sys.path.insert(0, _lib)

ROOT = os.environ.get("VFS_ROOT", "/workspace")
SCHEMA = 1  # bump when what is stored changes: the index is then rebuilt
MAX_FILE = 1024 * 1024
MAX_FILES = 50_000
MAX_REFS_PER_FILE = 20_000
OUT_BUDGET = 900 * 1024  # sandboxd keeps at most 1 MiB of output
BATCH = 200  # files per transaction, so a command cut short by its time limit still keeps its progress
WALK_SKIP = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    "dist",
    "build",
    "target",
    ".next",
    ".cache",
}

SECRET_NAMES = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.jks",
    "*.keystore",
    "id_rsa*",
    "id_dsa*",
    "id_ecdsa*",
    "id_ed25519*",
    ".npmrc",
    ".pypirc",
    ".netrc",
    ".git-credentials",
    "credentials*.json",
    "*.tfstate",
    "*.tfstate.*",
    "secrets.*",
)
SECRET_OK = (".env.example", ".env.sample", ".env.template", ".env.dist")
PRIVATE_KEY = re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----")

# Extension -> language. The grammars and their tag queries are loaded on first use.
EXTENSIONS = {
    ".py": "python",
    ".pyi": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".tsx": "tsx",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".c": "c",
    ".h": "c",
    ".cc": "cpp",
    ".cpp": "cpp",
    ".cxx": "cpp",
    ".hpp": "cpp",
    ".hh": "cpp",
    ".hxx": "cpp",
    ".rb": "ruby",
    ".php": "php",
    ".cs": "csharp",
    ".sh": "bash",
    ".bash": "bash",
    # Documentation and configuration: headings and key names (never values), without a parser library.
    ".md": "markdown",
    ".markdown": "markdown",
    ".toml": "toml",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".json": "json",
    ".ini": "ini",
    ".cfg": "ini",
}
TEXT_LANGS = {"markdown", "toml", "yaml", "json", "ini"}
# Files listed (for the architecture overview) but not parsed.
KEEP_NAMES = {
    "go.mod", "Dockerfile", "Containerfile", "Makefile", "Justfile", "Gemfile", "Procfile", "requirements.txt",
    "pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle",
}  # fmt: skip
MANIFESTS = {
    "pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "package.json", "tsconfig.json", "go.mod",
    "Cargo.toml", "pom.xml", "build.gradle", "composer.json", "Gemfile", "Dockerfile", "Containerfile",
    "compose.yaml", "compose.yml", "docker-compose.yml", "docker-compose.yaml", "Makefile", "Justfile",
}  # fmt: skip
ENTRY_POINTS = re.compile(
    r"(^|/)(__main__\.py|main\.(py|go|rs|c|cc|cpp|java|ts|js)|manage\.py|app\.py|wsgi\.py|asgi\.py"
    r"|server\.(js|ts|py)|index\.(js|ts|mjs)|Program\.cs|cli\.py)$"
)

# Tag queries for grammars that ship none (or an incomplete one), in the same @definition.* / @reference.* form.
EXTRA_TAGS = {
    "typescript": """
(type_alias_declaration name: (type_identifier) @name) @definition.type
(enum_declaration name: (identifier) @name) @definition.enum
(abstract_class_declaration name: (type_identifier) @name) @definition.class
""",
    "csharp": """
(class_declaration name: (identifier) @name) @definition.class
(interface_declaration name: (identifier) @name) @definition.interface
(struct_declaration name: (identifier) @name) @definition.class
(enum_declaration name: (identifier) @name) @definition.enum
(record_declaration name: (identifier) @name) @definition.class
(method_declaration name: (identifier) @name) @definition.method
(constructor_declaration name: (identifier) @name) @definition.method
(property_declaration name: (identifier) @name) @definition.property
(namespace_declaration name: (_) @name) @definition.module
(invocation_expression function: (identifier) @name) @reference.call
(invocation_expression function: (member_access_expression name: (identifier) @name)) @reference.call
(object_creation_expression type: (identifier) @name) @reference.class
""",
    "bash": """
(function_definition name: (word) @name) @definition.function
(command name: (command_name (word) @name)) @reference.call
""",
}
# Leaf node types that are names a file uses (for `refs`). Bash words are mostly arguments, so bash relies on
# its tag query's command names instead.
IDENT_TYPES = {
    "identifier",
    "type_identifier",
    "field_identifier",
    "property_identifier",
    "shorthand_property_identifier",
    "shorthand_property_identifier_pattern",
    "constant",
    "name",
    "namespace_identifier",
    "package_identifier",
    "private_property_identifier",
}
CALLABLE = {"function", "method"}
KIND_RANK = {"method": 0, "class": 1, "interface": 1, "module": 2, "function": 3}


class Fail(Exception):
    def __init__(self, message: str, code: str = "error") -> None:
        super().__init__(message)
        self.code = code


# json.dumps(ensure_ascii=False) leaves these as they are; str.splitlines() (and JavaScript) break lines there.
_LINE_BREAKS = str.maketrans({"\x85": "\\u0085", "\u2028": "\\u2028", "\u2029": "\\u2029"})


def out(obj: object) -> None:
    data = json.dumps(obj, ensure_ascii=False).translate(_LINE_BREAKS).encode("utf-8", "replace")
    sys.stdout.buffer.write(data + b"\n")
    sys.stdout.flush()


# ---------------------------------------------------------------------------- languages


class Languages:
    """tree-sitter parsers and queries, loaded once per language."""

    def __init__(self) -> None:
        try:
            import tree_sitter  # noqa: F401
        except ImportError:
            raise Fail(
                "The code index needs tree-sitter, which this sandbox image does not have.", "unavailable"
            )
        self._cache: dict[str, tuple] = {}

    def get(self, lang: str):
        if lang not in self._cache:
            self._cache[lang] = self._load(lang)
        return self._cache[lang]

    @staticmethod
    def _load(lang: str):
        import importlib

        from tree_sitter import Language, Parser, Query

        mod_name = {"tsx": "typescript", "csharp": "c_sharp"}.get(lang, lang)
        mod = importlib.import_module(f"tree_sitter_{mod_name}")
        fn = {"typescript": "language_typescript", "tsx": "language_tsx", "php": "language_php"}.get(
            lang, "language"
        )
        language = Language(getattr(mod, fn)())
        if lang in ("typescript", "tsx"):
            js = importlib.import_module("tree_sitter_javascript")
            here = os.path.join(os.path.dirname(mod.__file__), "queries", "tags.scm")
            with open(here, encoding="utf-8") as f:
                text = js.TAGS_QUERY + "\n" + f.read() + EXTRA_TAGS["typescript"]
        elif lang in EXTRA_TAGS:
            text = EXTRA_TAGS[lang]
        else:
            text = getattr(mod, "TAGS_QUERY", None) or ""
        return Parser(language), Query(language, text)


# ---------------------------------------------------------------------------- extraction


def _words(name: str) -> list[str]:
    """camelCase / snake_case / kebab-case -> lower-case words."""
    parts = re.findall(r"[A-Z]+(?=[A-Z][a-z]|\d|\b|_)|[A-Z]?[a-z]+|[A-Z]+|\d+", name)
    return [p.lower() for p in parts if p]


def extract(langs: Languages, lang: str, src: bytes) -> tuple[list[dict], list[tuple[str, int]]]:
    """Definitions and (name, line) uses in one file."""
    from tree_sitter import QueryCursor

    parser, query = langs.get(lang)
    tree = parser.parse(src)
    defs: dict[tuple[str, int], dict] = {}
    def_names: set[tuple[int, int]] = set()
    tag_refs: list[tuple[str, int]] = []
    for _, caps in QueryCursor(query).matches(tree.root_node):
        names = caps.get("name") or []
        if not names:
            continue
        name_node = names[0]
        name = name_node.text.decode("utf-8", "replace")
        for key, nodes in caps.items():
            if key.startswith("definition."):
                kind = key.split(".", 1)[1]
                node = nodes[0]
                k = (name, node.start_point[0] + 1)
                old = defs.get(k)
                if old is None or KIND_RANK.get(kind, 5) < KIND_RANK.get(old["kind"], 5):
                    defs[k] = {"name": name, "kind": kind, "node": node}
                def_names.add((name_node.start_byte, name_node.end_byte))
            elif key.startswith("reference.") and lang == "bash":
                tag_refs.append((name, name_node.start_point[0] + 1))
    # Parents: the innermost definition that contains another.
    ordered = sorted(defs.values(), key=lambda d: (d["node"].start_byte, -d["node"].end_byte))
    stack: list[dict] = []
    result = []
    for d in ordered:
        n = d["node"]
        while stack and stack[-1]["node"].end_byte < n.end_byte:
            stack.pop()
        parent = stack[-1] if stack else None
        if d["kind"] == "function" and parent and parent["kind"] in ("class", "interface"):
            d["kind"] = "method"  # Python's and C++'s tag queries call methods functions
        first = src[n.start_byte : n.end_byte].split(b"\n", 1)[0].decode("utf-8", "replace").strip()
        lines = n.end_point[0] - n.start_point[0] + 1
        body_hash = ""
        if d["kind"] in CALLABLE and lines >= 3 and n.end_byte - n.start_byte <= 200_000:
            body_hash = _body_hash(n, d["name"])
        rec = {
            "name": d["name"],
            "kind": d["kind"],
            "line": n.start_point[0] + 1,
            "end_line": n.end_point[0] + 1,
            "parent": parent["name"] if parent else None,
            "depth": len(stack),
            "signature": first[:200],
            "body_hash": body_hash,
        }
        result.append(rec)
        d["rec"] = rec
        stack.append(d)
    refs: set[tuple[str, int]] = set(tag_refs)
    if lang != "bash":
        cursor = tree.walk()
        visited_children = False
        while len(refs) < MAX_REFS_PER_FILE:
            node = cursor.node
            if not visited_children:
                span = (node.start_byte, node.end_byte)
                if (
                    node.child_count == 0
                    and node.type in IDENT_TYPES
                    and span not in def_names
                    and span[1] - span[0] >= 2
                ):
                    refs.add((node.text.decode("utf-8", "replace"), node.start_point[0] + 1))
                if cursor.goto_first_child():
                    continue
                visited_children = True
            if cursor.goto_next_sibling():
                visited_children = False
            elif not cursor.goto_parent():
                break
    return result, sorted(refs)


def _body_hash(node, own_name: str) -> str:
    """A hash of a function's tokens without comments, its own name and layout: equal for copies."""
    h = hashlib.sha1()
    stack = [node]
    count = 0
    while stack:
        n = stack.pop()
        if "comment" in n.type:
            continue
        if n.child_count == 0:
            t = n.text or b""
            h.update(b"\x00" + (b"$SELF" if t == own_name.encode() else t))
            count += 1
        else:
            stack.extend(reversed(n.children))
    return h.hexdigest() if count >= 12 else ""


def extract_text(lang: str, text: str) -> list[dict]:
    """Headings of documentation and key names of configuration files, as definitions (no values)."""
    if lang == "markdown":
        return _markdown(text)
    if lang == "json":
        return _json_keys(text)
    return _config_keys(lang, text)


def _rec(name: str, kind: str, line: int, parent: str | None, depth: int, sig: str, end: int = 0) -> dict:
    return {"name": name[:200], "kind": kind, "line": line, "end_line": end or line, "parent": parent,
            "depth": depth, "signature": sig[:200], "body_hash": ""}  # fmt: skip


def _markdown(text: str) -> list[dict]:
    out: list[dict] = []
    stack: list[tuple[int, dict]] = []
    lines = text.split("\n")
    fence = ""
    for i, line in enumerate(lines, 1):
        stripped = line.lstrip()
        if stripped.startswith(("```", "~~~")):
            mark = stripped[:3]
            fence = "" if fence == mark else (fence or mark)
            continue
        m = None if fence else re.match(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$", line)
        if not m:
            continue
        level, title = len(m.group(1)), m.group(2).strip()
        while stack and stack[-1][0] >= level:
            stack.pop()[1]["end_line"] = i - 1
        rec = _rec(
            title, "section", i, stack[-1][1]["name"] if stack else None, len(stack), f"{m.group(1)} {title}"
        )
        rec["end_line"] = len(lines)
        out.append(rec)
        stack.append((level, rec))
        if len(out) >= 2000:
            break
    return out


def _config_keys(lang: str, text: str) -> list[dict]:
    out: list[dict] = []
    table: str | None = None
    child_indent = 0
    for i, line in enumerate(text.split("\n"), 1):
        if len(out) >= 2000:
            break
        if lang in ("toml", "ini"):
            m = re.match(r"^[ \t]*\[\[?[ \t]*([^\]]+?)[ \t]*\]\]?[ \t]*(?:[#;].*)?$", line)
            if m:
                table = m.group(1)
                out.append(_rec(table, "table" if lang == "toml" else "section", i, None, 0, f"[{table}]"))
                continue
            m = re.match(
                r'^[ \t]*([A-Za-z0-9_.-]+|"[^"]+")[ \t]*' + ("=" if lang == "toml" else "[=:]"), line
            )
            if m:
                key = m.group(1).strip('"')
                out.append(_rec(key, "key", i, table, 1 if table else 0, key))
        else:  # yaml: top-level keys and the level below them
            if line.startswith("---"):
                table = None
                continue
            m = re.match(r"""^([ ]*)(?:- )?([A-Za-z0-9_][\w.\-/]*|"[^"]+"|'[^']+')[ \t]*:(?:[ \t]|$)""", line)
            if not m or line.lstrip().startswith("#"):
                continue
            indent, key = len(m.group(1)), m.group(2).strip("\"'")
            if indent == 0 and not line.startswith("- "):
                table, child_indent = key, 0
                out.append(_rec(key, "key", i, None, 0, key))
            elif table and (child_indent == 0 or indent == child_indent) and indent > 0:
                child_indent = indent
                out.append(_rec(key, "key", i, table, 1, key))
    return out


def _json_keys(text: str) -> list[dict]:
    """Keys of the top-level object and the objects directly inside it, found with a small scanner."""
    out: list[dict] = []
    depth = 0
    line = 1
    i, n = 0, len(text)
    parents: list[str | None] = []
    last_key: str | None = None
    while i < n and len(out) < 2000:
        c = text[i]
        if c == "\n":
            line += 1
        elif c == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            s = text[i + 1 : j]
            k = j + 1
            while k < n and text[k] in " \t\r\n":
                k += 1
            if k < n and text[k] == ":" and depth in (1, 2):
                parent = parents[-1] if depth == 2 else None
                out.append(_rec(s, "key", line, parent, depth - 1, s))
                last_key = s if depth == 1 else last_key
            line += text.count("\n", i, j)
            i = j
        elif c in "{[":
            depth += 1
            parents.append(last_key if depth == 2 and c == "{" else None)
        elif c in "}]":
            depth -= 1
            if parents:
                parents.pop()
        i += 1
    return [r for r in out if r["depth"] == 0 or r["parent"]]


IMPORT_PATTERNS = {
    "python": [
        re.compile(r"^[ \t]*from[ \t]+(\.*[\w.]*)[ \t]+import[ \t]+\(?([\w., \t]+)", re.MULTILINE),
        re.compile(r"^[ \t]*import[ \t]+([\w.]+(?:[ \t]*,[ \t]*[\w.]+)*)", re.MULTILINE),
    ],
    "javascript": [
        re.compile(r"""(?:^|[\s;])(?:import|export)\s[^'"`;]*?\bfrom\s*['"]([^'"\n]+)['"]""", re.MULTILINE),
        re.compile(r"""(?:^|[\s;])import\s*['"]([^'"\n]+)['"]""", re.MULTILINE),
        re.compile(r"""\b(?:require|import)\s*\(\s*['"]([^'"\n]+)['"]\s*\)"""),
    ],
    "go": [re.compile(r'^[ \t]*import[ \t]+(?:[\w.]+[ \t]+)?"([^"]+)"', re.MULTILINE)],
    "rust": [
        re.compile(r"^[ \t]*(?:pub(?:\([^)]*\))?[ \t]+)?mod[ \t]+(\w+)[ \t]*;", re.MULTILINE),
        re.compile(
            r"^[ \t]*(?:pub(?:\([^)]*\))?[ \t]+)?use[ \t]+((?:crate|super|self)(?:::\w+)+)", re.MULTILINE
        ),
    ],
    "java": [re.compile(r"^[ \t]*import[ \t]+(?:static[ \t]+)?([\w.]+(?:\.\*)?)[ \t]*;", re.MULTILINE)],
    "c": [re.compile(r'^[ \t]*#[ \t]*include[ \t]*"([^"]+)"', re.MULTILINE)],
    "ruby": [
        re.compile(r"""^[ \t]*require_relative[ \t(]+['"]([^'"]+)['"]""", re.MULTILINE),
        re.compile(r"""^[ \t]*require[ \t(]+['"]([^'"]+)['"]""", re.MULTILINE),
    ],
    "php": [
        re.compile(r"^[ \t]*use[ \t]+(?:function[ \t]+|const[ \t]+)?([\w\\]+)", re.MULTILINE),
        re.compile(r"""\b(?:require|include)(?:_once)?\b[^;'"]*['"]([^'"]+\.php)['"]"""),
    ],
    "csharp": [
        re.compile(r"^[ \t]*(?:global[ \t]+)?using[ \t]+(?:static[ \t]+)?([\w.]+)[ \t]*;", re.MULTILINE)
    ],
    "bash": [re.compile(r"""^[ \t]*(?:source|\.)[ \t]+['"]?([^\s'";|&]+)""", re.MULTILINE)],
}
IMPORT_PATTERNS["typescript"] = IMPORT_PATTERNS["tsx"] = IMPORT_PATTERNS["javascript"]
IMPORT_PATTERNS["cpp"] = IMPORT_PATTERNS["c"]
GO_IMPORT_BLOCK = re.compile(r"^[ \t]*import[ \t]*\(([^)]*)\)", re.MULTILINE)


def extract_imports(lang: str, text: str) -> list[tuple[str, int, str]]:
    """(module, line, kind) for each import statement. kind: "rel" for require_relative (Ruby)."""
    res: list[tuple[str, int, str]] = []

    def line_of(pos: int) -> int:
        return text.count("\n", 0, pos) + 1

    if lang == "python":
        for m in IMPORT_PATTERNS["python"][0].finditer(text):
            mod, names = m.group(1), m.group(2)
            ln = line_of(m.start())
            res.append((mod, ln, ""))
            for n in [x.strip().split()[0] for x in names.split(",") if x.strip()][:20]:
                if n != "*":
                    res.append((mod + ("" if mod.endswith(".") else ".") + n, ln, "sub"))
        for m in IMPORT_PATTERNS["python"][1].finditer(text):
            for mod in m.group(1).split(","):
                res.append((mod.strip(), line_of(m.start()), ""))
        return res
    if lang == "go":
        for m in GO_IMPORT_BLOCK.finditer(text):
            base = line_of(m.start(1))
            for i, ln in enumerate(m.group(1).split("\n")):
                q = re.search(r'"([^"]+)"', ln)
                if q and not ln.strip().startswith("//"):
                    res.append((q.group(1), base + i, ""))
    for i, pat in enumerate(IMPORT_PATTERNS.get(lang, [])):
        for m in pat.finditer(text):
            kind = "rel" if lang == "ruby" and i == 0 else "mod" if lang == "rust" and i == 0 else ""
            res.append((m.group(1), line_of(m.start(1)), kind))
    return res


# ---------------------------------------------------------------------------- import resolution


class Resolver:
    def __init__(self, paths: Iterable[str], read) -> None:
        self.paths = set(paths)
        self.by_base: dict[str, list[str]] = defaultdict(list)
        self.by_dir: dict[str, list[str]] = defaultdict(list)
        self.dirs: set[str] = set()
        for p in self.paths:
            self.by_base[posixpath.basename(p)].append(p)
            self.by_dir[posixpath.dirname(p)].append(p)
            d = posixpath.dirname(p)
            while d and d not in self.dirs:
                self.dirs.add(d)
                d = posixpath.dirname(d)
        self.go_modules: list[tuple[str, str]] = []  # (module path, directory)
        for p in self.paths:
            if posixpath.basename(p) == "go.mod":
                m = re.search(r"^module\s+(\S+)", read(p) or "", re.MULTILINE)
                if m:
                    self.go_modules.append((m.group(1), posixpath.dirname(p)))

    def suffix(self, rel: str, near: str = "", *, unique: bool = False) -> list[str]:
        """Indexed paths equal to rel or ending with /rel; of several, those closest to `near` (the importing
        file): a monorepo can hold the same module path in several packages."""
        hits = [p for p in self.by_base.get(posixpath.basename(rel), []) if p == rel or p.endswith("/" + rel)]
        if len(hits) > 1 and near:

            def shared(p: str) -> int:
                return (
                    len(posixpath.commonpath([p, near]).split("/")) if posixpath.commonpath([p, near]) else 0
                )

            best = max(shared(p) for p in hits)
            hits = sorted(p for p in hits if shared(p) == best)
        if unique and len(hits) != 1:
            return []
        return hits[:3]

    def first(self, cands: Iterable[str]) -> list[str]:
        for c in cands:
            c = posixpath.normpath(c)
            if c in self.paths:
                return [c]
        return []

    def resolve(self, lang: str, src: str, module: str, kind: str) -> list[str]:
        d = posixpath.dirname(src)
        if lang == "python":
            level = len(module) - len(module.lstrip("."))
            rest = module[level:].replace(".", "/")
            if level:
                base = d
                for _ in range(level - 1):
                    base = posixpath.dirname(base)
                if not rest:
                    return []
                stem = posixpath.join(base, rest)
                return self.first([stem + ".py", stem + "/__init__.py", stem + ".pyi"])
            if not rest:
                return []
            cands = (rest + ".py", rest + "/__init__.py", rest + ".pyi")
            # The nearest folder above the importing file that holds the top-level package (or module) is
            # where Python finds it when run from there; only if none does, look anywhere in the project.
            top = rest.split("/")[0]
            base = d
            while True:
                here = posixpath.join(base, top) if base else top
                if here in self.dirs or here + ".py" in self.paths:
                    return self.first(posixpath.join(base, c) if base else c for c in cands)
                if not base:
                    break
                base = posixpath.dirname(base)
            hits: list[str] = []
            for cand in cands:
                hits = hits or self.suffix(cand, src)
            return hits[:1] if len(hits) > 1 and kind == "sub" else hits
        if lang in ("javascript", "typescript", "tsx"):
            if not module.startswith("."):
                return []
            stem = posixpath.normpath(posixpath.join(d, module))
            stems = [stem]
            for js, tss in (
                (".js", (".ts", ".tsx")),
                (".mjs", (".mts",)),
                (".cjs", (".cts",)),
                (".jsx", (".tsx",)),
            ):
                if stem.endswith(js):
                    stems += [stem[: -len(js)] + t for t in tss]
            exts = ("", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".d.ts")
            cands = [s + e for s in stems for e in exts]
            cands += [stem + "/index" + e for e in exts[1:]]
            return self.first(cands)
        if lang == "go":
            for mod, mdir in self.go_modules:
                if module == mod or module.startswith(mod + "/"):
                    target = posixpath.normpath(posixpath.join(mdir, module[len(mod) + 1 :]))
                    target = "" if target == "." else target
                    return sorted(
                        p
                        for p in self.by_dir.get(target, [])
                        if p.endswith(".go") and not p.endswith("_test.go")
                    )[:50]
            return []
        if lang == "rust":
            if kind == "mod":
                stem = posixpath.splitext(posixpath.basename(src))[0]
                base = d if stem in ("mod", "lib", "main") else posixpath.join(d, stem)
                return self.first(
                    [posixpath.join(base, module + ".rs"), posixpath.join(base, module, "mod.rs")]
                )
            parts = module.split("::")
            head, segs = parts[0], parts[1:]
            if head == "crate":
                base = d
                while base and posixpath.basename(base) != "src":
                    base = posixpath.dirname(base)
                if posixpath.basename(base) != "src":
                    return []
            elif head == "super":
                base = posixpath.dirname(d) if posixpath.basename(src) == "mod.rs" else d
            else:
                stem = posixpath.splitext(posixpath.basename(src))[0]
                base = d if stem in ("mod", "lib", "main") else posixpath.join(d, stem)
            for n in range(len(segs), 0, -1):  # the longest module path that is a file
                p = posixpath.join(base, *segs[:n])
                hit = self.first([p + ".rs", p + "/mod.rs"])
                if hit:
                    return hit
            return []
        if lang == "java":
            if module.endswith(".*"):
                dir_suffix = module[:-2].replace(".", "/")
                return sorted(
                    p for dd, ps in self.by_dir.items() if dd == dir_suffix or dd.endswith("/" + dir_suffix)
                    for p in ps if p.endswith(".java")
                )[:50]  # fmt: skip
            return self.suffix(module.replace(".", "/") + ".java", src)
        if lang in ("c", "cpp"):
            return self.first([posixpath.join(d, module)]) or self.suffix(module, src)
        if lang == "ruby":
            name = module if module.endswith(".rb") else module + ".rb"
            if kind == "rel":
                return self.first([posixpath.join(d, name)])
            return self.suffix("lib/" + name, src) or self.suffix(name, src, unique=True)
        if lang == "php":
            if module.endswith(".php"):
                rel = module.lstrip("/")
                return self.first([posixpath.join(d, rel), rel]) or self.suffix(rel, src, unique=True)
            segs = [s for s in module.split("\\") if s]
            for start in range(len(segs) - 1):  # PSR-4 maps a namespace prefix to a folder: try shorter paths
                hit = self.suffix("/".join(segs[start:]) + ".php", src, unique=True)
                if hit:
                    return hit
            return []
        if lang == "bash":
            if "$" in module:
                return []
            return self.first([posixpath.join(d, module), module])
        return []


# ---------------------------------------------------------------------------- tests


TEST_DIRS = {"test", "tests", "__tests__", "spec", "specs", "testing"}
TEST_FILE = re.compile(
    r"(^test_.*\.py$|.*_test\.py$|^tests?\.py$|.*_test\.go$|.*\.(test|spec)\.[cm]?[jt]sx?$|.*Tests?\.java$"
    r"|.*IT\.java$|.*_spec\.rb$|.*_test\.rb$|^test_.*\.rb$|.*Test\.php$|.*Tests?\.cs$|.*\.bats$|.*_test\.sh$"
    r"|^test_.*\.sh$|^test_.*\.c$|.*_test\.(c|cc|cpp)$|.*_tests?\.rs$)"
)


def is_test(path: str) -> bool:
    base = posixpath.basename(path)
    if base == "conftest.py":
        return False
    if TEST_FILE.match(base):
        return True
    return any(seg in TEST_DIRS for seg in path.split("/")[:-1]) and posixpath.splitext(base)[1] in EXTENSIONS


def test_subject(path: str) -> str:
    """The name of the file a test is named after: test_inventory.py -> inventory, Foo.test.ts -> foo."""
    base = posixpath.basename(path)
    stem = base.split(".")[0]
    for pre in ("test_",):
        stem = stem.removeprefix(pre)
    for suf in ("_test", "_tests", "_spec", "Tests", "Test", "IT"):
        if stem.endswith(suf) and len(stem) > len(suf):
            stem = stem[: -len(suf)]
            break
    return stem.lower()


# ---------------------------------------------------------------------------- the index


def git_dir(root: str) -> str | None:
    """The checkout's git directory: `.git` itself, or for a linked worktree (a coding session's, whose `.git`
    is a file "gitdir: <path>") the worktree's own directory in the main repository, so each worktree keeps
    its own index, removed with it."""
    dot = os.path.join(root, ".git")
    if os.path.isdir(dot):
        return dot
    try:
        with open(dot, encoding="utf-8") as f:
            line = f.readline().strip()
    except OSError:
        return None
    if not line.startswith("gitdir:"):
        return None
    path = os.path.normpath(os.path.join(root, line[len("gitdir:") :].strip()))
    return path if os.path.isdir(path) else None


class Index:
    def __init__(self, root: str) -> None:
        self.root = root
        gdir = git_dir(root)
        self.git = gdir is not None
        path = os.environ.get("REPOINDEX_DB") or (
            os.path.join(gdir, "virelo", "index.sqlite") if gdir else "/tmp/virelo-repoindex.sqlite"
        )
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.db = sqlite3.connect(path, timeout=60, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=DELETE")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.fts = self._has_fts5()
        if self.db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA:
            self._create()

    def _has_fts5(self) -> bool:
        try:
            self.db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp.fts_probe USING fts5(x)")
            self.db.execute("DROP TABLE temp.fts_probe")
            return True
        except sqlite3.OperationalError:
            return False

    def _create(self) -> None:
        drops = "".join(
            f"DROP TABLE IF EXISTS {t};"
            for t in ("files", "symbols", "refs", "imports", "edges", "meta", "sym_fts")
        )
        fts = (
            "CREATE VIRTUAL TABLE sym_fts USING fts5(words, path, tokenize='unicode61');" if self.fts else ""
        )
        # One script, one transaction (executescript commits whatever was open before it runs).
        self.db.executescript(
            "BEGIN IMMEDIATE;"
            + drops
            + """
            CREATE TABLE files(id INTEGER PRIMARY KEY, path TEXT UNIQUE NOT NULL, lang TEXT, size INTEGER,
                               mtime_ns INTEGER, sha TEXT, lines INTEGER, skipped TEXT);
            CREATE TABLE symbols(id INTEGER PRIMARY KEY, file_id INTEGER NOT NULL, name TEXT NOT NULL,
                                 kind TEXT, line INTEGER, end_line INTEGER, parent TEXT, depth INTEGER,
                                 signature TEXT, body_hash TEXT);
            CREATE INDEX symbols_name ON symbols(name);
            CREATE INDEX symbols_lname ON symbols(lower(name));
            CREATE INDEX symbols_file ON symbols(file_id);
            CREATE INDEX symbols_body ON symbols(body_hash) WHERE body_hash != '';
            CREATE TABLE refs(name TEXT NOT NULL, file_id INTEGER NOT NULL, line INTEGER NOT NULL);
            CREATE INDEX refs_name ON refs(name);
            CREATE INDEX refs_file ON refs(file_id);
            CREATE TABLE imports(file_id INTEGER NOT NULL, module TEXT, line INTEGER, kind TEXT);
            CREATE INDEX imports_file ON imports(file_id);
            CREATE TABLE edges(src INTEGER NOT NULL, dst INTEGER NOT NULL, line INTEGER);
            CREATE INDEX edges_src ON edges(src);
            CREATE INDEX edges_dst ON edges(dst);
            CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
            """
            + fts
            + f"PRAGMA user_version={SCHEMA}; COMMIT;"
        )

    # -------------------------------------------------------------- file list

    def _run_git(self, *args: str, stdin: bytes | None = None) -> bytes:
        p = subprocess.run(
            ["git", "-c", "core.quotepath=off", *args],
            check=False,
            cwd=self.root,
            input=stdin,
            capture_output=True,
            timeout=120,
        )
        if p.returncode not in (0, 1):
            raise Fail(f"git {args[0]} failed: {p.stderr.decode('utf-8', 'replace')[-300:]}", "git_failed")
        return p.stdout

    def list_files(self) -> tuple[list[str], bool]:
        if self.git:
            raw = self._run_git("ls-files", "-z", "-c", "-o", "--exclude-standard")
            paths = sorted({p for p in raw.decode("utf-8", "surrogateescape").split("\0") if p})
        else:
            paths = []
            for d, dirs, files in os.walk(self.root):
                dirs[:] = sorted(x for x in dirs if x not in WALK_SKIP)
                rel = os.path.relpath(d, self.root)
                paths += [f if rel == "." else f"{rel}/{f}" for f in files]
            paths.sort()
        ignore = os.path.join(self.root, ".vireloignore")
        if os.path.isfile(ignore) and paths:
            paths = self._apply_vireloignore(paths, ignore)
        paths = [
            p
            for p in paths
            if posixpath.splitext(p)[1].lower() in EXTENSIONS or posixpath.basename(p) in KEEP_NAMES
        ]
        return paths[:MAX_FILES], len(paths) > MAX_FILES

    def _apply_vireloignore(self, paths: list[str], ignore: str) -> list[str]:
        if self.git:
            # Only .vireloignore's patterns (no --exclude-standard), matched like .gitignore's.
            raw = self._run_git("ls-files", "-z", "-c", "-o", "-i", f"--exclude-from={ignore}")
            ignored = set(raw.decode("utf-8", "surrogateescape").split("\0"))
            return [p for p in paths if p not in ignored]
        with open(ignore, encoding="utf-8", errors="replace") as f:
            pats = [ln.strip() for ln in f if ln.strip() and not ln.startswith("#")]

        def hit(p: str) -> bool:
            for pat in pats:
                pat = pat.rstrip("/").lstrip("/")
                if fnmatch.fnmatch(p, pat) or fnmatch.fnmatch(posixpath.basename(p), pat):
                    return True
                if p.startswith(pat + "/") or f"/{pat}/" in f"/{p}":
                    return True
            return False

        return [p for p in paths if not hit(p)]

    # -------------------------------------------------------------- update

    def read_text(self, path: str) -> str | None:
        try:
            with open(os.path.join(self.root, path), "rb") as f:
                data = f.read(MAX_FILE + 1)
        except OSError:
            return None
        if len(data) > MAX_FILE or b"\0" in data[:8192]:
            return None
        return data.decode("utf-8", "replace")

    @staticmethod
    def secret_name(path: str) -> bool:
        base = posixpath.basename(path)
        if base in SECRET_OK:
            return False
        return any(fnmatch.fnmatch(base, pat) for pat in SECRET_NAMES)

    def update(self, budget_s: float = 0.0) -> dict:
        started = time.monotonic()
        langs = None
        paths, too_many = self.list_files()
        known = {
            r[0]: (r[1], r[2], r[3], r[4])
            for r in self.db.execute("SELECT path, id, size, mtime_ns, sha FROM files")
        }
        current = set(paths)
        removed = [known[p][0] for p in known if p not in current]
        parsed = 0
        changed = bool(removed)
        complete = True
        todo = []
        for p in paths:
            full = os.path.join(self.root, p)
            try:
                st = os.lstat(full)
            except OSError:
                continue
            if not os.path.isfile(full) or os.path.islink(full):
                continue
            k = known.get(p)
            if k and k[1] == st.st_size and k[2] == st.st_mtime_ns:
                continue
            todo.append((p, st, k))
        db = self.db
        if removed:
            db.execute("BEGIN IMMEDIATE")
            for fid in removed:
                self._forget(fid, delete_file=True)
            db.execute("COMMIT")
        done = 0
        for start in range(0, len(todo), BATCH):
            if start and budget_s and time.monotonic() - started > budget_s:  # the first batch always runs
                complete = False
                break
            db.execute("BEGIN IMMEDIATE")
            for p, st, k in todo[start : start + BATCH]:
                lang = EXTENSIONS.get(posixpath.splitext(p)[1].lower())
                skipped = ""
                raw = b""
                if self.secret_name(p):
                    skipped = "secret"
                elif st.st_size > MAX_FILE:
                    skipped = "too_large"
                else:
                    try:
                        with open(os.path.join(self.root, p), "rb") as f:
                            raw = f.read(MAX_FILE + 1)
                    except OSError:
                        skipped = "unreadable"
                    if not skipped and (b"\0" in raw[:8192] or len(raw) > MAX_FILE):
                        skipped = "binary" if b"\0" in raw[:8192] else "too_large"
                    if not skipped and PRIVATE_KEY.search(raw):
                        skipped = "secret"
                sha = hashlib.sha1(raw).hexdigest() if not skipped else ""
                if k and sha and k[3] == sha:  # touched, not changed
                    db.execute(
                        "UPDATE files SET size=?, mtime_ns=? WHERE id=?", (st.st_size, st.st_mtime_ns, k[0])
                    )
                    continue
                changed = True
                if k:
                    self._forget(k[0], delete_file=False)
                    fid = k[0]
                    db.execute(
                        "UPDATE files SET lang=?, size=?, mtime_ns=?, sha=?, lines=?, skipped=? WHERE id=?",
                        (lang, st.st_size, st.st_mtime_ns, sha, raw.count(b"\n") + 1, skipped, fid),
                    )
                else:
                    fid = db.execute(
                        "INSERT INTO files(path, lang, size, mtime_ns, sha, lines, skipped) VALUES (?,?,?,?,?,?,?)",
                        (p, lang, st.st_size, st.st_mtime_ns, sha, raw.count(b"\n") + 1, skipped),
                    ).lastrowid
                if skipped or not lang:
                    continue
                if langs is None and lang not in TEXT_LANGS:
                    langs = Languages()  # raises Fail when tree-sitter is missing: not a per-file problem
                try:
                    if lang in TEXT_LANGS:
                        defs, refs = extract_text(lang, raw.decode("utf-8", "replace")), []
                    else:
                        defs, refs = extract(langs, lang, raw)
                except Exception:  # a grammar that chokes on one file must not stop the index
                    defs, refs = [], []
                    db.execute("UPDATE files SET skipped='parse_error' WHERE id=?", (fid,))
                parsed += 1
                for d in defs:
                    sid = db.execute(
                        "INSERT INTO symbols(file_id, name, kind, line, end_line, parent, depth, signature, body_hash)"
                        " VALUES (?,?,?,?,?,?,?,?,?)",
                        (fid, d["name"], d["kind"], d["line"], d["end_line"], d["parent"], d["depth"],
                         d["signature"], d["body_hash"]),
                    ).lastrowid  # fmt: skip
                    if self.fts:
                        words = " ".join([d["name"].lower(), *_words(d["name"])])
                        db.execute(
                            "INSERT INTO sym_fts(rowid, words, path) VALUES (?,?,?)",
                            (sid, words, " ".join(_words(p))),
                        )
                db.executemany(
                    "INSERT INTO refs(name, file_id, line) VALUES (?,?,?)", [(n, fid, ln) for n, ln in refs]
                )
                text = raw.decode("utf-8", "replace")
                db.executemany(
                    "INSERT INTO imports(file_id, module, line, kind) VALUES (?,?,?,?)",
                    [(fid, m, ln, kind) for m, ln, kind in extract_imports(lang, text)],
                )
            db.execute("COMMIT")
            done = min(len(todo), start + BATCH)
        if changed or not self._meta("resolved"):
            self._resolve_edges()
        self._set_meta("updated_at", str(int(time.time())))
        self._set_meta("complete", "1" if complete else "0")
        return {
            "files": len(paths),
            "parsed": parsed,
            "removed": len(removed),
            "complete": complete and not too_many,
            "too_many_files": too_many,
            "pending": len(todo) - done,
            "seconds": round(time.monotonic() - started, 2),
        }

    def _forget(self, fid: int, *, delete_file: bool) -> None:
        db = self.db
        if self.fts:
            db.execute("DELETE FROM sym_fts WHERE rowid IN (SELECT id FROM symbols WHERE file_id=?)", (fid,))
        for t in ("symbols", "refs", "imports"):
            db.execute(f"DELETE FROM {t} WHERE file_id=?", (fid,))
        if delete_file:
            db.execute("DELETE FROM files WHERE id=?", (fid,))

    def _meta(self, key: str) -> str:
        r = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return r[0] if r else ""

    def _set_meta(self, key: str, value: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)", (key, value))

    def _resolve_edges(self) -> None:
        db = self.db
        ids = {p: i for i, p in db.execute("SELECT id, path FROM files")}
        langs = {i: lang for i, lang in db.execute("SELECT id, lang FROM files")}
        paths = {i: p for p, i in ids.items()}
        resolver = Resolver(ids, self.read_text)
        edges: set[tuple[int, int, int]] = set()
        for fid, module, line, kind in db.execute(
            "SELECT file_id, module, line, kind FROM imports"
        ).fetchall():
            for target in resolver.resolve(langs.get(fid) or "", paths[fid], module, kind):
                tid = ids.get(target)
                if tid is not None and tid != fid:
                    edges.add((fid, tid, line))
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM edges")
        db.executemany("INSERT INTO edges(src, dst, line) VALUES (?,?,?)", sorted(edges))
        self._set_meta("resolved", "1")
        db.execute("COMMIT")

    # -------------------------------------------------------------- queries

    def file_id(self, path: str) -> int:
        p = norm(path)
        r = self.db.execute("SELECT id FROM files WHERE path=?", (p,)).fetchone()
        if not r:
            raise Fail(f"{p} is not in the code index (not a source file, ignored, or missing).", "not_found")
        return r[0]

    def definitions(self, name: str, kind: str = "", limit: int = 50) -> list[dict]:
        q = (
            "SELECT s.name, s.kind, f.path, s.line, s.end_line, s.parent, s.signature FROM symbols s"
            " JOIN files f ON f.id=s.file_id WHERE {} {} ORDER BY f.path, s.line LIMIT ?"
        )
        kind_sql = "AND s.kind=?" if kind else ""
        args = [name, *([kind] if kind else []), limit]
        rows = self.db.execute(q.format("s.name=?", kind_sql), args).fetchall()
        if not rows:
            rows = self.db.execute(q.format("lower(s.name)=lower(?)", kind_sql), args).fetchall()
        return [sym_row(r) for r in rows]


def sym_row(r) -> dict:
    return {
        "name": r[0],
        "kind": r[1],
        "path": r[2],
        "line": r[3],
        "end_line": r[4],
        "parent": r[5],
        "signature": r[6],
    }


def norm(path: str) -> str:
    p = (path or "").replace("\\", "/").strip()
    if p.startswith(ROOT + "/"):
        p = p[len(ROOT) + 1 :]
    p = posixpath.normpath(p.lstrip("/")) if p else ""
    if p in ("", ".") or p.startswith("../") or p == "..":
        raise Fail("A file path inside the project is required.", "bad_path")
    return p


# ---------------------------------------------------------------------------- commands


def _clip_list(items: list, budget: int = OUT_BUDGET // 2) -> tuple[list, bool]:
    size = 0
    for i, it in enumerate(items):
        size += len(json.dumps(it, ensure_ascii=False)) + 2
        if size > budget:
            return items[:i], True
    return items, False


def cmd_update(ix: Index, a: argparse.Namespace, status: dict) -> dict:
    db = ix.db
    by_lang = dict(
        db.execute(
            "SELECT lang, COUNT(*) FROM files WHERE lang IS NOT NULL AND skipped='' GROUP BY lang"
        ).fetchall()
    )
    skipped = dict(
        db.execute("SELECT skipped, COUNT(*) FROM files WHERE skipped!='' GROUP BY skipped").fetchall()
    )
    counts = {
        "symbols": db.execute("SELECT COUNT(*) FROM symbols").fetchone()[0],
        "references": db.execute("SELECT COUNT(*) FROM refs").fetchone()[0],
        "imports": db.execute("SELECT COUNT(*) FROM imports").fetchone()[0],
        "resolved_imports": db.execute("SELECT COUNT(*) FROM edges").fetchone()[0],
    }
    return {**status, "languages": by_lang, "skipped": skipped, **counts}


def _scores(ix: Index) -> dict[int, float]:
    db = ix.db
    score: dict[int, float] = defaultdict(float)
    for dst, n in db.execute("SELECT dst, COUNT(DISTINCT src) FROM edges GROUP BY dst"):
        score[dst] += 2.0 * n
    # Top-level names defined in only one file and used from other files: a rough measure of how central a file's API is.
    rows = db.execute(
        """
        SELECT d.file_id, COUNT(DISTINCT r.file_id) FROM symbols d
        JOIN refs r ON r.name = d.name AND r.file_id != d.file_id
        WHERE d.depth = 0 AND length(d.name) >= 4
          AND d.name IN (SELECT name FROM symbols GROUP BY name HAVING COUNT(DISTINCT file_id) = 1)
        GROUP BY d.file_id
        """
    )
    for fid, n in rows:
        score[fid] += float(n)
    return score


def cmd_map(ix: Index, a: argparse.Namespace, status: dict) -> dict:
    db = ix.db
    prefix = norm(a.path) if a.path else ""
    files = db.execute("SELECT id, path, lang FROM files WHERE skipped='' AND lang IS NOT NULL").fetchall()
    if prefix:
        files = [f for f in files if f[1] == prefix or f[1].startswith(prefix + "/")]
    score = _scores(ix)
    focus_ids = set()
    for f in a.focus or []:
        try:
            focus_ids.add(ix.file_id(f))
        except Fail:
            pass
    if focus_ids:
        marks = ",".join(str(i) for i in focus_ids)
        near = {
            r[0]
            for r in db.execute(
                f"SELECT dst FROM edges WHERE src IN ({marks}) UNION SELECT src FROM edges WHERE dst IN ({marks})"
            )
        }
        for i in near:
            score[i] += 50.0
        for i in focus_ids:
            score[i] += 1000.0
    for fid, path, _ in files:
        if is_test(path):
            score[fid] *= 0.3
    # Code before documentation and configuration at the same score.
    ranked = sorted(files, key=lambda f: (-score.get(f[0], 0.0), f[2] in TEXT_LANGS, f[1]))
    max_chars = max(500, min(a.max_chars, 60_000))
    parts: list[str] = []
    used = 0
    shown = 0
    for fid, path, _ in ranked:
        syms = db.execute(
            "SELECT name, kind, depth, signature FROM symbols WHERE file_id=? AND depth <= 2 ORDER BY line",
            (fid,),
        ).fetchall()
        if not syms and fid not in focus_ids:
            continue
        lines = [f"{path}:"]
        for name, kind, depth, sig in syms[:40]:
            lines.append("  " * (depth + 1) + (sig if sig else f"{kind} {name}"))
        if len(syms) > 40:
            lines.append(f"  … {len(syms) - 40} more definitions")
        block = "\n".join(lines) + "\n"
        if used + len(block) > max_chars:
            if shown == 0:
                block = block[: max_chars - 20] + "\n  …\n"
            else:
                break
        parts.append(block)
        used += len(block)
        shown += 1
    return {
        **status,
        "map": "".join(parts),
        "files_shown": shown,
        "files_total": len(ranked),
        "truncated": shown < len(ranked),
    }


def cmd_symbol(ix: Index, a: argparse.Namespace, status: dict) -> dict:
    defs = ix.definitions(a.name, a.kind or "", max(1, min(a.max, 500)))
    return {**status, "name": a.name, "definitions": defs}


def _line_text(ix: Index, path: str, line: int, cache: dict) -> str:
    if path not in cache:
        text = ix.read_text(path)
        cache[path] = text.split("\n") if text is not None else []
    ls = cache[path]
    return ls[line - 1].strip()[:240] if 0 < line <= len(ls) else ""


def cmd_refs(ix: Index, a: argparse.Namespace, status: dict) -> dict:
    limit = max(1, min(a.max, 2000))
    defs = ix.definitions(a.name, "", 50)
    rows = ix.db.execute(
        "SELECT f.path, r.line FROM refs r JOIN files f ON f.id=r.file_id WHERE r.name=? ORDER BY f.path, r.line LIMIT ?",
        (a.name, limit + 1),
    ).fetchall()
    cache: dict = {}
    refs = [{"path": p, "line": ln, "text": _line_text(ix, p, ln, cache)} for p, ln in rows[:limit]]
    refs, clipped = _clip_list(refs)
    files = ix.db.execute("SELECT COUNT(DISTINCT file_id) FROM refs WHERE name=?", (a.name,)).fetchone()[0]
    return {**status, "name": a.name, "definitions": defs, "references": refs, "files": files,
            "truncated": len(rows) > limit or clipped}  # fmt: skip


def cmd_deps(ix: Index, a: argparse.Namespace, status: dict) -> dict:
    fid = ix.file_id(a.path)
    db = ix.db
    resolved = defaultdict(list)
    for line, dst in db.execute(
        "SELECT e.line, f.path FROM edges e JOIN files f ON f.id=e.dst WHERE e.src=?", (fid,)
    ):
        resolved[line].append(dst)
    imports = []
    seen = set()
    for module, line, kind in db.execute(
        "SELECT module, line, kind FROM imports WHERE file_id=? ORDER BY line", (fid,)
    ):
        if kind == "sub":
            continue  # a name imported from a module; its file (if any) is listed under the module's line
        key = (module, line)
        if key in seen:
            continue
        seen.add(key)
        imports.append({"module": module, "line": line, "files": resolved.get(line, [])})
    importers = [
        {"path": p, "line": ln}
        for p, ln in db.execute(
            "SELECT f.path, MIN(e.line) FROM edges e JOIN files f ON f.id=e.src WHERE e.dst=? GROUP BY f.path ORDER BY f.path",
            (fid,),
        )
    ]
    return {**status, "path": norm(a.path), "imports": imports, "imported_by": importers}


def _reverse_closure(ix: Index, start: Iterable[int], depth: int) -> dict[int, tuple[int, int]]:
    """file id -> (distance, the file it depends on that brought it in), for files that import the start set."""
    rev: dict[int, list[int]] = defaultdict(list)
    for src, dst in ix.db.execute("SELECT DISTINCT src, dst FROM edges"):
        rev[dst].append(src)
    seen: dict[int, tuple[int, int]] = {s: (0, s) for s in start}
    q = deque(seen)
    while q:
        cur = q.popleft()
        d = seen[cur][0]
        if d >= depth:
            continue
        for nxt in rev.get(cur, []):
            if nxt not in seen:
                seen[nxt] = (d + 1, cur)
                q.append(nxt)
    return seen


def _tests_for(ix: Index, fids: set[int], paths: dict[int, str], depth: int = 4) -> list[dict]:
    found: dict[str, str] = {}
    closure = _reverse_closure(ix, fids, depth)
    for fid, (dist, via) in closure.items():
        p = paths[fid]
        if is_test(p) and fid not in fids:
            found.setdefault(
                p, f"imports {paths[via]}" if dist == 1 else f"depends on it through {paths[via]}"
            )
    all_tests = [p for p in paths.values() if is_test(p)]
    for fid in fids:
        src = paths[fid]
        if is_test(src):
            found.setdefault(src, "is a test")
            continue
        stem = posixpath.splitext(posixpath.basename(src))[0].lower()
        for t in all_tests:
            if test_subject(t) == stem:
                found.setdefault(t, f"named after {src}")
            elif (
                src.endswith(".go")
                and t.endswith("_test.go")
                and posixpath.dirname(t) == posixpath.dirname(src)
            ):
                found.setdefault(t, f"same Go package as {src}")
    return [{"path": p, "reason": r} for p, r in sorted(found.items())]


def _changed_paths(ix: Index, base: str) -> list[str]:
    if not ix.git:
        raise Fail("This project is not a git repository; pass the changed files with --path.", "bad_request")
    if base.startswith("-") or not re.fullmatch(r"[\w./@^~{}-]{1,200}", base):
        raise Fail("Invalid base revision.", "bad_request")
    has_head = (
        subprocess.run(
            ["git", "rev-parse", "--verify", "-q", "HEAD"], check=False, cwd=ix.root, capture_output=True
        ).returncode
        == 0
    )
    diff = ix._run_git("diff", "-z", "--name-only", base, "--") if has_head else b""
    untracked = ix._run_git("ls-files", "-z", "-o", "--exclude-standard")
    names = (diff + b"\0" + untracked).decode("utf-8", "surrogateescape").split("\0")
    return sorted({n for n in names if n})


def cmd_affected(ix: Index, a: argparse.Namespace, status: dict) -> dict:
    db = ix.db
    paths = dict(db.execute("SELECT id, path FROM files"))
    ids = {p: i for i, p in paths.items()}
    changed = [norm(p) for p in a.path] if a.path else _changed_paths(ix, a.base)
    start = {ids[p] for p in changed if p in ids}
    depth = max(1, min(a.depth, 10))
    closure = _reverse_closure(ix, start, depth)
    affected = [
        {"path": paths[fid], "distance": d, "via": paths[via]}
        for fid, (d, via) in sorted(closure.items(), key=lambda kv: (kv[1][0], paths[kv[0]]))
        if d > 0
    ]
    affected, clipped = _clip_list(affected, OUT_BUDGET // 3)
    tests = _tests_for(ix, start, paths)
    return {
        **status,
        "changed": changed,
        "not_indexed": [p for p in changed if p not in ids],
        "affected": affected,
        "tests": tests,
        "truncated": clipped,
    }


def cmd_tests(ix: Index, a: argparse.Namespace, status: dict) -> dict:
    fid = ix.file_id(a.path)
    paths = dict(ix.db.execute("SELECT id, path FROM files"))
    return {**status, "path": norm(a.path), "tests": _tests_for(ix, {fid}, paths)}


def cmd_dupes(ix: Index, a: argparse.Namespace, status: dict) -> dict:
    db = ix.db
    min_lines = max(3, min(a.min_lines, 500))
    groups = []
    rows = db.execute(
        """
        SELECT s.body_hash, s.name, f.path, s.line, s.end_line FROM symbols s JOIN files f ON f.id=s.file_id
        WHERE s.body_hash IN (
            SELECT body_hash FROM symbols WHERE body_hash != '' AND end_line - line + 1 >= ?
            GROUP BY body_hash HAVING COUNT(*) > 1)
        ORDER BY s.body_hash, f.path, s.line
        """,
        (min_lines,),
    ).fetchall()
    by_hash: dict[str, list[dict]] = defaultdict(list)
    for h, name, path, line, end in rows:
        by_hash[h].append({"name": name, "path": path, "line": line, "end_line": end})
    for members in by_hash.values():
        groups.append({"lines": members[0]["end_line"] - members[0]["line"] + 1, "members": members})
    groups.sort(key=lambda g: (-g["lines"] * len(g["members"]), g["members"][0]["path"]))
    files = [
        sorted(p.split("\0"))
        for (p,) in db.execute(
            "SELECT group_concat(path, char(0)) FROM files WHERE sha != '' AND lines >= ? GROUP BY sha HAVING COUNT(*) > 1",
            (min_lines,),
        )
    ]
    limit = max(1, min(a.max, 500))
    groups, clipped = _clip_list(groups[:limit])
    return {
        **status,
        "functions": groups,
        "files": files[:limit],
        "truncated": clipped or len(by_hash) > limit,
    }


def _area(path: str, depth: int) -> str:
    parts = path.split("/")[:-1]
    return "/".join(parts[:depth]) or "."


def cmd_architecture(ix: Index, a: argparse.Namespace, status: dict) -> dict:
    """Folders (to --depth levels) with what they hold, the imports between them, entry points and manifests."""
    db = ix.db
    depth = max(1, min(a.depth, 4))
    rows = db.execute("SELECT id, path, lang, lines, skipped FROM files").fetchall()
    defs = dict(db.execute("SELECT file_id, COUNT(*) FROM symbols GROUP BY file_id").fetchall())
    areas: dict[str, dict] = {}
    area_of: dict[int, str] = {}
    for fid, path, lang, lines, skipped in rows:
        ar = _area(path, depth)
        area_of[fid] = ar
        g = areas.setdefault(ar, {"path": ar, "files": 0, "languages": {}, "code_lines": 0, "definitions": 0,
                                  "tests": 0})  # fmt: skip
        g["files"] += 1
        if lang and not skipped:
            g["languages"][lang] = g["languages"].get(lang, 0) + 1
            if lang not in TEXT_LANGS:
                g["code_lines"] += lines or 0
                g["definitions"] += defs.get(fid, 0)
                g["tests"] += is_test(path)
    links: dict[tuple[str, str], int] = defaultdict(int)
    for src, dst in db.execute("SELECT DISTINCT src, dst FROM edges"):
        x, y = area_of.get(src), area_of.get(dst)
        if x and y and x != y:
            links[(x, y)] += 1
    paths = [r[1] for r in rows]
    ordered = sorted(areas.values(), key=lambda g: (-g["code_lines"], g["path"]))
    ordered, clipped = _clip_list(ordered, OUT_BUDGET // 3)
    deps = [{"from": x, "to": y, "imports": n} for (x, y), n in sorted(links.items(), key=lambda kv: -kv[1])]
    deps, clipped2 = _clip_list(deps, OUT_BUDGET // 4)
    return {
        **status,
        "areas": ordered,
        "dependencies": deps,
        "entry_points": [p for p in paths if ENTRY_POINTS.search(p) and not is_test(p)][:100],
        "manifests": [p for p in paths if posixpath.basename(p) in MANIFESTS][:100],
        "truncated": clipped or clipped2,
    }


# Chunks for semantic search: the server embeds them and keeps only the vectors (docs/CODEBASE_INTELLIGENCE.md).
CHUNK_LANGS_SKIP = {"toml", "yaml", "json", "ini"}  # configuration values can be secrets: never sent
CHUNK_LINES = 60
CHUNK_CHARS = 2500


def cmd_files(ix: Index, a: argparse.Namespace, status: dict) -> dict:
    """The files semantic search covers, with the hash of their content, a page at a time."""
    marks = ",".join("?" for _ in CHUNK_LANGS_SKIP)
    where = f"skipped = '' AND lang IS NOT NULL AND lang NOT IN ({marks})"
    total = ix.db.execute(f"SELECT COUNT(*) FROM files WHERE {where}", tuple(CHUNK_LANGS_SKIP)).fetchone()[0]
    rows = ix.db.execute(
        f"SELECT path, sha FROM files WHERE {where} ORDER BY path LIMIT ? OFFSET ?",
        (*CHUNK_LANGS_SKIP, max(1, min(a.limit, 5000)), max(0, a.offset)),
    ).fetchall()
    return {**status, "files": [[p, sha] for p, sha in rows], "total": total}


def _chunk(path: str, kind: str, name: str, lines: list[str], start: int, end: int) -> dict:
    body = lines[start - 1 : min(end, start + CHUNK_LINES - 1)]
    text = "\n".join(body)[:CHUNK_CHARS]
    label = f"{path}: {kind} {name}" if name else path
    full = f"{label}\n{text}"
    return {"path": path, "start_line": start, "end_line": min(end, start + len(body) - 1), "kind": kind,
            "name": name, "text": full, "hash": hashlib.sha1(full.encode("utf-8", "replace")).hexdigest()}  # fmt: skip


def chunks_for(ix: Index, path: str) -> tuple[str, list[dict]] | None:
    row = ix.db.execute("SELECT id, lang, skipped FROM files WHERE path=?", (path,)).fetchone()
    if not row or row[2] or not row[1] or row[1] in CHUNK_LANGS_SKIP:
        return None
    try:
        with open(os.path.join(ix.root, path), "rb") as f:
            raw = f.read(MAX_FILE + 1)
    except OSError:
        return None
    sha = hashlib.sha1(raw).hexdigest()
    lines = raw.decode("utf-8", "replace").split("\n")
    syms = ix.db.execute(
        "SELECT name, kind, line, end_line, depth FROM symbols WHERE file_id=? AND depth <= 1 ORDER BY line",
        (row[0],),
    ).fetchall()
    out: list[dict] = []
    covered: set[int] = set()
    for name, kind, line, end, depth in syms:
        if kind in ("key", "table", "constant") or (end == line and kind != "section"):
            continue  # one-liners go into the windows of loose code below
        if line in covered:  # inside a small definition that is already one chunk
            continue
        big = end - line + 1 > CHUNK_LINES
        if depth == 0 and big:
            # A large class or section: its head here; its methods or subsections get their own chunks.
            out.append(_chunk(path, kind, name, lines, line, line + 29))
            covered.update(range(line, line + 30))
        else:
            out.append(_chunk(path, kind, name, lines, line, end))
            covered.update(range(line, end + 1))
    # Code outside any definition (scripts, module-level setup): windows of the uncovered lines.
    loose = [i for i in range(1, len(lines) + 1) if i not in covered and lines[i - 1].strip()]
    runs: list[list[int]] = []
    for i in loose:  # runs of uncovered lines, split at definitions and at the chunk size
        if runs and i - runs[-1][-1] <= 3 and i - runs[-1][0] < CHUNK_LINES:
            runs[-1].append(i)
        else:
            runs.append([i])
    for run in [r for r in runs if len(r) >= 3][:8]:
        out.append(_chunk(path, "code", "", lines, run[0], run[-1]))
    return sha, out[:200]


def cmd_chunks(ix: Index, a: argparse.Namespace, status: dict) -> dict:
    files = []
    missing = []
    for p in (a.path or [])[:100]:
        res = chunks_for(ix, norm(p))
        if res is None:
            missing.append(p)
        else:
            files.append({"path": norm(p), "sha": res[0], "chunks": res[1]})
    files, clipped = _clip_list(files, OUT_BUDGET - 50_000)
    return {**status, "files": files, "missing": missing, "truncated": clipped}


def cmd_search(ix: Index, a: argparse.Namespace, status: dict) -> dict:
    words = [w for w in _words(a.query) if len(w) >= 2][:12]
    if not words:
        raise Fail("Give some words to search for.", "bad_query")
    limit = max(1, min(a.max, 200))
    cols = "s.name, s.kind, f.path, s.line, s.end_line, s.parent, s.signature"
    if ix.fts:
        match = " OR ".join(f'"{w}"*' for w in words)
        rows = ix.db.execute(
            f"SELECT {cols}, bm25(sym_fts, 1.0, 0.3) AS rank FROM sym_fts JOIN symbols s ON s.id = sym_fts.rowid"
            " JOIN files f ON f.id = s.file_id WHERE sym_fts MATCH ? ORDER BY rank LIMIT ?",
            (match, limit * 3),
        ).fetchall()

        # bm25 is lower-is-better; prefer definitions whose own name holds more of the words.
        def key(r):
            nw = set(_words(r[0]))
            in_name = sum(1 for w in words if any(x.startswith(w) for x in nw))
            return (-in_name, is_test(r[2]), r[7])

        rows = sorted(rows, key=key)[:limit]
    else:
        like = " OR ".join("lower(s.name) LIKE ?" for _ in words)
        rows = ix.db.execute(
            f"SELECT {cols} FROM symbols s JOIN files f ON f.id=s.file_id WHERE {like} ORDER BY length(s.name) LIMIT ?",
            [f"%{w}%" for w in words] + [limit],
        ).fetchall()
    return {**status, "query": a.query, "results": [sym_row(r) for r in rows]}


COMMANDS = {
    "update": cmd_update,
    "map": cmd_map,
    "symbol": cmd_symbol,
    "refs": cmd_refs,
    "deps": cmd_deps,
    "affected": cmd_affected,
    "tests": cmd_tests,
    "dupes": cmd_dupes,
    "search": cmd_search,
    "architecture": cmd_architecture,
    "files": cmd_files,
    "chunks": cmd_chunks,
}


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="repoindex")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add(name: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name)
        p.add_argument("--no-update", action="store_true", help="Answer from the index as it is.")
        p.add_argument("--budget-s", type=float, default=0.0, help="Stop updating after this many seconds.")
        return p

    add("update")
    p = add("map")
    p.add_argument("--path", default="")
    p.add_argument("--focus", action="append")
    p.add_argument("--max-chars", type=int, default=8000)
    p = add("symbol")
    p.add_argument("--name", required=True)
    p.add_argument("--kind", default="")
    p.add_argument("--max", type=int, default=50)
    p = add("refs")
    p.add_argument("--name", required=True)
    p.add_argument("--max", type=int, default=200)
    p = add("deps")
    p.add_argument("--path", required=True)
    p = add("affected")
    p.add_argument("--path", action="append")
    p.add_argument("--base", default="HEAD")
    p.add_argument("--depth", type=int, default=3)
    p = add("tests")
    p.add_argument("--path", required=True)
    p = add("dupes")
    p.add_argument("--min-lines", type=int, default=6)
    p.add_argument("--max", type=int, default=50)
    p = add("architecture")
    p.add_argument("--depth", type=int, default=2)
    p = add("files")
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--limit", type=int, default=5000)
    p = add("chunks")
    p.add_argument("--path", action="append")
    p = add("search")
    p.add_argument("--query", required=True)
    p.add_argument("--max", type=int, default=30)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if not os.path.isdir(ROOT):
            raise Fail("The project folder does not exist.", "not_found")
        ix = Index(ROOT)
        status = {"index": {"complete": ix._meta("complete") != "0"}}
        if not args.no_update:
            st = ix.update(args.budget_s)
            status = {"index": st}
        out(COMMANDS[args.cmd](ix, args, status))
    except Fail as e:
        out({"error": str(e), "code": e.code})
        return 2
    except sqlite3.OperationalError as e:
        out({"error": f"Code index error: {e}", "code": "index_error"})
        return 2
    except subprocess.TimeoutExpired:
        out({"error": "git took too long.", "code": "timeout"})
        return 2
    except OSError as e:
        out({"error": e.strerror or str(e), "code": "os_error"})
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
