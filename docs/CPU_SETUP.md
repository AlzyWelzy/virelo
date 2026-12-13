# CPU-only setup

Virelo can run without a GPU: the chat model runs on llama.cpp and the
embedding and reranking models on the CPU build of Text Embeddings
Inference. Everything else (accounts, workspaces, admin console, email,
monitoring, backups) is the same code as in GPU mode.

> **Status: verified on 2026-12-05**, with the CPU services pinned to 8 of the
> reference server's 16 threads (AMD EPYC 9015): chat with tool calls, the
> knowledge base and agents pass their end-to-end tests
> ([IMPLEMENTATION_STATUS.md](../IMPLEMENTATION_STATUS.md)). The installer's
> CPU path itself (`install.sh --cpu-only` on a fresh machine) has not been
> run; the stack it configures has. Please report what you find
> ([SUPPORT.md](../SUPPORT.md)).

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
  # Thinking off: on a CPU it makes short answers take a minute or more and can use up the whole reply budget.
  # Remove this line for more careful (much slower) answers, e.g. arithmetic.
  VIRELO_LLM_ARGS="--reasoning off"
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
| `embed-cpu`, `rerank-cpu` | `ghcr.io/huggingface/text-embeddings-inference:cpu-1.10.0` | BGE-M3 and bge-reranker-v2-m3, on the internal names `embed` and `rerank`. 6 GB memory limit each; inputs are limited to 2,048 tokens (`--max-batch-tokens 2048`, about 4 GB each after start-up), because warming up at the models' full 8,192 tokens needs more than 6 GB on a CPU. Knowledge chunks are about 600 tokens. |

Not started in CPU mode: `llm` (vLLM), `embed`, `rerank` and
`dcgm-exporter`. All other services are the same as in GPU mode.

## What works, and what does not

| Feature | CPU mode |
| --- | --- |
| Accounts, MFA, workspaces, admin console, email, audit log | Same code as GPU mode, where it is verified. Not separately tested in CPU mode. |
| Chat with tools | **Verified** (end-to-end test with a `calculate` tool call). On 8 threads: about 29 tokens/s for one conversation, 48 tokens/s in total for four. Context is 8k tokens instead of 64k: older turns of a long conversation are left out to fit (Virelo reads the size from llama.cpp), and a single message longer than that is refused. |
| Knowledge base (indexing and search) | **Verified** (end-to-end test: indexing, hybrid search with reranking, and a `search_knowledge` tool call in chat). Embedding and the chat model compete for the same cores. |
| Agents (approvals, delegation) | **Verified** (end-to-end test). |
| Durable runs, backups, updates, monitoring | Same as GPU mode. Grafana's GPU panels stay empty. |
| `virelo-cli models bench` | Works; numbers in [MODEL_REGISTRY.md](../MODEL_REGISTRY.md#cpu-mode). |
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
extra arguments to `llama-server`. `VIRELO_LLM_THREADS` sets its threads (default:
half the CPUs). More is not faster: llama.cpp's threads wait for each other at every
step, so with one per CPU any other busy process stalls them all. On the reference
server (16 CPUs, the test VM busy on 4 of them), 16 threads gave 0.2 tokens/s and an
agent test timed out after 45 minutes; 8 threads gave 28 tokens/s and the test passed
in 90 seconds. Check the model's licence first
([MODEL_LICENSES.md](../MODEL_LICENSES.md)). More: [models.md](models.md).

## Answer quality

With thinking off (the default above), Qwen3.5-4B answered 6 of 8 quick
checks ([`qcheck.py`](../infrastructure/inference/qcheck.py)) in about 8
seconds in total: tool calls, JSON, logic, formatting and translation were
right; it got a two-step arithmetic question wrong, and a 9,000-word document
does not fit in 8k tokens. With thinking on, the arithmetic was right but a
one-sentence translation took 19 to 76 seconds, and twice the thinking used
up the whole reply budget, leaving an empty answer. To turn thinking back on,
remove the `VIRELO_LLM_ARGS` line and restart `llm-cpu`.

## Testing CPU mode on a GPU machine

[`infrastructure/tests/cpu-stack.sh`](../infrastructure/tests/cpu-stack.sh)
starts a throwaway CPU-mode stack next to a running install (compose project
`virelo-cpu`, front door on `127.0.0.1:8090`, its own networks, database and
secrets; only the models directory is shared), then runs backend tests
against it:

```sh
infrastructure/tests/cpu-stack.sh setup && infrastructure/tests/cpu-stack.sh up
infrastructure/tests/cpu-stack.sh e2e tests/e2e/test_m1_flow.py tests/e2e/test_m2_flow.py tests/e2e/test_agents.py
infrastructure/tests/cpu-stack.sh purge
```

## Updating a `--cpu-only` install on GPU hardware

The installer remembers `--cpu-only`: it writes `VIRELO_CPU_ONLY=1` into
`/srv/virelo/config/virelo.env`, and later runs of `install.sh` (with or
without the flag) and `update.sh` (which runs `install.sh --skip-stack`) keep
CPU mode even though the machine has a GPU. Update as usual:

```sh
sudo ./update.sh
```

Machines without an NVIDIA GPU are detected as CPU-only every time.

## Switching between CPU and GPU mode

**CPU to GPU** (after adding a GPU, or to leave `--cpu-only`):

```sh
sudo ./install.sh --gpu --public-url https://virelo.example.org   # add --install-nvidia-driver if there is no driver yet
./doctor.sh
```

`--gpu` clears `VIRELO_CPU_ONLY`. (On a machine that only ever ran in CPU
mode because it had no GPU, plain `sudo ./install.sh` is enough.)

**GPU to CPU**:

```sh
sudo ./install.sh --cpu-only --public-url https://virelo.example.org
./doctor.sh
```

In both directions the installer:

- keeps the other mode's `llm.env` as `llm.env.cpu.bak` or `llm.env.gpu.bak`,
  and uses the new mode's kept file if there is one (switching back), otherwise
  writes a default `llm.env` for the new mode;
- downloads the new mode's language model if it is missing (`gpt-oss-20b`,
  about 14 GB, or the Qwen3.5-4B GGUF);
- removes the containers of the profile you left. `stack.sh up` does this on
  every start, so they never keep answering on the internal names `llm`,
  `embed` and `rerank` or holding GPU memory. `doctor.sh` warns
  (check `profile`) if any are still running.

Both switches are verified on the reference server (2026-12-13): GPU to CPU in 143 s, back in 270 s
(0.6.3), and again on 0.6.4, where each switch reused the kept `llm.env` of the mode it went back to;
`doctor.sh` clean and the end-to-end tests passing in each mode.
