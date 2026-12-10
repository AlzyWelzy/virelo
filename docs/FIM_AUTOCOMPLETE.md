# Autocomplete (inline code completion)

Editors can ask Virelo to complete code at the cursor: `POST /v1/ide/completions` on the
[model gateway](MODEL_GATEWAY.md#autocomplete-post-v1idecompletions), under the model alias
`virelo-autocomplete`. The [VS Code extension](VS_CODE_EXTENSION.md) uses it. A small code model trained for
fill-in-the-middle answers, served by its own vLLM server (`coder`) on GPU 0 next to the chat model.

It is optional, because it takes memory from the chat model.

## Turn it on

```sh
sudo ./install.sh --autocomplete      # remembered by update.sh; undo with --no-autocomplete
```

This needs two GPUs: GPU 0 then holds both language models, and GPU 1 keeps the embedding, speech and media
services. The installer:

1. writes `/srv/virelo/config/coder.env` (the model and its memory);
2. adds the `autocomplete` compose profile;
3. downloads the model (about 3 GB);
4. gives the chat model a smaller share of GPU 0 (`VIRELO_LLM_GPU_MEMORY` in `llm.env`, see below);
5. starts the `coder` service after the chat model is up.

`virelo-autocomplete` shows as available in `GET /v1/models` once the server answers. `--no-autocomplete`
stops and removes the `coder` container and gives the chat model its full share again.

## The model: Qwen2.5-Coder-1.5B, FP8

The model has to fit on GPU 0 beside gpt-oss-20b with the chat model's 64K context. On a 24 GB L4, the chat
model needs at least 15.6 GiB for weights and working memory, plus 1.9 GiB for one 64K-token request. That leaves
about 4 GiB for the autocomplete server in total: weights, KV cache, CUDA graphs and context. Only
free-licensed base models trained for fill-in-the-middle were considered.

Benchmark, run on the reference server (one L4, vLLM 0.34, the gateway's own prompt builder, temperature 0):

- **single-line**: exact match on HumanEval-SingleLineInfilling (1,033 tasks);
- **span**: pass@1 of the completed programs on HumanEval-RandomSpanInfillingLight (164 tasks), run without a
  network in a read-only container;
- **latency**: 200 sequential single-line requests;
- **throughput**: eight concurrent clients.

| Model | Licence | Fits GPU 0? | Single-line | Span | p50 / p95 latency | Requests/s |
| --- | --- | --- | --- | --- | --- | --- |
| **Qwen2.5-Coder-1.5B, FP8** (chosen) | Apache-2.0 | yes: 2.7 GiB in total | **72.9 %** | **48.8 %** | **85 / 181 ms** | **64.6** |
| Qwen2.5-Coder-1.5B, BF16 | Apache-2.0 | yes: about 4.4 GiB, at the limit | 72.5 % | 47.6 % | 116 / 251 ms | 48.0 |
| Qwen2.5-Coder-1.5B, BF16, 512 MiB KV | Apache-2.0 | yes | 72.6 % | 47.6 % | 117 / 250 ms | 48.0 |
| Mellum-4B base, FP8 | Apache-2.0 | no: 4.6 GiB weights, 2.8 GiB KV for 8K tokens | not run | | | |
| Granite-3B-Code base, FP8 | Apache-2.0 | no: 3.4 GiB weights, KV for only 3,200 tokens in 1 GiB | not run | | | |
| Qwen2.5-Coder-7B, FP8 | Apache-2.0 | no: about 7.6 GiB weights | not run | | | |

FP8 weights, quantised by vLLM when it loads the model, were as accurate as BF16 here. They were faster too, and
need half the memory. The larger models do not fit beside the chat model on a 24 GB card. With one GPU free for
them, they could be used by changing `coder.env` (below). Their quality was not measured on this server.

## Memory on GPU 0

The `coder` server's KV cache is set in bytes: `VIRELO_CODER_KV_BYTES`, 512 MiB, about 18,700 tokens, enough for
16 requests at once of up to 8,192 tokens. Its whole footprint, measured at 2.7 GiB, is recorded as
`VIRELO_CODER_VRAM_GB=3.0` with some margin. The installer gives the chat model what is left:

```
chat share = (GPU memory - coder - 0.3 GiB) / GPU memory     # 0.85 on an L4, capped at 0.90
```

| On a 24 GB L4 | Without autocomplete | With autocomplete |
| --- | --- | --- |
| Chat KV cache | 4.95 GiB: 173,000 tokens | about 3.2 GiB: 2.6× fewer long requests at once, still 64K each |
| Chat speed, 1 request (256 tokens) | 59.4 tokens/s | measured after deployment (below) |
| Chat speed, 4 at once | 149 tokens/s in total | measured after deployment (below) |

Measured on the reference server with `virelo-cli models bench`. A hand-set `VIRELO_LLM_GPU_MEMORY` is kept
as it is (the installer says so).

## Switching models

Edit `/srv/virelo/config/coder.env`, then run `sudo ./install.sh` to re-plan GPU 0 and restart:

```sh
VIRELO_CODER_REPO=Qwen/Qwen2.5-Coder-7B          # downloaded by the installer
VIRELO_CODER_PATH=/models/Qwen/Qwen2.5-Coder-7B
VIRELO_CODER_MAX_LEN=8192
VIRELO_CODER_KV_BYTES=1073741824
VIRELO_CODER_VRAM_GB=9.5                          # measure it: nvidia-smi after the start
VIRELO_CODER_ARGS="--quantization fp8"
```

The gateway recognises the prompt format from the model's name. It knows these formats:

- Qwen2.5-Coder;
- StarCoder2;
- Mellum, which is suffix-first;
- Granite Code;
- DeepSeek-Coder.

For a model whose name it does not recognise, set the format on the alias in **Admin → Model gateway**, as the
`fim` default.

Use base models, not instruct models: fill-in-the-middle is trained into the base models.

## Checking it

```sh
curl -s https://<your-server>/v1/ide/completions -H "Authorization: Bearer vk_..." \
  -d '{"prefix": "def fibonacci(n):\n    ", "suffix": "\n", "max_lines": 4}'
```

`backend/tests/e2e/test_gateway.py` includes this endpoint once the alias is available.
