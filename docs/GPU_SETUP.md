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

- It enables the toolkit's `nvidia-cdi-refresh` service, which writes the CDI
  specification `/var/run/cdi/nvidia.yaml` at boot and when the driver
  changes.
- If Docker still does not list `nvidia.com/gpu=all`, it writes
  `/etc/cdi/nvidia.yaml` with `nvidia-ctk cdi generate` and restarts Docker.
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
| `dcgm-exporter` (GPU metrics) | all | |
| Planned image, video and speech services | the media GPU | not built yet |

The installer writes `VIRELO_MEDIA_GPU` into
`/srv/virelo/config/virelo.env` on first install: `1` if it finds more than
one GPU, `0` if it finds one. It does not set `VIRELO_LLM_GPU`; the default
`0` applies. It also records `VIRELO_GPU_COUNT` and `VIRELO_PROFILES=gpu`.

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
embedding and reranking models and keeps the rest free for the media models
planned for later milestones. GPUs beyond the second are not used.

### One GPU

**Not verified.** With one GPU the installer writes
`VIRELO_LLM_GPU_MEMORY=0.78` into `llm.env` (instead of 0.90) and sets
`VIRELO_MEDIA_GPU=0`, so `embed` and `rerank` share GPU 0 with the language
model in the remaining memory.

On a 24 GB GPU, 0.78 is about 18.7 GB for vLLM. The catalog estimates
`gpt-oss-20b` at 19.5 GB with its default 64k context, so vLLM has less room
for KV cache than on the reference server. If `llm` fails to start with a
memory or KV-cache error, lower `VIRELO_LLM_MAX_LEN` in `llm.env` (for
example to `32768`) rather than raising `VIRELO_LLM_GPU_MEMORY`, which would
starve `embed` and `rerank`. The planned image and video models will not fit
next to the language model on one 24 GB GPU.

The installer adjusts `llm.env` only when it first creates it. If you add or
remove a GPU later, update `VIRELO_LLM_GPU_MEMORY` in `llm.env` and
`VIRELO_MEDIA_GPU` in `virelo.env` yourself.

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
| `whisper-large-v3-turbo` | speech to text | speech service | No service yet | 3 GB | 1.6 GB | 1 |
| `kokoro-82m` | text to speech | speech service | No service yet | 1 GB | 0.4 GB | 1 |
| `flux.1-schnell` | images | ComfyUI | No service yet | 16 GB | 17.2 GB | 1 |
| `qwen-image` | images | ComfyUI | No service yet | 22 GB | 29 GB | 1 |
| `wan2.2-ti2v-5b` | video | ComfyUI | No service yet | 20 GB | 16 GB | 1 |

"No service yet" means the model is in the catalog and **Admin → Models** can
download it, but `compose.yaml` has no service that runs it in this version.
Check `./infrastructure/install/stack.sh config --services` for your version.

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
which publishes a separate image per GPU architecture. The default,
`ghcr.io/huggingface/text-embeddings-inference:89-1.10.0`, is for compute
capability 8.9 (Ada Lovelace, such as the L4 and RTX 40 series). On other
GPUs, set `TEI_GPU_VERSION` in `/srv/virelo/config/virelo.env` to TEI's tag
for your architecture (see TEI's documentation; for version 1.10.0 the tags
follow the pattern `86-1.10.0`, `1.10.0`, `hopper-1.10.0`), then
`./infrastructure/install/stack.sh up`. Only `89-1.10.0` has been used with
Virelo.

## Monitoring GPUs

- **Admin console → Overview**: live GPU figures.
- **Grafana** at `/ops/grafana`, "Virelo overview" dashboard: utilisation,
  memory, temperature and power from the DCGM exporter; LLM tokens per second
  and queued requests from vLLM.
- **Host**: `nvidia-smi`, or `./doctor.sh` (one line per GPU with memory use
  and temperature).
