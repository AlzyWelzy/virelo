# Model compatibility

Which models stand behind the gateway's aliases, and which features each supports. Clients always ask for an
alias ([MODEL_GATEWAY.md](MODEL_GATEWAY.md#model-aliases)), so an administrator can change the model without
anyone changing their configuration. `GET /v1/models` shows, per alias, the context length the model server
reports, the protocols it accepts and whether it is available.

## The defaults

| Alias | GPU installation | CPU installation |
| --- | --- | --- |
| `virelo-general`, `virelo-coder`, `virelo-coder-fast`, `virelo-reasoner` | gpt-oss-20b on vLLM, 64K context (`VIRELO_LLM_MAX_LEN=65536`) | Qwen3.5-4B (GGUF, Q4_K_M) on the llama.cpp server, 8K context |
| `virelo-autocomplete` | Qwen2.5-Coder-1.5B, FP8, on vLLM, 8K context; only with `install.sh --autocomplete` (two GPUs) | not installed |
| `virelo-embedding` | BGE-M3, 1024 dimensions | BGE-M3 |
| `virelo-reranker` | BGE reranker v2 m3 | BGE reranker v2 m3 |

The four chat aliases serve the same model. They differ only in the default `reasoning_effort` (none, `medium`,
`low`, `high`), which applies to Chat Completions and the Responses API when the request does not set it.

Sources: [models.md](models.md), [FIM_AUTOCOMPLETE.md](FIM_AUTOCOMPLETE.md).

## Features by alias

| Feature | Chat aliases (GPU, gpt-oss-20b) | Chat aliases (CPU, Qwen3.5-4B) | `virelo-autocomplete` |
| --- | --- | --- | --- |
| Chat Completions, Responses, Messages | yes, verified end to end | the endpoints answer; not covered by the end-to-end gateway tests | no |
| Legacy Completions | yes | answers | yes |
| Tool calls | yes, verified in all three protocols and with nine coding tools (Aider edits by text, not tools) | not verified through the gateway | no |
| Reasoning | yes (`--reasoning-parser openai_gptoss`); effort set per alias | thinking turned off (`--reasoning off`) for speed | no |
| Fill-in-the-middle (`/v1/ide/completions`) | no | no | yes |
| Images or audio input | no (text-only model) | no | no |

Tool calls on GPU rely on the vLLM arguments in `llm.env`:
`--tool-call-parser openai --enable-auto-tool-choice --reasoning-parser openai_gptoss`. A model or server
configuration without working tool calls still answers, but coding agents and Virelo's own agent cannot use
tools with it.

## Other chat models

- **Gemma 4 26B-A4B** (AWQ INT4) is in the model catalog as an alternative for GPU installations. It passed the
  same quality checks as gpt-oss-20b at about the same speed, but at 64K context only one long request fits at a
  time. Its `llm.env`, with the `gemma4` tool-call and reasoning parsers, is in
  [models.md](models.md#alternative-gemma-4-26b-a4b). It has run live as the chat model (agents, coder, coding
  teams and gateway end-to-end tests pass). Configured for image input it reads images sent through the gateway,
  at 16k context on a 24 GB GPU. The coding tools in
  [CLIENT_COMPATIBILITY.md](CLIENT_COMPATIBILITY.md) were tested with gpt-oss-20b only.
- **Any other model** can be served by changing `llm.env` ([models.md](models.md#switching-the-chat-model)). You
  must set a context length that fits in memory and the tool-call parser for the model family. Nothing else is
  claimed for models that have not been tested.

## Autocomplete models

`/v1/ide/completions` builds the fill-in-the-middle prompt itself, in the format of the model family. The
gateway recognises these from the served model's name: Qwen2.5-Coder, StarCoder2, Mellum (suffix-first),
Granite Code and DeepSeek-Coder. For another name, set the format on the alias in **Admin → Model gateway** as the
`fim` default. Other files sent as context (up to eight) are included for every format except DeepSeek-Coder, which has no
repository format.

Use base models, not instruct models. Only Qwen2.5-Coder-1.5B was benchmarked on the reference server; the
larger models in [FIM_AUTOCOMPLETE.md](FIM_AUTOCOMPLETE.md) did not fit beside the chat model on a 24 GB GPU and
were not measured.

## Context windows

The context length is reported in `GET /v1/models`. For vLLM it is the server's `max_model_len`, which is the
configured `VIRELO_LLM_MAX_LEN`. For the llama.cpp server the gateway falls back to the model's training context (`n_ctx_train`),
which can be larger than the configured context (8K by default), so on CPU installations trust
`VIRELO_LLM_MAX_LEN` instead. `virelo connect codex` writes it into Codex's model catalog. Other tools use their
own defaults unless you tell them; a request longer than the window fails with the model server's error.
