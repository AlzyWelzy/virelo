# Model registry

Models evaluated for Virelo, with the measurements behind each decision. All measurements are from the
reference server: NVIDIA L4 24 GB, vLLM 0.34.0, `virelo-cli models bench` (prompt of ~30 tokens,
256 output tokens, streaming).

## Chat model (one GPU, resident)

| Model | Licence | Weights | Context on one L4 | TTFT (1 / 4–8 streams) | Decode tok/s per stream | Aggregate tok/s | Tool calling | Decision |
|-------|---------|---------|-------------------|-------------------------|-------------------------|-----------------|--------------|----------|
| openai/gpt-oss-20b (MXFP4) | Apache-2.0 | 13 GB | 65,536 (KV room for many concurrent requests) | 0.051 s / 0.112 s (8) | 59.9 (1) · 31.2 (8) | 246 (8 streams) | Yes (`--tool-call-parser openai`), verified end-to-end | **Default** |
| cyankiwi/Qwen3.8-27B-AWQ-INT4 (community AWQ quant) | Apache-2.0 (base model); quant as published | 20 GB | ~15,800 tokens of KV cache in total: at most one 12k request plus a little; 16k fails to start | 0.178 s / 0.485 s (4) | 14.5 (1) · 13.4 (4) | 52 (4 streams) | Not tested | Rejected for a single L4: 4× slower and too little context for agent work. Reconsider with tensor parallelism across two GPUs, or on a 48 GB+ GPU. |

Notes:
- The Qwen run used `--limit-mm-per-prompt '{"image":0,"video":0}'` (text only) and `--gpu-memory-utilization 0.97`. With the vision encoder enabled, no KV cache memory is left at all.
- Benchmark commands:
  ```sh
  ./infrastructure/install/stack.sh exec api virelo-cli models bench --requests 8 --concurrency 8
  # a second model on another GPU: start a vLLM container on that GPU, then
  ./infrastructure/install/stack.sh run --rm --no-deps -e VIRELO_LLM_BASE_URL=http://<container>:8000/v1 \
      -e VIRELO_LLM_MODEL=<served-name> api virelo-cli models bench --requests 8 --concurrency 4
  ```

## CPU mode

| Model | Licence | Status |
|-------|---------|--------|
| ggml-org/Qwen3.5-4B-GGUF (Q4_K_M) via llama.cpp | Apache-2.0 | Default for `install.sh --cpu-only`. **Not benchmarked yet.** |

## Planned (M2/M3; GPU1)

Embeddings: BGE-M3, bge-reranker-v2-m3. Image: Qwen-Image, FLUX.1-schnell (FLUX.1-dev is excluded because of
its non-commercial licence). Speech: Whisper large-v3-turbo, Kokoro, Qwen3-TTS. Video: Wan 2.2 TI2V-5B.
Licences are in [MODEL_LICENSES.md](MODEL_LICENSES.md).
