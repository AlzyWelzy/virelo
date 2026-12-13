# GPU setup

How Virelo uses NVIDIA GPUs: the driver, the container toolkit with CDI,
which service runs on which GPU, and how much GPU memory each model needs.
Without an NVIDIA GPU, see [CPU_SETUP.md](CPU_SETUP.md).

Verified hardware: 2× NVIDIA L4 (24 GB each) on Ubuntu 26.04
([IMPLEMENTATION_STATUS.md](../IMPLEMENTATION_STATUS.md)). Other GPUs, and
single-GPU machines, are expected to work within the limits below but have
not been tested.

## Overview

| Layer | Who installs it | Notes |
| --- | --- | --- |
| NVIDIA driver (host) | You, or `install.sh --install-nvidia-driver` on Ubuntu | An existing driver is never replaced |
| CUDA | Nobody on the host | CUDA comes inside the container images (vLLM, Text Embeddings Inference) |
| NVIDIA Container Toolkit | `install.sh` | Configured for CDI |
| GPU assignment | `compose.yaml` + `virelo.env` | `devices: ["nvidia.com/gpu=<index>"]` |

## 1. The driver

`install.sh` looks for NVIDIA hardware with `lspci` (vendor `10de`). With a
GPU present (and no `--cpu-only`):

| Situation | What the installer does |
| --- | --- |
| A driver is loaded (`nvidia-smi` works) | Keeps it and prints its version. |
| A driver package (`nvidia-driver-*`) is installed but not loaded | Stops: "Reboot, or fix it yourself; Virelo never replaces an existing driver." |
| No driver, no `--install-nvidia-driver` | Stops: "GPU found but no driver." Re-run with `--install-nvidia-driver`, or use `--cpu-only`. |
| No driver, `--install-nvidia-driver`, Ubuntu | Installs `ubuntu-drivers-common`, the kernel headers and `dkms`, then the newest `nvidia-driver-<version>-server-open` package the OS offers (with the matching `nvidia-utils-<version>-server`), and exits with code 3 asking for a reboot. |
| No driver, `--install-nvidia-driver`, Debian | Stops: automatic driver install is Ubuntu only. Install the driver yourself, then re-run. |

```sh
sudo ./install.sh --install-nvidia-driver --public-url https://virelo.example.org --admin-email admin@example.org
sudo reboot
sudo ./install.sh --install-nvidia-driver --public-url https://virelo.example.org --admin-email admin@example.org
```

To choose the package yourself, add `--driver-package NAME`, for example
`--driver-package nvidia-driver-580-server-open`.

Notes:

- The installed driver is an open kernel module built with DKMS. If **Secure
  Boot** is on, the module must be enrolled (MOK) before it loads; the
  installer does not handle this.
- When the driver packages are upgraded later (for example by unattended
  upgrades), `nvidia-smi` reports "Driver/library version mismatch" until you
  reboot. GPU containers fail in the meantime.
- After installing or changing a driver yourself, re-run `sudo ./install.sh`
  (with your usual flags) so the toolkit and CDI are checked again.

## 2. NVIDIA Container Toolkit and CDI

`install.sh` installs `nvidia-container-toolkit` from NVIDIA's package
repository and hands GPUs to containers through **CDI** (Container Device
Interface), NVIDIA's current method:

- When the toolkit has the `nvidia-cdi-refresh` service (current toolkits),
  it enables it. The service writes the CDI specification
  `/var/run/cdi/nvidia.yaml` at boot and when the driver changes. If Docker
  still does not list `nvidia.com/gpu=all`, the installer generates that same
  file with `nvidia-ctk cdi generate` and restarts Docker.
- Older toolkits have no refresh service. Then the installer writes
  `/etc/cdi/nvidia.yaml` instead, because `/var/run` is emptied at every boot.
  Regenerate it after a driver update:
  `sudo nvidia-ctk cdi generate --output=/etc/cdi/nvidia.yaml && sudo systemctl restart docker`.
- `doctor.sh` checks both paths (check `cdi`). It warns when both files exist
  on a machine with the refresh service, because the `/etc/cdi` copy goes
  stale after a driver update. Its fix hint names the path that applies to
  your toolkit.
- It tests GPU access with
  `docker run --rm --device nvidia.com/gpu=all ubuntu:24.04 nvidia-smi -L`.
  `doctor.sh` runs the same test (check `gpu-containers`).

Containers ask for GPUs by CDI name in `compose.yaml`, for example
`devices: ["nvidia.com/gpu=0"]`. Virelo does not use `docker run --gpus`,
the `nvidia` runtime, or `deploy.resources.reservations.devices`.

```sh
docker info | grep -i cdi           # CDI spec directories and the nvidia.com/gpu devices Docker found
nvidia-smi -L                       # the GPU indexes the names refer to
```

Problems: [TROUBLESHOOTING.md](TROUBLESHOOTING.md#gpus-and-cdi).

## 3. Which GPU runs what

| Service | GPU | Set by |
| --- | --- | --- |
| `llm` (vLLM, the chat model) | one GPU, default `0` | `VIRELO_LLM_GPU` |
| `embed` (BGE-M3), `rerank` (bge-reranker-v2-m3) | one GPU, default `1` in `compose.yaml` | `VIRELO_MEDIA_GPU` |
| `comfyui` (images, video), `speech` (Kokoro, Whisper; Qwen3-TTS and Qwen3-ASR on demand) | the media GPU | `VIRELO_MEDIA_GPU` |
| `dcgm-exporter` (GPU metrics) | all | |

`install.sh` (and `update.sh`, which runs it) sets these on **every run**,
because GPUs can be added or removed:

| Setting | File | Value |
| --- | --- | --- |
| `VIRELO_MEDIA_GPU` | `virelo.env` | `1` with two or more GPUs, `0` with one. An index the machine does not have is always corrected to `0`. |
| `TEI_GPU_VERSION` | `virelo.env` | The embeddings image for the media GPU's architecture ([below](#embedding-and-reranking-images)) |
| `VIRELO_LLM_GPU_MEMORY` | `llm.env` | The language model's share of GPU 0 ([below](#one-gpu)) |
| `COMFYUI_RESERVE_VRAM` | `virelo.env` | GB ComfyUI leaves free on its GPU: `8` on a separate media GPU, `1` on a shared one |

A value you change by hand is kept: the installer remembers the value it
chose last time (as `<NAME>_AUTO` in `virelo.env`), and if the current value
differs, it leaves it alone and prints what it would have chosen. It does not
set `VIRELO_LLM_GPU`; the default `0` applies. It also records
`VIRELO_GPU_COUNT` and `VIRELO_PROFILES=gpu`.

To move a service to another GPU, edit `virelo.env` and restart:

```sh
sudoedit /srv/virelo/config/virelo.env     # e.g. VIRELO_LLM_GPU=1 and VIRELO_MEDIA_GPU=0
./infrastructure/install/stack.sh up
```

Use indexes that `nvidia-smi -L` shows. A non-existent index stops the
service with an unresolvable CDI device error.

### Two or more GPUs (verified)

GPU 0 runs vLLM with `VIRELO_LLM_GPU_MEMORY=0.90`: vLLM reserves 90 % of that
GPU's memory up front, for the weights and the KV cache. GPU 1 runs the
embedding and reranking models, speech and ComfyUI. GPUs beyond the second
are not used.

### One GPU

Verified on the reference server with one L4 (24 GB) in use, on 2026-12-13. With one GPU, everything shares
GPU 0 (`VIRELO_MEDIA_GPU=0`) and autocomplete is turned off (it needs a second GPU). The installer sizes the
language model's share from a budget for the other services: embeddings and reranking 3.5 GB, speech 3 GB
(loaded at start), and 1.5 GB so ComfyUI can run models that it mostly offloads to system memory. The share is
capped at 0.90.

`llm.env` states what the language model needs (`VIRELO_LLM_VRAM_GB`). If the share is too small for that,
the installer gives the language model what it needs as long as embeddings and reranking still fit, and warns
that image, video and speech jobs will be slow or fail with out-of-memory errors. If even that does not fit,
it warns that the language model will not start.

**24 GB cards (L4, RTX 4090).** The default (`gpt-oss-20b` with 64k context, 19.5 GB) does not fit next to
the other services: on the L4 the embedding models could not start and the stack never became healthy. A new
install on such a card therefore writes compact settings into `llm.env`:

```sh
VIRELO_LLM_MAX_LEN=16384
VIRELO_LLM_VRAM_GB=16
VIRELO_LLM_ARGS="--tool-call-parser openai --enable-auto-tool-choice --reasoning-parser openai_gptoss --max-num-seqs 16 --enforce-eager"
```

The installer then sets `VIRELO_LLM_GPU_MEMORY=0.74`. Measured on the L4 with everything running:

| | |
| --- | --- |
| GPU memory | language model 15.4 GB; embeddings 1.4, reranking 1.4, speech (Whisper and Kokoro) about 2.5, ComfyUI 0.2 at rest; about 1.4 GB free |
| Context | 16,384 tokens per request; KV cache 23,536 tokens. 32k does not fit (it needs 0.85 GB of KV cache, 0.09 GB was left with CUDA graphs on) |
| Speed | 54.9 tokens/s for one stream; 8 streams 32.4 tokens/s each, 259 tokens/s in total (no slower than two GPUs: `--enforce-eager` costs little here) |
| Tests | `test_m1_flow` (chat with tools), `test_m2_flow` (knowledge), `test_gateway`, `test_media` (image generation, upscaling, speech round trip) passed |
| Does not fit | Qwen3 voice design and cloning (needs about 7 GB free; the job fails after waiting) and Qwen3-ASR (Whisper is used instead, automatically). Video generation was not tried. |

An install that already has `llm.env` keeps it: on a machine going down to one 24 GB GPU, put the three lines
above into `/srv/virelo/config/llm.env` (`sudoedit`), then run `sudo ./install.sh --skip-stack -y` (it recomputes
`VIRELO_LLM_GPU_MEMORY` and the other GPU settings) and `sudo ./infrastructure/install/stack.sh up`. After
adding a second GPU, run the installer again (the media services move to GPU 1 and autocomplete comes back if
it was on) and put `VIRELO_LLM_MAX_LEN=65536`, `VIRELO_LLM_VRAM_GB=19.5` and the arguments without the last two
options back for long context.

| One GPU of | `VIRELO_LLM_GPU_MEMORY` | Result |
| --- | --- | --- |
| 24 GB (L4, RTX 4090) | 0.74 | Compact settings above (verified on the L4). Media squeezed |
| 32 GB (RTX 5090) | 0.74 | Default 64k context fits, media in the remaining ~8 GB (computed) |
| 48 GB (L40S, A6000) | 0.82 | Fits, with room for media (computed) |
| 80 GB (A100, H100) | 0.89 | Fits (computed) |

A second GPU avoids all of this.

### Smaller GPUs

The default chat model needs a 24 GB GPU. On smaller GPUs, choose a smaller
model that vLLM can serve, with a working tool-call parser, and set it in
`llm.env` ([models.md](models.md#switching-the-chat-model)). The built-in
catalog has no smaller GPU chat model yet. Nothing below 24 GB has been
tested; CPU mode is the fallback.

## 4. Planning GPU memory per model

From the built-in catalog (`backend/src/virelo/inference/catalog.py`).
"VRAM" is the catalog's estimate, used for planning; actual use depends on
context length and batch size. Measured figures for the chat model are in
[MODEL_REGISTRY.md](../MODEL_REGISTRY.md).

| Catalog id | Task | Served by | Runs in this version | VRAM (est.) | Disk | Catalog GPU |
| --- | --- | --- | --- | --- | --- | --- |
| `gpt-oss-20b` | chat | vLLM (`llm`) | Yes, default | 19.5 GB | 13.8 GB | 0 |
| `qwen3.5-4b-gguf` | chat | llama.cpp (`llm-cpu`) | CPU mode only | none | 2.7 GB | CPU |
| `bge-m3` | embeddings | TEI (`embed`) | Yes | 1.5 GB | 2.3 GB | 1 |
| `bge-reranker-v2-m3` | reranking | TEI (`rerank`) | Yes | 1.5 GB | 2.3 GB | 1 |
| `whisper-large-v3-turbo` | speech to text | speech service | GPU mode (`speech`) | 3 GB | 1.6 GB | 1 |
| `kokoro-82m` | text to speech | speech service | GPU mode (`speech`) | 1 GB | 0.4 GB | 1 |
| `qwen3-tts-*` (1.7B / 0.6B) | text to speech, voice design, cloning | speech service, loaded on demand | GPU mode (`speech`) | 6.5 GB measured / 4.5 GB estimated ([VOICE.md](VOICE.md#gpu-memory)) | 13.6 GB (1.7b) / 9.5 GB (0.6b) | 1 |
| `flux.1-schnell` | images | ComfyUI | GPU mode (`comfyui`) | 16 GB | 17.2 GB | 1 |
| `qwen-image` | images | ComfyUI | GPU mode (`comfyui`) | 22 GB | 29 GB | 1 |
| `wan2.2-ti2v-5b` | video | ComfyUI | GPU mode (`comfyui`) | 20 GB | 16 GB | 1 |

The media models are downloaded by `install.sh` on GPU hosts with enough
disk ([installation.md](installation.md#media-models)), or from **Admin →
Models**.

How to read this:

- **vLLM takes a fixed share, not what the model needs.** It reserves
  `VIRELO_LLM_GPU_MEMORY` × the GPU's memory at start and fills the rest of
  that share with KV cache. Plan the language model's GPU as fully used.
- **The media GPU** is shared by everything with "Catalog GPU 1". The job
  queues are designed to run one heavy image or video job at a time
  (`gpu1-media`, concurrency 1) next to the small resident models. On a
  24 GB card, `embed` + `rerank` (about 3 GB) plus FLUX.1-schnell (16 GB)
  fits; plus Qwen-Image (22 GB) or Wan 2.2 (20 GB) does not by these
  estimates.
- **Disk**: add up the "Disk" column for everything you download, under
  `/srv/virelo/models`.

## Embedding and reranking images

`embed` and `rerank` use Hugging Face's Text Embeddings Inference (TEI),
which publishes a separate image per GPU architecture. The installer reads the
media GPU's compute capability (`nvidia-smi --query-gpu=compute_cap`) and sets
`TEI_GPU_VERSION` in `/srv/virelo/config/virelo.env`:

| Compute capability | GPUs (examples) | Tag |
| --- | --- | --- |
| 7.5 | T4, RTX 20 series | `turing-1.10.0` (experimental upstream) |
| 8.0 | A100, A30 | `1.10.0` |
| 8.6, 8.7 | A10, A40, RTX 30 series | `86-1.10.0` |
| 8.9 | L4, L40S, RTX 40 series | `89-1.10.0` (the default; verified) |
| 9.0 | H100, H200 | `hopper-1.10.0` |
| 10.0, 10.3 | B200, GB200 | `100-1.10.0` (experimental upstream) |
| 12.0 | RTX 50 series | `120-1.10.0` (experimental upstream) |
| 12.1 | DGX Spark (GB10) | `121-1.10.0` (experimental upstream) |
| other | | `cuda-1.10.0`, TEI's image for all architectures, with a warning |

In CPU mode the CPU image is used: `cpu-1.10.0` (`cpu-arm64-1.10.0` on
arm64), set as `TEI_CPU_VERSION`. Only `89-1.10.0` and `cpu-1.10.0` have
been run with Virelo.

## Monitoring GPUs

- **Admin console → Overview**: live GPU figures.
- **Grafana** at `/ops/grafana`, "Virelo overview" dashboard: utilisation,
  memory, temperature and power from the DCGM exporter; LLM tokens per second
  and queued requests from vLLM.
- **Host**: `nvidia-smi`, or `./doctor.sh` (one line per GPU with memory use
  and temperature).
