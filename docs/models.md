# Models

Virelo runs language models on your own hardware. In M1 there is one chat
model at a time, served under the name `virelo-chat` through an
OpenAI-compatible API on the internal network. Licences of all models are
in [MODEL_LICENSES.md](../MODEL_LICENSES.md).

## Where models live

Weights are stored in `/srv/virelo/models/<org>/<name>/`, a plain copy of
the Hugging Face repository, plus a `.virelo-model.json` file describing the
download. The model server reads them from there; with the default
`HF_HUB_OFFLINE=1`, vLLM does not contact Hugging Face at run time.

Which model runs, and how, is set in `/srv/virelo/config/llm.env`. The
installer writes it once and never overwrites your changes.

## GPU mode (vLLM)

Default `llm.env`:

```sh
# GPU mode: vLLM. Default model: gpt-oss-20b (Apache-2.0), fits one 24 GB GPU with long context.
VIRELO_LLM_PATH=/models/openai/gpt-oss-20b
VIRELO_LLM_MAX_LEN=65536
# VRAM the model needs at this context length (GB): the installer sizes VIRELO_LLM_GPU_MEMORY from it.
VIRELO_LLM_VRAM_GB=19.5
VIRELO_LLM_GPU_MEMORY=0.90
VIRELO_LLM_ARGS="--tool-call-parser openai --enable-auto-tool-choice --reasoning-parser openai_gptoss"
```

| Key | Meaning |
| --- | --- |
| `VIRELO_LLM_PATH` | Model directory inside the container (`/models` is `/srv/virelo/models`) |
| `VIRELO_LLM_MAX_LEN` | Maximum context length in tokens |
| `VIRELO_LLM_VRAM_GB` | What the model needs at `VIRELO_LLM_MAX_LEN` (GB). On a single shared GPU the installer uses it to size `VIRELO_LLM_GPU_MEMORY` and to warn when the GPU is too small. Update it when you change the model or the context length. |
| `VIRELO_LLM_GPU_MEMORY` | Share of GPU memory vLLM may use. Set by the installer on every run (0.90 with two or more GPUs, computed on one); a value you change by hand is kept ([GPU_SETUP.md](GPU_SETUP.md#one-gpu)). |
| `VIRELO_LLM_ARGS` | Extra `vllm serve` arguments for this model, such as tool-call and reasoning parsers |
| `VIRELO_LLM_NAME` | Served model name. Leave it unset: the backend asks for `virelo-chat`. |

vLLM gets one GPU, chosen by `VIRELO_LLM_GPU` in
`/srv/virelo/config/virelo.env` (default `0`). On the development server
(2× NVIDIA L4), GPU 0 runs the language model and GPU 1 is kept free for
the media and small models planned for M2 and M3.

The installer downloads `openai/gpt-oss-20b` (about 14 GB, without the
`original/` and `metal/` folders). The first start takes several minutes
while vLLM loads and compiles; the health check allows up to 15 minutes.

Measured on the development server, one L4, vLLM 0.34, 64k context:
one stream starts in about 0.05 s and generates about 60 tokens/s; with 8
concurrent streams, about 31 tokens/s each and 246 tokens/s in total. Full
measurements and how to reproduce them: [MODEL_REGISTRY.md](../MODEL_REGISTRY.md).

## CPU mode (llama.cpp)

With `--cpu-only`, or when no NVIDIA GPU is found, Virelo runs the
llama.cpp server with a small GGUF model, using all CPU cores. Default
`llm.env`:

```sh
# CPU mode: a small GGUF model served by llama.cpp
VIRELO_LLM_GGUF=/models/ggml-org/Qwen3.5-4B-GGUF/Qwen3.5-4B-Q4_K_M.gguf
VIRELO_LLM_MAX_LEN=8192
```

The installer downloads that one file from `ggml-org/Qwen3.5-4B-GGUF`
(Apache-2.0) if it is missing. To fetch it by hand:

```sh
./infrastructure/install/stack.sh run --rm --no-deps migrate \
  virelo-cli models pull ggml-org/Qwen3.5-4B-GGUF --include 'Qwen3.5-4B-Q4_K_M.gguf'
```

The installer also writes `VIRELO_LLM_ARGS="--reasoning off"`: with
thinking on, short answers take a minute or more on a CPU. `VIRELO_LLM_ARGS`
passes extra arguments to `llama-server`. On 8 CPU threads the model
generates about 29 tokens/s for one conversation. CPU mode is verified end to
end ([CPU_SETUP.md](CPU_SETUP.md)); measurements in
[MODEL_REGISTRY.md](../MODEL_REGISTRY.md#cpu-mode).

## Downloading models

```sh
./infrastructure/install/stack.sh run --rm --no-deps migrate \
  virelo-cli models pull <org>/<name> [--include GLOB ...] [--exclude GLOB ...] [--revision REV]
./infrastructure/install/stack.sh exec api virelo-cli models list
```

Downloads use `aria2c` with many parallel connections per file when it is
available (it is, in the backend image), and resume after an interruption.
For gated models, store a Hugging Face token first, either at install time
with `--hf-token-file`, or by writing it to `/srv/virelo/secrets/hf_token`
(owner `root:10001`, mode `0640`).

Installs from the admin console (**Models → Install**) run as a
`models.install` job on the `downloads` queue. The model shows `queued`,
then `downloading`, then `installed` or `failed`. It never stays stuck:

- If no worker serves the `downloads` queue (the worker is down, or
  `VIRELO_WORKER_QUEUES` leaves it out), the install is refused with `503`
  instead of being queued.
- If the job cannot be started, the model goes back to its previous status.
- If the job ends without succeeding (cancelled, timed out, worker lost), the
  model becomes `failed` (or `installed` if the files are complete).
- Each catalog sync (the `migrate` job on every start, and `GET /api/admin/models?sync=true`) resets a
  model that is `queued` or `downloading` with no install job queued or
  running.

## Switching the chat model

1. Download the model (above).
2. Edit `/srv/virelo/config/llm.env`: set `VIRELO_LLM_PATH` (GPU) or
   `VIRELO_LLM_GGUF` (CPU), a context length that fits in memory, and any
   model-specific `VIRELO_LLM_ARGS` (tool calling needs the right parser for
   the model family).
3. Restart the model server: `./infrastructure/install/stack.sh restart llm`
   (or `llm-cpu`).
4. Check with `./doctor.sh` and benchmark:
   `./infrastructure/install/stack.sh exec api virelo-cli models bench`.

The chat agent relies on tool calling. A model or server configuration
without working tool calls will answer, but cannot use tools.

### Alternative: Gemma 4 26B-A4B

Gemma 4 26B-A4B (Apache-2.0) is in the catalog as `gemma-4-26b-a4b-awq`, an
AWQ INT4 quantisation of Google's quantisation-aware-trained checkpoint. On
one L4 it is about as fast as gpt-oss-20b (54 tokens/s for one stream, 257
tokens/s in total for 8) and passed the same quality checks. The trade-off:
at 64k context its KV cache holds about 78,600 tokens in total, so only one
request that long fits at a time, while gpt-oss-20b has room for many.
Measurements: [MODEL_REGISTRY.md](../MODEL_REGISTRY.md).

Install it from the admin console (**Models → Install**) or with
`virelo-cli models pull cyankiwi/gemma-4-26B-A4B-it-qat-AWQ-INT4 --revision 76373001e106330a6815f237ef00838c7fed9356`,
then use this `llm.env`:

```sh
VIRELO_LLM_PATH=/models/cyankiwi/gemma-4-26B-A4B-it-qat-AWQ-INT4
VIRELO_LLM_MAX_LEN=65536
VIRELO_LLM_VRAM_GB=21
# 0.92 leaves too little KV cache for 64k on a 24 GB GPU
VIRELO_LLM_GPU_MEMORY=0.95
# Text only. For image input see below.
VIRELO_LLM_ARGS='--tool-call-parser gemma4 --enable-auto-tool-choice --reasoning-parser gemma4 --limit-mm-per-prompt {"image":0,"video":0}'
```

Then restart it: `sudo ./infrastructure/install/stack.sh restart llm`.
Tested live on 2026-12-13 as the chat model: installed from the admin console,
then the end-to-end suites for chat, knowledge, agents, research agents, the
gateway, the coder agent and coding teams passed (25 tests).

**Image input.** Gemma 4 reads images, but on a 24 GB GPU the vision encoder
leaves room for only about 16k tokens of context:

```sh
VIRELO_LLM_MAX_LEN=16384
VIRELO_LLM_ARGS='--tool-call-parser gemma4 --enable-auto-tool-choice --reasoning-parser gemma4 --limit-mm-per-prompt {"image":1,"video":0}'
```

At 32k or 64k vLLM refuses to start ("KV cache is needed, which is larger than
the available KV cache memory"). With this setting the KV cache holds 16,845
tokens, one image per request. Images reach the model only through the
gateway (`image_url` parts in `/v1/chat/completions`, `image` blocks in
`/anthropic/v1/messages`). Tested live: solid colours, a rendered invoice
number and shapes were read correctly, and a second image in one request was
refused with a 400. Virelo's own chat, agents and knowledge do not send images
to the model.

While the model server restarts, Virelo's automatic recovery may restart it
again if it is stopped rather than restarted. For a longer swap, add a
maintenance window for `llm` first (admin console, **Ops → Maintenance**).

## Speech to text: Whisper or Qwen3-ASR

Transcription (`speech.transcribe`, and the speech service's `/v1/asr`) has
two engines:

- **Whisper large-v3-turbo** (MIT), the default. It is always loaded, covers
  about 100 languages and is about 20–40 times faster than real time.
- **Qwen3-ASR-1.7B** (Apache-2.0), optional. It covers 30 languages and is
  more accurate: through Virelo's own speech service, word error rate in
  Hindi was 18.1 % against Whisper's 37.1 %, with smaller gains in German,
  Chinese and English ([MODEL_REGISTRY.md](../MODEL_REGISTRY.md#speech-to-text)).
  It is slower (5–20 times real time; the first request after an idle
  period also waits a few seconds for the model to load) and needs about
  6.5 GB of free memory on the media GPU while it is loaded.

To make Qwen3-ASR the default:

1. Install `qwen3-asr-1.7b` from the admin console (**Models → Install**),
   or with `virelo-cli models pull Qwen/Qwen3-ASR-1.7B` (above).
2. Set `VIRELO_ASR_ENGINE=qwen3` in `/srv/virelo/config/virelo.env`
   (`sudoedit`).
3. Recreate the speech service: `./infrastructure/install/stack.sh up speech`.
   `GET /health` on the speech service then shows `"default_engine": "qwen3"`.

A single job can also ask for an engine: in **Studio → Transcribe**, choose
*Whisper* or *Qwen3-ASR* under *Speech recognition* (shown once Qwen3-ASR is
installed), or send `{"audio_asset_id": ..., "engine": "qwen3"}` (or
`"whisper"`) through the API.

When Qwen3-ASR cannot take a request, Whisper transcribes it instead, so a
transcription never fails because of the engine: the model is not
installed, the GPU lacks free memory, the Qwen worker is busy generating
speech for more than 30 seconds, or the language is one Qwen3-ASR does not
support. The result's provenance then records `whisper-large-v3-turbo` and
the reason (`fallback`). `SPEECH_ASR_FALLBACK=false` turns this off
(requests fail with `409`, `422` or `503` instead).

Qwen3-ASR shares a worker process with Qwen3-TTS, which holds one model at
a time: switching between transcription and Qwen3 voices loads the other
model (a few seconds). The worker stops after five idle minutes and returns
its GPU memory. Voice-profile checks (the reference recording and the
spoken consent phrase) always use Whisper.

Qwen3-ASR gives no timestamps of its own, and its separate forced aligner
supports only 11 languages (not Hindi). Virelo therefore cuts the audio at
pauses with voice activity detection into segments of at most 20 seconds
(`SPEECH_QWEN_ASR_SEGMENT_SECONDS`), transcribes them in batches, and uses
each segment as one subtitle cue. Cues are coarser than Whisper's: one cue
can be a few sentences long.

## Evaluated and not adopted

`cyankiwi/Qwen3.8-27B-AWQ-INT4` (an AWQ INT4 quantisation of
`Qwen/Qwen3.8-27B`, Apache-2.0, about 20 GB) was rejected for a single
24 GB L4: about 14.5 tokens/s for one stream (four times slower than
gpt-oss-20b) and only about 15,800 tokens of KV cache in total, too little
context for agent work. It may be worth revisiting across two GPUs or on a
GPU with 48 GB or more. Details: [MODEL_REGISTRY.md](../MODEL_REGISTRY.md).

`QuantTrio/Qwen3-Coder-30B-A3B-Instruct-AWQ` (Apache-2.0, 16.8 GB) runs on
one L4 with 32k context and the `qwen3_coder` tool parser, and passes the
gateway tests, but it did no better than gpt-oss-20b on the coding-team test
(2 of 4 against 2 of 3) with half the context, so gpt-oss-20b stays the
default. Details: [IMPLEMENTATION_STATUS.md](../IMPLEMENTATION_STATUS.md#language-models).

`openai/gpt-oss-120b` (Apache-2.0, 65.8 GB) does not fit a server with
2× L4 and 64 GB of RAM, even with its expert layers offloaded to the CPU.
It needs 128 GB or more of RAM, or one 80–96 GB GPU.

Speech and search models were compared with newer Qwen3 models on public
test sets ([MODEL_REGISTRY.md](../MODEL_REGISTRY.md#speech-to-text)):

- **Qwen3-ASR-1.7B** transcribes more accurately than Whisper
  large-v3-turbo, roughly halving the word error rate in Hindi. It is now an
  optional engine ([above](#speech-to-text-whisper-or-qwen3-asr)); Whisper
  stays the default because it is faster, covers more languages and is
  always loaded. Qwen3-ASR-0.6B was less accurate than 1.7B everywhere
  except English and is not offered.
- **Qwen3-Embedding-0.6B** retrieves worse than BGE-M3 in English, German,
  Hindi and Chinese, so BGE-M3 stays.
- **Qwen3-Reranker-0.6B** ranks slightly better than bge-reranker-v2-m3
  (+1.5 nDCG@10 on average), but the reranking server Virelo uses (TEI)
  cannot run it yet.

## Planned

| Milestone | Models |
| --- | --- |
| M2 | BGE-M3 (embeddings), bge-reranker-v2-m3 (reranking); a model registry with benchmarks and a GPU scheduler |
| M3 | Qwen-Image and FLUX.1-schnell (images, via ComfyUI); Whisper large-v3-turbo (speech to text); Kokoro and Qwen3-TTS (text to speech) |
| M6 | Wan 2.2 TI2V-5B (video) |

FLUX.1-dev is deliberately not used: its licence does not allow
commercial use.
