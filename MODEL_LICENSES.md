# Model licences

Virelo does not include model weights. The installer and `virelo-cli models
pull` download them from Hugging Face into `/srv/virelo/models` on your own
machine. Each model keeps the licence its publisher gives it; Virelo's AGPL
does not apply to the weights.

**Policy.** Every default and planned model below has a licence that allows
commercial and non-commercial use (Apache-2.0 or MIT). Models with
non-commercial licences are not used as defaults, even when they score
better.

Licences below were read from each model's Hugging Face model card
(the `license` field of the card metadata) when this file was written.
Publishers can change a card; check it again before you rely on it.

## In use (M1)

| Model | Hugging Face repo | Role | Licence | Notes |
| --- | --- | --- | --- | --- |
| gpt-oss-20b | `openai/gpt-oss-20b` | Default chat model in GPU mode, served by vLLM as `virelo-chat` | Apache-2.0 | The repo also ships a short `USAGE_POLICY` (comply with applicable law). Not gated. About 14 GB downloaded. |
| Qwen3.5-4B (GGUF, Q4_K_M) | `ggml-org/Qwen3.5-4B-GGUF` (base model `Qwen/Qwen3.5-4B`) | Default chat model in CPU mode, served by llama.cpp | Apache-2.0 | Only the file `Qwen3.5-4B-Q4_K_M.gguf` is downloaded, by `install.sh --cpu-only`. CPU mode is not yet tested end to end. |

## Evaluated and not adopted

| Model | Hugging Face repo | Licence | Status |
| --- | --- | --- | --- |
| Qwen3.8-27B, AWQ INT4 quantisation | `cyankiwi/Qwen3.8-27B-AWQ-INT4` (base `Qwen/Qwen3.8-27B`) | Apache-2.0 (quant and base model, per their model cards) | Rejected for a single 24 GB L4: too slow and too little room for context. Measurements in [MODEL_REGISTRY.md](MODEL_REGISTRY.md). |

## Planned

None of these are downloaded or used yet.

| Model | Hugging Face repo | Milestone | Licence |
| --- | --- | --- | --- |
| BGE-M3 (embeddings) | `BAAI/bge-m3` | M2 | MIT |
| bge-reranker-v2-m3 | `BAAI/bge-reranker-v2-m3` | M2 | Apache-2.0 |
| FLUX.1-schnell (image) | `black-forest-labs/FLUX.1-schnell` | M3 | Apache-2.0. Gated on Hugging Face (automatic approval): store a token with `install.sh --hf-token-file`. |
| Qwen-Image (image) | `Qwen/Qwen-Image` | M3 | Apache-2.0 |
| Whisper large-v3-turbo (speech to text) | `openai/whisper-large-v3-turbo` | M3 | MIT |
| Kokoro-82M (text to speech) | `hexgrad/Kokoro-82M` | M3 | Apache-2.0 |
| Qwen3-TTS (text to speech) | `Qwen/Qwen3-TTS-12Hz-*` (0.6B and 1.7B variants) | M3 | Apache-2.0 (all variants checked) |
| Wan 2.2 TI2V-5B (video) | `Wan-AI/Wan2.2-TI2V-5B` | M6 | Apache-2.0 |

## Deliberately not used

| Model | Reason |
| --- | --- |
| FLUX.1-dev (`black-forest-labs/FLUX.1-dev`) | Its licence is the "FLUX.1 [dev] Non-Commercial License". Virelo uses FLUX.1-schnell (Apache-2.0) instead. |

## Your own models

Administrators can download any model with `virelo-cli models pull` and point
`/srv/virelo/config/llm.env` at it. You are responsible for following the
licence of any model you choose. Check the model card before you download.
