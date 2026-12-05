# Model registry

Models evaluated for Virelo, with the measurements behind each decision. All measurements are from the
reference server: NVIDIA L4 24 GB, vLLM 0.34.0, `virelo-cli models bench` (prompt of ~30 tokens,
256 output tokens, streaming).

## Chat model (one GPU, resident)

| Model | Licence | Weights | Context on one L4 | TTFT (1 / 4–8 streams) | Decode tok/s per stream | Aggregate tok/s | Tool calling | Decision |
|-------|---------|---------|-------------------|-------------------------|-------------------------|-----------------|--------------|----------|
| openai/gpt-oss-20b (MXFP4) | Apache-2.0 | 13 GB | 65,536 (KV room for many concurrent requests) | 0.051 s / 0.112 s (8) | 59.9 (1) · 31.2 (8) | 246 (8 streams) | Yes (`--tool-call-parser openai`), verified end-to-end | **Default** |
| cyankiwi/gemma-4-26B-A4B-it-qat-AWQ-INT4 (AWQ INT4 of Google's QAT checkpoint) | Apache-2.0 | 17.2 GB (15.6 GiB loaded) | 65,536 with `--gpu-memory-utilization 0.95`: 78,614 tokens of KV cache in total, so one full-length request at a time (vLLM: 1.20×); 0.92 leaves too little for 64k | 0.066 s / 0.169 s (8) | 53.8 (1) · 34.9 (8) | 257 (8 streams) | Yes (`--tool-call-parser gemma4`), verified with a multi-turn tool loop | **Optional alternative** (catalog `gemma-4-26b-a4b-awq`). Text only as tested (`--limit-mm-per-prompt '{"image":0,"video":0}'`); its image understanding is not measured. |
| cyankiwi/Qwen3.8-27B-AWQ-INT4 (community AWQ quant) | Apache-2.0 (base model); quant as published | 20 GB | ~15,800 tokens of KV cache in total: at most one 12k request plus a little; 16k fails to start | 0.178 s / 0.485 s (4) | 14.5 (1) · 13.4 (4) | 52 (4 streams) | Not tested | Rejected for a single L4: 4× slower and too little context for agent work. Reconsider with tensor parallelism across two GPUs, or on a 48 GB+ GPU. |

Notes:
- The Qwen run used `--limit-mm-per-prompt '{"image":0,"video":0}'` (text only) and `--gpu-memory-utilization 0.97`. With the vision encoder enabled, no KV cache memory is left at all.
- Quality check (2026-12-05): eight deterministic checks, each run three times per model: a weather tool loop
  (both cities looked up, the answer uses both results), JSON output, arithmetic, a syllogism, an exact
  three-bullet format, an English→German translation, and finding one fact in a ~9,000-word document.
  gpt-oss-20b passed 23 of 24 (once it refused the long-document question); Gemma 4 26B-A4B passed 24 of 24.
  Both are near the ceiling, so this shows Gemma 4 is a capable replacement, not that it is better. Gemma 4
  ran with its default chat template (thinking off), gpt-oss-20b with its default reasoning, so Gemma 4's
  replies arrived sooner in wall time even at similar tokens/s. Script:
  [infrastructure/inference/qcheck.py](infrastructure/inference/qcheck.py), run in the api container with
  `docker exec -i -e BASE=http://llm:8000/v1 -e MODEL=virelo-chat virelo-api-1 python3 - < infrastructure/inference/qcheck.py`.
- Benchmark commands:
  ```sh
  ./infrastructure/install/stack.sh exec api virelo-cli models bench --requests 8 --concurrency 8
  # a second model on another GPU: start a vLLM container on that GPU, then
  ./infrastructure/install/stack.sh run --rm --no-deps -e VIRELO_LLM_BASE_URL=http://<container>:8000/v1 \
      -e VIRELO_LLM_MODEL=<served-name> api virelo-cli models bench --requests 8 --concurrency 4
  ```

## Larger chat models

| Model | Licence | Weights | Why it does not fit the reference server | Decision |
|-------|---------|---------|-------------------------------------------|----------|
| openai/gpt-oss-120b (MXFP4; `ggml-org/gpt-oss-120b-GGUF` for llama.cpp) | Apache-2.0 | 65.8 GB | Only about 21 GB fits on one L4, so about 45 GB of expert layers would have to stay in system RAM (llama.cpp `--n-cpu-moe`). The server has 61 GiB of RAM, and the running stack already uses about 33 GiB of it (ComfyUI's model cache alone about 20 GiB), with swap full. Not benchmarked. | Not feasible on 2× L4 with 64 GB RAM, even in place of gpt-oss-20b. Reconsider with 128 GB+ RAM (CPU-offloaded, roughly 15–30 tok/s for one user, according to community reports) or a single 80–96 GB GPU (fully on the GPU, served by vLLM). |

Models with hundreds of billions of parameters (Kimi K3.x, DeepSeek V4.x, GLM-5.x and similar) need several
hundred GB of GPU memory even at 4 bits, so they are out of scope for self-hosted single-server installs.
They can be reached through bring-your-own provider keys (off by default).

## CPU mode

| Model | Licence | Status |
|-------|---------|--------|
| ggml-org/Qwen3.5-4B-GGUF (Q4_K_M) via llama.cpp | Apache-2.0 | Default for `install.sh --cpu-only`, with thinking off (`--reasoning off`). Measured below. |

Measured 2026-12-05 on the reference server's CPU (AMD EPYC 9015), llama.cpp `server-b12973` pinned to 8 of
its 16 threads, 8k context, `virelo-cli models bench`:

| Thinking | TTFT (1 / 4 streams) | Decode tok/s per stream | Aggregate tok/s | `qcheck.py` |
|----------|----------------------|-------------------------|-----------------|-------------|
| off (default) | 0.091 s / 0.506 s | 28.7 (1) · 12.6 (4) | 47.6 (4 streams) | 6/8 in all three runs, about 8 s for the whole check: tool loop, JSON, logic, format and translation right; two-step arithmetic wrong; the 9,000-word document does not fit in 8k tokens |
| on | not benchmarked | — | — | 5/8 in one run, about 5 minutes: arithmetic right, but a one-sentence translation took 19–76 s and twice the thinking used up the 2,048-token reply budget, leaving an empty answer |

## Planned (M2/M3; GPU1)

Embeddings: BGE-M3, bge-reranker-v2-m3. Image: Qwen-Image, FLUX.1-schnell (FLUX.1-dev is excluded because of
its non-commercial licence). Speech: Whisper large-v3-turbo, Kokoro, Qwen3-TTS. Video: Wan 2.2 TI2V-5B.
Licences are in [MODEL_LICENSES.md](MODEL_LICENSES.md).
