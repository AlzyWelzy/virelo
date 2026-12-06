# Dependency licences: Python and npm

This lists Virelo's **direct** dependencies and their licences. Transitive
dependencies are covered by the SBOMs described in [SBOM.md](SBOM.md).
Container images are in [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md).

All licences below are compatible with distributing Virelo under
AGPL-3.0-or-later.

## Python (backend/pyproject.toml)

Version ranges come from `pyproject.toml`; locked versions from
`backend/uv.lock`. Licences come from each package's PyPI metadata for the
locked version (the `License-Expression` field, or the licence classifier
where that field is missing).

### Python runtime

| Package | Version range | Locked | Licence |
| --- | --- | --- | --- |
| fastapi | >=0.165,<0.166 | 0.165.1 | MIT |
| uvicorn[standard] | >=0.55,<0.56 | 0.55.0 | BSD-3-Clause |
| sqlalchemy[asyncio] | >=2.1,<2.2 | 2.1.9 | MIT |
| alembic | >=1.20,<1.21 | 1.20.1 | MIT |
| psycopg[binary,pool] | >=3.3,<3.4 | 3.3.9 | LGPL-3.0-only |
| pydantic | >=2.14,<2.15 | 2.14.4 | MIT |
| pydantic-settings | >=2.16,<2.17 | 2.16.4 | MIT |
| email-validator | >=2.4 | 2.4.0 | Unlicense |
| pydantic-ai-slim[openai,temporal,anthropic,google,mistral] | >=2.78,<2.79 | 2.78.0 | MIT |
| temporalio | >=1.37,<1.38 | 1.37.0 | MIT |
| redis | >=8.2,<9 | 8.2.0 | MIT |
| argon2-cffi | >=25.1 | 25.1.0 | MIT |
| pyotp | >=2.12 | 2.12.4 | MIT |
| cryptography | >=51 | 51.0.1 | Apache-2.0 OR BSD-3-Clause |
| httpx | >=0.29,<0.30 | 0.29.0 | BSD-3-Clause |
| typer | >=0.29,<0.30 | 0.29.3 | MIT |
| structlog | >=26.1 | 26.1.0 | MIT OR Apache-2.0 |
| prometheus-client | >=0.26 | 0.26.0 | Apache-2.0 AND BSD-2-Clause |
| sse-starlette | >=3.7,<3.8 | 3.7.1 | BSD-3-Clause |
| huggingface-hub | >=1.0 | 2.5.0 | Apache-2.0 |
| mcp (MCP server at /api/mcp) | ==2.3.0 | 2.3.0 | MIT |
| webauthn (py_webauthn, passkeys) | ==3.0.1 | 3.0.1 | BSD-3-Clause |
| pyjwt (OIDC ID-token verification) | ==2.15.1 | 2.15.1 | MIT |
| jinja2 (automation templates, sandboxed) | ==3.1.6 | 3.1.6 | BSD-3-Clause (its dependency markupsafe is BSD-3-Clause) |
| opentelemetry-api, opentelemetry-sdk, opentelemetry-exporter-otlp-proto-http | ==1.45.3 | 1.45.3 | Apache-2.0 |
| opentelemetry-instrumentation-fastapi, -httpx, -sqlalchemy | ==0.66b3 | 0.66b3 | Apache-2.0 |
| jsonschema | ==4.26.0 | 4.26.0 | MIT |
| regex | ==2026.12.2 | 2026.12.2 | Apache-2.0 AND CNRI-Python |
| websockets | ==17.4 | 17.4 | BSD-3-Clause |
| fonttools (brand-kit font checks, WOFF2 to TTF) | ==4.69.1 | 4.69.1 | MIT |
| brotli (WOFF2 decompression for fonttools) | ==1.2.1 | 1.2.1 | MIT |
| pillow (text overlays, watermarks, logo stamping; social image conversion) | ==13.0.0 | 13.0.0 | MIT-CMU |
| anthropic (bring-your-own-key provider client, off by default) | ==2.17.0 | 2.17.0 | Apache-2.0 |
| google-genai (bring-your-own-key provider client, off by default) | ==2.34.0 | 2.34.0 | Apache-2.0 |
| mistralai (bring-your-own-key provider client, off by default) | ==3.11.0 | 3.11.0 | Apache-2.0 |

Notes:

- **psycopg** is LGPL-3.0-only. Virelo uses it as an unmodified library,
  which the LGPL allows, and the LGPL is compatible with the AGPL. The
  `binary` extra ships `psycopg-binary`, which bundles `libpq` (PostgreSQL
  License) and OpenSSL (Apache-2.0).
- **webauthn** brings in `cbor2` (MIT), `pyasn1` and `pyasn1-modules`
  (BSD-2-Clause) and `pyOpenSSL` (Apache-2.0), all at the versions locked
  in `backend/uv.lock`.
- The optional extras pull in further packages (for example `openai` for
  `pydantic-ai-slim[openai]`, locked at 3.63.0, which is Apache-2.0). They
  are transitive; `backend/uv.lock` lists them all and the SBOM shows their
  licences.
- **mcp** adds these transitive packages, all MIT: `mcp-types`, `pyjwt`,
  `jsonschema`, `jsonschema-specifications`, `referencing`, `rpds-py` and
  `attrs` (`pywin32`, PSF-2.0, only on Windows).
- The client SDKs are separate packages. `sdk/python` depends on `httpx`
  (BSD-3-Clause) and `typer` (MIT), see `sdk/python/uv.lock`. `sdk/typescript`
  has no runtime dependencies; it builds with `typescript` (Apache-2.0) and
  `@types/node` (MIT).
- **jsonschema** is also a direct dependency (JSON schema checks in the
  evaluation lab), pinned to the version `mcp` already brings in, so it adds
  no new package. **regex** (regular-expression checks, used for its
  match timeout) is Apache-2.0 for the module, with parts derived from
  CPython's `re` under the CNRI Python licence; both are AGPL-compatible.
- **pillow** was already installed through `python-pptx`; it is a direct
  dependency (creative overlays; the social module converts and resizes images
  per platform), pinned to the locked version, so it adds no new package. Its
  licence is MIT-CMU (Historical Permission Notice and Disclaimer), a
  permissive licence compatible with the AGPL. The wheels bundle libjpeg-turbo,
  libpng, zlib, libtiff, libwebp, freetype and others under their own
  permissive licences (listed in Pillow's wheel `LICENSE` file).
- **anthropic, google-genai and mistralai** are the provider client libraries
  that Pydantic AI's `anthropic`, `google` and `mistral` extras use for the
  optional bring-your-own-key external providers
  ([docs/EXTERNAL_PROVIDERS.md](docs/EXTERNAL_PROVIDERS.md)). They are only
  used when an administrator has switched external providers on and a
  workspace has configured its own key; nothing calls them otherwise. They
  bring in these transitive packages: `google-auth`, `distro` and `tenacity`
  (Apache-2.0), `docstring-parser`, `eval-type-backport` and `jsonpath-python`
  (MIT), at the versions locked in `backend/uv.lock`.

### Python development only (not shipped in the image)

| Package | Version range | Locked | Licence |
| --- | --- | --- | --- |
| pytest | >=9 | 9.2.0 | MIT |
| pytest-asyncio | >=1.3 | 1.5.0 | Apache-2.0 |
| ruff | >=0.15 | 0.17.6 | MIT |
| hatchling (build backend) | any | not locked | MIT |

## npm (apps/web and apps/admin)

Both front-ends have identical dependency lists, except for the code editor and terminal packages marked "web only". Versions are exact pins from
`package.json`; licences are the `license` fields recorded in each
`package-lock.json` and confirmed in `node_modules/<name>/package.json`.

### npm runtime

| Package | Version | Licence |
| --- | --- | --- |
| next | 16.5.0 | MIT |
| react | 19.3.1 | MIT |
| react-dom | 19.3.1 | MIT |
| react-markdown | 10.1.0 | MIT |
| remark-gfm | 4.0.1 | MIT |
| qrcode | 1.5.4 | MIT |
| @xyflow/react (apps/web, automation editor) | 13.0.3 | MIT (pulls in @xyflow/system, zustand, classcat and react-compiler-runtime, MIT; d3-drag, d3-zoom, d3-selection and d3-interpolate, ISC) |
| @monaco-editor/react (web only) | 4.7.0 | MIT |
| monaco-editor (web only; its AMD build is served from `/monaco`) | 0.58.0 | MIT (bundles `marked` MIT, `dompurify` MPL-2.0 OR Apache-2.0, `@vscode/diff` MIT; notices shipped in `public/monaco/ThirdPartyNotices.txt`) |
| @xterm/xterm (web only) | 6.0.0 | MIT |
| @xterm/addon-fit (web only) | 0.11.0 | MIT |

### npm build and development

| Package | Version | Licence |
| --- | --- | --- |
| tailwindcss | 4.3.5 | MIT |
| @tailwindcss/postcss | 4.3.5 | MIT |
| typescript | 5.9.3 | Apache-2.0 |
| @types/node | 22.20.7 | MIT |
| @types/qrcode | 1.5.6 | MIT |
| @types/react | 19.3.3 | MIT |
| @types/react-dom | 19.3.0 | MIT |

### Transitive npm packages worth knowing about

Each lockfile has 248 packages. Most are MIT, ISC, Apache-2.0 or BSD. The
non-permissive or unusual ones are:

| Package | Licence | Notes |
| --- | --- | --- |
| `@img/sharp-libvips-*`, `@img/sharp-*` | LGPL-3.0-or-later (libvips), Apache-2.0 | Optional, platform-specific binaries pulled in by Next.js for image optimisation. LGPL dynamic library, used unmodified. |
| `lightningcss` and its platform binaries | MPL-2.0 | Build-time CSS tool used by Tailwind. File-level copyleft; not modified. |
| `caniuse-lite` | CC-BY-4.0 | Browser-support data used at build time. |
| `graceful-fs` | BlueOak-1.0.0 | Permissive. |

To list every npm package with its licence, run in `apps/web` or
`apps/admin`:

```sh
jq -r '.packages | to_entries[] | select(.key != "")
  | "\(.key | sub("^node_modules/"; ""))\t\(.value.version)\t\(.value.license)"' package-lock.json
```

## sandboxd (services/sandboxd/requirements.txt)

sandboxd is a separate service with its own hash-pinned requirements (installed with `--require-hashes`):
fastapi 0.165.1 (MIT), uvicorn 0.55.0 (BSD-3-Clause), websockets 17.4 (BSD-3-Clause), httpx 0.29.0
(BSD-3-Clause), pydantic 2.14.4 (MIT) and their dependencies (starlette BSD-3-Clause, anyio MIT, h11 MIT,
httpcore BSD-3-Clause, idna BSD-3-Clause, certifi MPL-2.0, sniffio MIT OR Apache-2.0, typing-extensions
PSF-2.0, annotated-types MIT, pydantic-core MIT, click BSD-3-Clause). Tests only: pytest 9.2.0 (MIT),
pytest-asyncio 1.5.0 (Apache-2.0).

## Code index in the sandbox image (services/sandbox-image/repoindex-requirements.txt)

The sandbox image installs, hash-pinned with `--require-hashes`, the tree-sitter parser library 0.27.0 (MIT)
and these tree-sitter grammars, all MIT: python 0.25.0, javascript 0.25.0, typescript 0.23.2, go 0.25.0,
rust 0.24.2, java 0.23.5, c 0.24.2, cpp 0.23.4, ruby 0.23.1, php 0.25.2, c-sharp 0.24.0, bash 0.25.1. They are
used by `repoindex.py` ([docs/CODEBASE_INTELLIGENCE.md](docs/CODEBASE_INTELLIGENCE.md)).

## Speech service Qwen3 environment (services/speech/requirements-qwen.txt)

Installed into `/opt/qwen` in the speech image, exact versions, next to the main speech environment (whose
torch, numpy and other packages it shares). Direct: qwen-tts 0.1.1 (Apache-2.0), qwen-asr 0.0.6 (Apache-2.0,
installed without its dependencies; the ones it uses are listed here), transformers 4.57.3
(Apache-2.0), accelerate 1.12.0 (Apache-2.0), librosa 1.0.1 (ISC), soundfile 0.14.0 (BSD-3-Clause), sox 1.5.0
(BSD-3-Clause), einops 0.8.2 (MIT), onnxruntime 1.32.0 (MIT, shared with the main environment). Their
dependencies: tokenizers 0.22.2, huggingface-hub 0.36.2, msgpack 1.2.4 (Apache-2.0); numba 0.68.1, scipy 1.18.1,
scikit-learn 1.9.1, pooch 1.9.0, psutil 7.2.2, pycparser 3.12, threadpoolctl 3.8.0, lazy-loader 0.6
(BSD-3-Clause); decorator 5.3.2 (BSD-2-Clause); llvmlite 0.50.0 (BSD-2-Clause AND Apache-2.0 WITH
LLVM-exception); narwhals 2.30.0, platformdirs 4.14.9 (MIT); cffi 2.1.1 (MIT-0); soxr 1.2.0
(LGPL-2.1-or-later). Licences were read from the installed packages' metadata.
