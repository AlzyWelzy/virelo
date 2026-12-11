# Model registry

Models evaluated for Virelo, with the measurements behind each decision. All measurements are from the
reference server: NVIDIA L4 24 GB, vLLM 0.34.0, `virelo-cli models bench` (prompt of ~30 tokens,
256 output tokens, streaming).

## Chat model (one GPU, resident)

| Model | Licence | Weights | Context on one L4 | TTFT (1 / 4–8 streams) | Decode tok/s per stream | Aggregate tok/s | Tool calling | Decision |
|-------|---------|---------|-------------------|-------------------------|-------------------------|-----------------|--------------|----------|
| openai/gpt-oss-20b (MXFP4) | Apache-2.0 | 13 GB | 65,536 (KV room for many concurrent requests) | 0.051 s / 0.112 s (8) | 59.9 (1) · 31.2 (8) | 246 (8 streams) | Yes (`--tool-call-parser openai`), verified end-to-end | **Default** |
| cyankiwi/gemma-4-26B-A4B-it-qat-AWQ-INT4 (AWQ INT4 of Google's QAT checkpoint) | Apache-2.0 | 17.2 GB (15.6 GiB loaded) | 65,536 with `--gpu-memory-utilization 0.95`: 78,614 tokens of KV cache in total, so one full-length request at a time (vLLM: 1.20×); 0.92 leaves too little for 64k | 0.066 s / 0.169 s (8) | 53.8 (1) · 34.9 (8) | 257 (8 streams) | Yes (`--tool-call-parser gemma4`), verified with a multi-turn tool loop | **Optional alternative** (catalog `gemma-4-26b-a4b-awq`). Text only as tested (`--limit-mm-per-prompt '{"image":0,"video":0}'`); its image understanding is not measured. |
| QuantTrio/Qwen3-Coder-30B-A3B-Instruct-AWQ (community AWQ quant, rev c58857a) | Apache-2.0 | 16.8 GB | 32,768 max_len at `--gpu-memory-utilization 0.95` | Not measured | Not measured | Not measured | Gateway e2e 5/5; tools via `qwen3_coder` parser | Not adopted (2026-12-11): coding-team e2e 2 of 4 (one failure possibly environmental), gpt-oss-20b 2 of 3 with twice the context. |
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

## Speech to text

Compared 2026-12-05 on GPU 1 (L4) with [infrastructure/inference/eval](infrastructure/inference/eval/README.md):
40 LibriSpeech test-clean clips (English) and 40 FLEURS test clips each for Hindi, German and Chinese, the
language given to every model. Word error rate after Unicode normalisation with punctuation removed;
character error rate for Chinese. Lower is better.

| Model | Licence | Weights | English WER | Hindi WER | German WER | Chinese CER | Decision |
|-------|---------|---------|-------------|-----------|------------|-------------|----------|
| Whisper large-v3-turbo (`mobiuslabsgmbh/faster-whisper-large-v3-turbo`, float16, through Virelo's speech service) | MIT | 1.6 GB | 2.17 % | 37.1 % | 3.85 % | 7.50 % | **Default** |
| Qwen/Qwen3-ASR-1.7B (bf16, transformers, whole clips) | Apache-2.0 | 4.4 GB; 4.7 GB GPU peak | 2.04 % | 18.8 % | 3.03 % | 5.97 % | Better on every language |
| Qwen/Qwen3-ASR-1.7B through Virelo's speech service (`engine=qwen3`: voice-activity segments, 1 s of silence around each) | Apache-2.0 | as above | **1.40 %** | **18.1 %** | **2.91 %** | **5.28 %** | **Optional engine** ([docs/models.md](docs/models.md#speech-to-text-whisper-or-qwen3-asr)) |
| Qwen/Qwen3-ASR-0.6B (bf16, transformers, whole clips) | Apache-2.0 | 1.8 GB; 1.9 GB GPU peak | 1.91 % | 25.1 % | 5.13 % | 6.18 % | Worse than 1.7B except in English; not offered |

Notes:
- Hindi is the clear difference. Whisper writes Hindi phonetically and often misspells it ("सुरुबात" for
  "शुरुआत", "सासन" for "शासन"); Qwen3-ASR-1.7B made fewer errors on 38 of the 40 Hindi clips and tied on 2.
  Elsewhere the gains are small, and 40 clips per language cannot separate differences of a few tenths of a
  point (English).
- Truncated transcripts (under 85 % of the reference length) were equally rare for all three systems (3–4
  clips, mostly the same ones), so the comparison is not skewed by output limits.
- Speed: Whisper 22–44× real time in Virelo's CTranslate2 service; Qwen3-ASR-1.7B 5–20× through the same
  service (Hindi slowest; one clip per request, so batching does not help here) and 20× on a 295-second
  recording in four languages (24 segments, batched). Qwen3-ASR also has a vLLM backend, not used.
- Segments: Qwen3-ASR gives no timestamps, and `Qwen/Qwen3-ForcedAligner-0.6B` supports 11 languages (not
  Hindi), so the speech service cuts audio at pauses (Silero VAD, at most 20 s per segment) and uses each
  segment as a subtitle cue. Cut tightly at the speech, Qwen3-ASR spelt numbers out ("सत्तर" for "70",
  "一百五十" for "150") and made more errors (Hindi 19.5 %, German 3.73 %, Chinese 7.22 %); with 1 s of
  silence added around each segment it matched or beat whole clips in every language (table above).
- Voice-profile checks (reference recording, spoken consent phrase) stay on Whisper: it is always loaded,
  and the consent threshold was calibrated on its transcripts.

## Search (embeddings and reranking)

Compared 2026-12-05 on GPU 1 with the same scripts: MIRACL (MTEB's hard-negatives dev set, 200 queries per
language; 63k–179k passages each) in English, German, Hindi and Chinese, and SciFact (300 queries, 5,183
abstracts). nDCG@10 in %, higher is better. The rerankers re-order BGE-M3's top 20.

| Model | Licence | MIRACL en | de | hi | zh | SciFact | Mean | Decision |
|-------|---------|-----------|----|----|----|---------|------|----------|
| BAAI/bge-m3 (dense) | MIT | **54.9** | **57.6** | **60.3** | **62.4** | 62.9 | **59.6** | **Default** |
| Qwen/Qwen3-Embedding-0.6B (dense, with its query instruction) | Apache-2.0 | 50.4 | 54.5 | 50.9 | 60.4 | **69.6** | 57.1 | Not adopted |
| BGE-M3 → BAAI/bge-reranker-v2-m3 | Apache-2.0 | **62.4** | 63.3 | 67.3 | 65.6 | 70.6 | 65.8 | **Default** |
| BGE-M3 → Qwen3-Reranker-0.6B (`tomaarsen/Qwen3-Reranker-0.6B-seq-cls`, with its prompt format) | Apache-2.0 | 61.9 | **64.9** | **70.0** | **67.8** | **72.0** | **67.3** | Not adopted for now |

Notes:
- Qwen3-Embedding-0.6B is better only on English scientific abstracts (SciFact) and worse on all four MIRACL
  languages, most of all Hindi (−9.4); recall@20 drops from 84.4 % to 74.7 % there. It is also slower to index:
  TEI on one L4 embedded 178–243 passages/s in English, German and Chinese, but 59 in Hindi, where its
  tokenizer produces many more tokens (BGE-M3: 335–443 passages/s in all four). Switching the embedding
  model would also mean re-indexing every document.
- Qwen3-Reranker-0.6B adds 1.5 points on average (most in Hindi, +2.7) and is slightly worse in English. TEI
  1.10, which serves Virelo's reranker, cannot run Qwen3 as a classifier ("`classifier` model type is not
  supported for Qwen3"), so it was scored with transformers; adopting it needs another serving path. Worth
  revisiting when TEI supports it.
- Virelo's own search reranks up to 40 candidates from dense and keyword search combined; this test reranks
  the dense top 20 only.

## Planned (M2/M3; GPU1)

Embeddings: BGE-M3, bge-reranker-v2-m3. Image: Qwen-Image, FLUX.1-schnell (FLUX.1-dev is excluded because of
its non-commercial licence). Speech: Whisper large-v3-turbo, Kokoro, Qwen3-TTS. Video: Wan 2.2 TI2V-5B.
Licences are in [MODEL_LICENSES.md](MODEL_LICENSES.md).
