# CPU-only setup

Virelo can run without a GPU: the chat model runs on llama.cpp and the
embedding and reranking models on the CPU build of Text Embeddings
Inference. Everything else (accounts, workspaces, admin console, email,
monitoring, backups) is the same code as in GPU mode.

> **Status: NOT VERIFIED.** CPU mode is built (a compose profile, an
> entrypoint, the installer path and a default model), but it has not been
> run end to end, and the default model has not been benchmarked
> ([IMPLEMENTATION_STATUS.md](../IMPLEMENTATION_STATUS.md)). Expect rough
> edges, and please report what you find ([SUPPORT.md](../SUPPORT.md)).

## Install

CPU mode is chosen automatically when `install.sh` finds no NVIDIA GPU
(`lspci`). On a machine that has one, ask for it explicitly:

```sh
sudo ./install.sh --cpu-only --public-url https://virelo.example.org --admin-email admin@example.org
```

Compared with GPU mode, the installer:

- skips the NVIDIA driver and the NVIDIA Container Toolkit;
- sets `VIRELO_PROFILES=cpu` and `VIRELO_GPU_COUNT=0` in
  `/srv/virelo/config/virelo.env`;
- writes a CPU `llm.env` (if none exists):

  ```sh
  # CPU mode: a small GGUF model served by llama.cpp
  VIRELO_LLM_GGUF=/models/ggml-org/Qwen3.5-4B-GGUF/Qwen3.5-4B-Q4_K_M.gguf
  VIRELO_LLM_MAX_LEN=8192
  ```

- downloads that one file from `ggml-org/Qwen3.5-4B-GGUF` (about 2.7 GB),
  plus `BAAI/bge-m3` and `BAAI/bge-reranker-v2-m3` (about 2.3 GB each), the
  same as in GPU mode;
- still installs Docker and gVisor.

Requirements are those in [installation.md](installation.md#requirements):
16 GB of RAM is recommended (the installer warns below that), and the 60 GB
disk guideline still applies even though the models are smaller.

## What runs

| Service | Image | Notes |
| --- | --- | --- |
| `llm-cpu` | `ghcr.io/ggml-org/llama.cpp:server` | `llama-server` with the GGUF from `llm.env`, using every core (`-t $(nproc)`), 8k context, `--jinja` chat templates. Served as `virelo-chat` on the internal name `llm`. Health check allows 5 minutes to start. |
| `embed-cpu`, `rerank-cpu` | `ghcr.io/huggingface/text-embeddings-inference:cpu-1.10.0` | BGE-M3 and bge-reranker-v2-m3, on the internal names `embed` and `rerank`. 6 GB memory limit each. |

Not started in CPU mode: `llm` (vLLM), `embed`, `rerank` and
`dcgm-exporter`. All other services are the same as in GPU mode.

## What works, and what does not

| Feature | CPU mode |
| --- | --- |
| Accounts, MFA, workspaces, admin console, email, audit log | Same code as GPU mode, where it is verified. Not separately tested in CPU mode. |
| Chat with tools | Built, **not verified**. Much slower than a GPU, and an 8k-token context instead of 64k. Tool calling with this model and llama.cpp has not been checked; a model without working tool calls answers but cannot use tools. |
| Knowledge base (indexing and search) | Built, **not verified** on CPU. Indexing is slower; embedding and the chat model compete for the same cores. |
| Durable runs, backups, updates, monitoring | Same as GPU mode. Grafana's GPU panels stay empty. |
| `virelo-cli models bench` | Works against the CPU model; no published numbers yet. |
| Image, video and speech generation | Not available in either mode in this version. |

## Changing the model

Any GGUF model that llama.cpp can serve:

```sh
./infrastructure/install/stack.sh run --rm --no-deps migrate \
  virelo-cli models pull <org>/<name> --include '<file>.gguf'
sudoedit /srv/virelo/config/llm.env          # VIRELO_LLM_GGUF=/models/<org>/<name>/<file>.gguf
./infrastructure/install/stack.sh restart llm-cpu
./doctor.sh
```

`VIRELO_LLM_MAX_LEN` sets the context length and `VIRELO_LLM_ARGS` passes
extra arguments to `llama-server`. Check the model's licence first
([MODEL_LICENSES.md](../MODEL_LICENSES.md)). More: [models.md](models.md).

## Updating a `--cpu-only` install on GPU hardware

The installer does not remember `--cpu-only`. On a machine **with** an
NVIDIA GPU, running `install.sh` without `--cpu-only`, or running
`update.sh` (which calls `install.sh --skip-stack` without it), switches the
installation to GPU mode: it sets `VIRELO_PROFILES=gpu`, and then stops if no
NVIDIA driver is installed, or starts vLLM, which fails because `llm.env` has
no `VIRELO_LLM_PATH`.

On such a machine, update by hand instead of with `update.sh`:

```sh
sudo ./backup.sh
git pull --ff-only                                      # as the install user
./infrastructure/install/stack.sh pull --ignore-buildable
sudo ./install.sh --cpu-only --public-url https://virelo.example.org   # your original flags
./doctor.sh
```

Re-running `install.sh` rebuilds the images, starts the stack (running
migrations) and downloads any missing default models. If you already ran
`update.sh` by mistake, run the `install.sh --cpu-only` line, then remove
the GPU-profile containers as below.

Machines without an NVIDIA GPU are detected as CPU-only every time, so
`update.sh` works normally there.

## Switching between CPU and GPU mode

The installer never overwrites `llm.env`, and containers of the profile you
leave keep running. Both need handling by hand.

**CPU to GPU** (after adding a GPU):

```sh
sudo mv /srv/virelo/config/llm.env /srv/virelo/config/llm.env.cpu
sudo ./install.sh --public-url https://virelo.example.org   # add --install-nvidia-driver if there is no driver yet
docker rm -f virelo-llm-cpu-1 virelo-embed-cpu-1 virelo-rerank-cpu-1
./doctor.sh
```

The installer writes a GPU `llm.env`, downloads `gpt-oss-20b` (about 14 GB)
and starts the GPU profile. The old CPU containers must be removed because
they also answer on the internal names `llm`, `embed` and `rerank`.

**GPU to CPU**:

```sh
sudo mv /srv/virelo/config/llm.env /srv/virelo/config/llm.env.gpu
sudo ./install.sh --cpu-only --public-url https://virelo.example.org
docker rm -f virelo-llm-1 virelo-embed-1 virelo-rerank-1 virelo-dcgm-exporter-1
./doctor.sh
```

Neither switch is verified.
