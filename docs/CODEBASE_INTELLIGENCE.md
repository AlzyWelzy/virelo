# Codebase intelligence

Virelo keeps an index of each code project so that the coding agent, and anyone using the API, can find
their way around a project without reading all of it: an outline of the project, where a name is defined and
used, what a file imports and what imports it, which files and tests a change affects, duplicated code, and
search by name or by meaning. Agents retrieve what the task needs instead of having the whole repository put
into their prompt.

## How it works

```
 API / coding agent ──▶ sandboxd ──▶ project sandbox (gVisor, no network)
                                       python3 -I /usr/local/lib/virelo/repoindex.py <command>
                                         ├─ git ls-files, .gitignore, .vireloignore
                                         ├─ tree-sitter (pinned grammars, MIT)
                                         └─ SQLite index in /workspace/.git/virelo/index.sqlite
 semantic search: API ──▶ chunks from the sandbox ──▶ embedding model (BGE-M3) ──▶ code_chunks (PostgreSQL,
                  vectors only) ──▶ nearest chunks + name search, fused ──▶ reranker ──▶ results
```

- **The index lives in the project's sandbox.** `repoindex.py` runs there like the file helper, as the
  sandbox user, without network access. Its SQLite file is under `.git/virelo/`, which git does not track
  and which is removed with the project.
- **Incremental.** Every command first brings the index up to date. It lists the files, re-reads only those
  whose size or modification time changed (and re-parses them only when their content hash changed), and drops
  deleted ones. On Virelo's own repository (869 files, about 12,000 definitions) the reference server indexes
  everything in 5.4 s inside gVisor, and an up-to-date check takes 0.1 to 0.25 s; after an edit to two files
  the update took 0.4 s.
- **Time budget.** A call stops indexing a little before its time limit, keeps what it has done (files are
  written 200 at a time), and answers from that; the answer says how many files are still to do, and the
  next call continues.
- **What is read.** Files from `git ls-files` (tracked and untracked, minus what `.gitignore` excludes),
  minus what the project's `.vireloignore` excludes (same syntax as `.gitignore`), in the languages below.
  Never read: files over 1 MB, binary files, and files that usually hold secrets (`.env` and `.env.*` except
  `.env.example`, `*.pem`, `*.key`, `id_rsa*` and the like, `.npmrc`, `.pypirc`, `.netrc`,
  `credentials*.json`, `*.tfstate`, `secrets.*`), or any file containing a private key block.
- **What is stored.** Names, kinds and line numbers of definitions, the first line of each definition, the
  identifiers each line uses, and the imports. File contents are not stored. For configuration files only
  key names are kept, never values.

## Languages

| Language | Definitions | Imports resolved to files |
| --- | --- | --- |
| Python | classes, functions, methods | relative imports; absolute ones from the nearest folder that holds the package, else anywhere in the project |
| JavaScript, TypeScript, TSX | classes, functions, methods, interfaces, type aliases, enums | relative imports (with extension, `index` and `.js`→`.ts` resolution); not `tsconfig` path aliases or packages |
| Go | types, functions, methods | packages under the module path in `go.mod` (all files of the package except tests) |
| Rust | structs, enums, traits, functions, methods | `mod x;` and `use crate::/super::/self::` paths |
| Java | classes, interfaces, methods | `import a.b.C` (and `a.b.*`) by path |
| C, C++ | functions (prototypes too), structs, classes | `#include "…"` relative to the file, then by path |
| Ruby | classes, modules, methods | `require_relative`; `require` under `lib/` |
| PHP | classes, interfaces, functions, methods | `require`/`include` paths; `use A\B\C` by PSR-4-style path |
| C# | classes, interfaces, structs, records, enums, methods, properties, namespaces | not resolved (namespaces do not map to files) |
| Bash | functions | `source` / `.` with a literal path |
| Markdown | headings (sections, nested) | — |
| TOML, YAML, JSON, INI | key names (two levels; never values) | — |

Definitions come from the grammars' tag queries (tree-sitter 0.27, grammars pinned in
`services/sandbox-image/repoindex-requirements.txt`). There is no type information: references are matched by
name, so unrelated things with the same name are listed together, and imports are resolved by the rules in
the table (dynamic imports, plugin systems and build-tool aliases are not followed). No language server is
used.

## Commands and what they answer

| Command | Answer |
| --- | --- |
| `map [--path P] [--focus F …] [--max-chars N]` | The most-used files first (ranked by how many files import them and use their top-level names), each with its definitions as an indented outline, within a character budget. `--focus` puts the given files and their neighbours first. |
| `architecture [--depth N]` | Folders to N levels with their languages, lines of code, definitions and tests; the imports between folders; entry points (`main.*`, `__main__.py`, `manage.py`, `index.ts` …) and build files (`pyproject.toml`, `package.json`, `go.mod`, `Dockerfile` …). |
| `symbol --name N [--kind K]` | Where N is defined (exact name first, then the same name in another case). |
| `refs --name N` | Its definitions, then every line that uses the name, with the line's text. |
| `deps --path F` | What F imports (and which project file each import resolved to) and which files import F. |
| `affected [--path F …] [--base REF] [--depth N]` | Files that depend on the changed files (default: the uncommitted changes and untracked files against `HEAD`), through how many imports and via which file, and the tests that cover them. |
| `tests --path F` | Tests for F: tests that import it directly or through other files, tests named after it (`test_x.py`, `x_test.go`, `x.test.ts`, `XTest.java` …), and Go tests in the same package. |
| `dupes [--min-lines N]` | Functions and methods with the same tokens (comments, layout and their own name ignored) and files with identical content. Renamed variables make code different. |
| `search --query Q` | Definitions whose name or path contain the words (camelCase and snake_case are split), names first, tests last. |
| `files`, `chunks --path F …` | For semantic search (below). |

## Semantic search

`GET /code/projects/{id}/index/semantic?q=…` and the agent's `search_code_by_meaning` find code by what it
does ("where are passwords hashed") rather than by its words:

1. **Chunks.** The index cuts each code or documentation file into chunks: one per function, class, method or
   section (large classes and sections give their first 30 lines; their members get their own chunks), plus runs
   of code outside any definition. Configuration files are not chunked, because their values can be secrets.
2. **Vectors.** The API embeds the chunks with the server's embedding model (BGE-M3, the same service as the
   knowledge base) and stores the vectors with the chunk's place (path, lines, name, kind, the file's content
   hash) in `code_chunks`. The text is not stored; it is read from the sandbox when a search needs it. Only
   files whose content hash changed are embedded again. A search embeds for at most 45 s (the agent's, 50 s;
   `POST /index/semantic`, 60 s) and reports how many files are left; a project is capped at 30,000 chunks.
   On the reference server Virelo's repository gives 8,395 chunks, embedded in 56 s (BGE-M3 on one L4); the
   first search of a project that size therefore answers from part of it and says so, and later searches
   cover the rest.
3. **Hybrid ranking.** The nearest chunks by cosine distance (exact search within the project) and the name
   search above are combined by reciprocal rank fusion. The best 24 are ordered by the reranker
   (bge-reranker-v2-m3) against the current text.

Without the embedding service the search falls back to the name search and says so; without the reranker it
keeps the fused order.

`code_chunks` has row-level security like the other workspace tables. Any member of the workspace, viewers
included, may read the rows and add or remove them (a viewer's search brings them up to date). Nobody can
change a row in place, and a row can only point at a project of its own workspace.

## Agent tools

The coder specialist ([CODING.md](CODING.md)) gets these read tools. They work for viewers too.

| Tool | Uses |
| --- | --- |
| `repo_map(focus?, path?)` | the folder overview (without `focus`/`path`) and the ranked outline |
| `search_code_by_meaning(query)` | semantic search |
| `find_symbol(name)` | `symbol`, then `search` for similar names when nothing matches exactly |
| `find_references(name)` | `refs` |
| `file_dependencies(path)` | `deps` |
| `affected_files(paths?)` | `affected` (default: the uncommitted changes) |

Their output is marked as untrusted project content, like the other coding tools.

## API

All under `/api/code/projects/{id}`, with the session cookie or an API key, for any workspace role. Rate limit:
120 calls a minute per user.

| Method | Path | Parameters |
| --- | --- | --- |
| POST | `/index` | bring the index up to date; returns counts per language, skipped files and totals |
| GET | `/index/map` | `path`, `focus` (repeatable), `max_chars` (500–60,000) |
| GET | `/index/architecture` | `depth` (1–4) |
| GET | `/index/symbol` | `name`, `kind`, `limit` |
| GET | `/index/references` | `name`, `limit` |
| GET | `/index/dependencies` | `path` |
| POST | `/index/affected` | `{paths?, base?: "HEAD", depth?: 3}` |
| GET | `/index/tests` | `path` |
| GET | `/index/duplicates` | `min_lines` (3–500), `limit` |
| GET | `/index/search` | `q`, `limit` |
| POST | `/index/semantic` | embed changed files (up to a minute); returns `{files, pending, embedded_now, complete}` (`embedded_now` counts chunks) |
| GET | `/index/semantic` | `q`, `limit` (1–50) |

Every answer has an `index` object (`complete`, `pending`, files parsed in this call); paths outside the
project answer 400 and files that are not indexed 404.

## Testing

- `services/sandbox-image/tests/test_repoindex.py` (CI job *Sandbox helpers*): every language above, import
  resolution, tests and affected files, incremental updates, the time budget, ignored, secret, binary and large
  files, configuration keys without values, the architecture overview, errors.
- `backend/tests/unit/test_coding_tools.py` and `test_code_search.py`: the agent tools' arguments (values are
  always passed as `--name=value`, so a value starting with `-` is never read as an option), fusion,
  reranking and the fallbacks.
- `tests/sql/rls_coding.sql`: `code_chunks` isolation between workspaces, viewers, no updates.
- `backend/tests/e2e/test_code_index.py`: the whole path on a running server (real sandbox, embedding model,
  reranker), including re-embedding a changed file and dropping a deleted one. With
  `VIRELO_E2E_INDEX_REPO=<https URL>` it also clones a real repository into a project and times each step.
  On the reference server with Virelo's own repository: clone 8.1 s, index 5.4 s, up-to-date check 0.24 s,
  repository map 0.28 s, embedding 8,395 chunks 56 s, a search by meaning 3.2 s through the public route.
  "Where are passwords checked at login" found the passkey and password login handlers and their tests.

## Not covered

- No language server: no type-aware references, go-to-implementation or call hierarchies.
- Kotlin, Swift, Scala, Lua, Elixir and other languages without a grammar in the image are not indexed (their
  files are still searchable as text with `search_code`).
- The `virelo acp` agent on a developer's own computer does not use this index; it reads files through the
  editor.
