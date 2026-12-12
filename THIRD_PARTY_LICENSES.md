# Third-party licences: container images and host software

Virelo's own code is AGPL-3.0-or-later (see [LICENSE](LICENSE)). The stack in
[compose.yaml](compose.yaml) runs the third-party container images below,
unmodified, as separate programs. Each keeps its own licence. Virelo does not
redistribute these images; Docker pulls them from their publishers when you
install.

Licences were checked against each upstream source repository (its `LICENSE`
or `COPYING` file) when this file was written. An image also contains an
operating-system base layer (Debian, Ubuntu or Alpine packages) whose packages
carry their own licences; generate an SBOM to see them all (see
[SBOM.md](SBOM.md)).

Python and npm libraries are listed in
[DEPENDENCY_LICENSES.md](DEPENDENCY_LICENSES.md). Model weights are listed in
[MODEL_LICENSES.md](MODEL_LICENSES.md).

The optional bring-your-own-key external providers add three Python client
libraries, all Apache-2.0: `anthropic` 2.17.0, `google-genai` 2.34.0 and
`mistralai` 3.11.0 (details in DEPENDENCY_LICENSES.md). They are libraries, not
services: Virelo runs no proxy and ships no provider key, and they are only used
after an administrator enables external providers and a workspace adds its own
key ([docs/EXTERNAL_PROVIDERS.md](docs/EXTERNAL_PROVIDERS.md)).

## Images used by the stack (compose.yaml)

| Service | Image (tag pinned in compose.yaml) | Upstream project | Licence |
| --- | --- | --- | --- |
| socket-proxy | `tecnativa/docker-socket-proxy:v0.4.2` | Tecnativa/docker-socket-proxy | Apache-2.0 (the image runs HAProxy, which is GPL-2.0-or-later with exceptions for its headers) |
| traefik | `traefik:v3.8.0` | traefik/traefik | MIT |
| postgres | `pgvector/pgvector:1.0.0-pg19-bookworm` | pgvector/pgvector, PostgreSQL | PostgreSQL License (both pgvector and PostgreSQL) |
| valkey | `valkey/valkey:9.2-alpine` | valkey-io/valkey | BSD-3-Clause |
| seaweedfs | `chrislusf/seaweedfs` (`SEAWEEDFS_VERSION`, default `4.56`) | seaweedfs/seaweedfs | Apache-2.0 |
| temporal-schema, temporal-namespace | `temporalio/admin-tools:1.32.2` | temporalio/temporal, temporalio/cli | MIT |
| temporal | `temporalio/server:1.32.2` | temporalio/temporal | MIT |
| temporal-ui | `temporalio/ui:2.59.0` | temporalio/ui | MIT |
| llm (GPU profile) | `vllm/vllm-openai` (`VLLM_VERSION`, default `v0.34.0`) | vllm-project/vllm | Apache-2.0 (see note on CUDA below) |
| llm-cpu (CPU profile) | `ghcr.io/ggml-org/llama.cpp` (`LLAMACPP_VERSION`, default `server-b12973`) | ggml-org/llama.cpp | MIT |
| embed, rerank (GPU profile); embed-cpu, rerank-cpu (CPU profile) | `ghcr.io/huggingface/text-embeddings-inference` (`TEI_GPU_VERSION`, chosen by the installer for the GPU's architecture, default `89-1.10.0`; `TEI_CPU_VERSION`, default `cpu-1.10.0`) | huggingface/text-embeddings-inference | Apache-2.0 (GPU image: see note on CUDA below) |
| searxng | `searxng/searxng` (`SEARXNG_VERSION`, default `2026.12.3-44427d4a8`) | searxng/searxng | **AGPL-3.0-or-later** |
| comfyui (GPU profile) | `virelo/comfyui:0.47.2`, built from `services/comfyui` | Comfy-Org/ComfyUI v0.47.2 | **GPL-3.0** (see note below) |
| speech (GPU profile) | `virelo/speech:0.1.0`, built from `services/speech` | hexgrad/kokoro, SYSTRAN/faster-whisper, OpenNMT/CTranslate2, QwenLM/Qwen3-TTS (`qwen-tts`), QwenLM/Qwen3-ASR (`qwen-asr`) | Apache-2.0 (kokoro, qwen-tts, qwen-asr), MIT (faster-whisper, CTranslate2, misaki); the image also contains espeak-ng (**GPL-3.0-or-later**) and python-soxr (**LGPL-2.1-or-later**, see note below) |
| prometheus | `prom/prometheus:v3.16.0` | prometheus/prometheus | Apache-2.0 |
| node-exporter | `prom/node-exporter:v1.13.1` | prometheus/node_exporter | Apache-2.0 |
| dcgm-exporter (GPU profile) | `nvidia/dcgm-exporter` (`DCGM_EXPORTER_VERSION`, default `4.10.0`) | NVIDIA/dcgm-exporter, NVIDIA/DCGM | Apache-2.0 (see note on CUDA below) |
| loki | `grafana/loki:3.7.9` | grafana/loki | **AGPL-3.0-only** (some subdirectories are Apache-2.0, per upstream `LICENSING.md`) |
| alloy | `grafana/alloy:v1.22.0` | grafana/alloy | **Apache-2.0** |
| sandbox-socket-proxy | `wollomatic/socket-proxy:1.14.0` (pinned by digest) | wollomatic/socket-proxy | MIT |
| grafana | `grafana/grafana:13.0.14` | grafana/grafana | **AGPL-3.0-only** (some packages are Apache-2.0, per upstream `LICENSING.md`) |
| tempo | `grafana/tempo:3.1.1` | grafana/tempo | **AGPL-3.0-only** (some packages are Apache-2.0, per upstream `LICENSING.md`) |
| recovery-proxy | `haproxy:3.2.28-alpine` | haproxy/haproxy (Docker official image) | GPL-2.0-or-later (with exceptions for its headers); runs unmodified with a Virelo configuration file |

Notes:

- **Grafana, Loki and Tempo are AGPL-3.0.** Virelo runs them unmodified and only
  supplies configuration files (`infrastructure/monitoring/`). If you modify
  Grafana, Loki or Tempo themselves and let others use them over a network, the AGPL
  obliges you to offer your modified source, as it does for Virelo.
- **ComfyUI is GPL-3.0.** Virelo builds it unmodified from the pinned v0.47.2
  release tarball (SHA-256 checked in `services/comfyui/Dockerfile`) and runs it
  as a separate program that the worker talks to over HTTP; Virelo does not
  link to or import ComfyUI code. Its Comfy-Org pip packages (`comfy-aimdo`,
  `comfyui-frontend-package`, `comfyui-embedded-docs`) are GPL-3.0 as well; its
  other dependencies are MIT, BSD or Apache-2.0. If you redistribute the built
  image, the GPL obliges you to offer ComfyUI's source (the upstream tarball).
- **espeak-ng** (GPL-3.0-or-later) is bundled in the speech image through the
  `espeakng-loader` package; Kokoro's phonemizer loads it as a fallback for
  words its English dictionary lacks and for non-English text. The speech
  service's own code is AGPL-3.0-or-later, which is compatible.
- **Qwen3-TTS and Qwen3-ASR** run in their own Python environment inside the speech image (`/opt/qwen`, from
  `services/speech/requirements-qwen.txt`): `qwen-tts` 0.1.1 and `qwen-asr` 0.0.6 (Apache-2.0) with
  transformers 4.57.3,
  accelerate 1.12.0, tokenizers 0.22.2, huggingface-hub 0.36.2 and msgpack (Apache-2.0); librosa (ISC);
  numba, scipy, scikit-learn, soundfile, sox, pooch, psutil, pycparser, threadpoolctl, lazy-loader
  (BSD-3-Clause); decorator (BSD-2-Clause); llvmlite (BSD-2-Clause and Apache-2.0 WITH LLVM-exception);
  einops, narwhals, platformdirs (MIT); cffi (MIT-0); and **soxr** (python-soxr with libsoxr,
  LGPL-2.1-or-later), which librosa uses for resampling. It is loaded as an unmodified shared library, which
  the LGPL allows in an AGPL program.
- **SearXNG is AGPL-3.0-or-later** and runs unmodified with Virelo's settings
  file (`services/searxng/`).
- **Grafana Alloy is Apache-2.0, not AGPL.** Its upstream repository's
  `LICENSE` file is the Apache License 2.0.
- **pgvector and PostgreSQL** both use the PostgreSQL License, a permissive
  BSD/MIT-style licence. GitHub reports it as `NOASSERTION` because it is not
  in GitHub's licence list; the text was read directly.
- **CUDA.** The vLLM and DCGM exporter images include NVIDIA CUDA libraries,
  which are distributed under NVIDIA's own licence terms (the CUDA EULA), not
  under an open-source licence. Virelo does not redistribute them. CPU mode
  (llama.cpp) needs no CUDA.
- **PyTorch** inside the vLLM image is BSD-3-Clause.
- **SeaweedFS** is pinned to `4.56` (override with `SEAWEEDFS_VERSION`).

## Base images of Virelo's own images (Dockerfiles)

| Image built | Dockerfile | Base images | Licence of base |
| --- | --- | --- | --- |
| `virelo/backend:local` (api, worker, migrate) | `backend/Dockerfile` | `python:3.12-slim` (Debian), plus the `uv` binary copied from `ghcr.io/astral-sh/uv:latest` | Python: PSF-2.0. Debian packages: various. uv: MIT OR Apache-2.0. Dockerfile sources (docker-library/python): MIT |
| `virelo/web:local` | `apps/web/Dockerfile` | `node:22-alpine` | Node.js: MIT. Alpine packages: various. Dockerfile sources (nodejs/docker-node): MIT |
| `virelo/admin:local` | `apps/admin/Dockerfile` | `node:22-alpine` | as above |
| `virelo/recovery:local` | `services/recovery/Dockerfile` | `python:3.12.16-slim-trixie` (Debian), standard library only | Python: PSF-2.0. Debian packages: various |
| `virelo/sandboxd:local` | `services/sandboxd/Dockerfile` | `python:3.12.16-slim-trixie` (Debian) | Python: PSF-2.0. Debian packages: various |
| `virelo/sandbox-dev:local` (code sandboxes) | `services/sandbox-image/Dockerfile` | `debian:trixie-20261123-slim` (pinned by digest) | Debian packages: various (see below) |

The sandbox image installs Debian's `git`, `git-lfs`, `openssh-client`, `python3` (with `pip`, `venv`,
`pytest`), `nodejs`, `npm`, `build-essential`, `ripgrep`, `fd-find`, `jq`, `tini`, `curl`, `wget`, editors and
archive tools. They are separate programs used unmodified, under their own licences (GPL-2.0 for git, PSF-2.0
for Python, MIT for Node.js and ripgrep, GPL-3.0 for GCC, and so on); run `syft virelo/sandbox-dev:local` for
the full list. The project templates in `services/sandbox-image/templates/` are licensed 0BSD so that code
people build from them carries no obligations from Virelo.

The backend image also installs these Debian packages: `aria2` (GPL-2.0-or-later,
used as a separate program for parallel model downloads), `ca-certificates`
(certificate data MPL-2.0, scripts GPL-2.0-or-later), `curl` (curl licence,
MIT-style), `ffmpeg` (Debian's build: GPL-2.0-or-later as a whole because it is
built with GPL parts such as libx264; the FFmpeg libraries are LGPL-2.1-or-later;
run as a separate program by the video renderer, see docs/CREATIVE.md) and
`fonts-dejavu-core` (Bitstream Vera licence plus public-domain changes; the
default font for captions and text overlays).

## Software that install.sh puts on the host

`install.sh` installs these from their publishers' package repositories. They
are not part of Virelo.

| Software | Licence | When |
| --- | --- | --- |
| Docker CE / Moby (or the distribution's `docker.io`) and Docker Compose | Apache-2.0 | Always, if Docker is missing |
| NVIDIA driver (`nvidia-driver-*-server-open`) | Open kernel modules: dual MIT/GPL-2.0. User-space libraries: NVIDIA proprietary licence | Only with `--install-nvidia-driver`, and never over an existing driver |
| NVIDIA Container Toolkit | Apache-2.0 | GPU mode only |
| gVisor (`runsc`) | Apache-2.0 | Always (used for code sandboxes, planned for M5) |
| restic | BSD-2-Clause | Installed by `backup.sh` on first use |
| cosign (sigstore/cosign, pinned release binary, checksum-verified) | Apache-2.0 | Only with `install.sh`/`update.sh --use-release`, to verify release image signatures |
| `ubuntu:24.04` and `alpine:3` images | Ubuntu / Alpine package licences | Pulled only to test GPU access and gVisor during install and by `doctor.sh` |

## What to check before you redistribute

If you only run Virelo, nothing here restricts you. If you build and publish
your own images that bundle these components, you must follow each
component's licence, including the AGPL for Grafana and Loki and NVIDIA's
terms for CUDA.
