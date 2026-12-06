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

## In use

| Model | Hugging Face repo @ commit | Role | Licence | Notes |
| --- | --- | --- | --- | --- |
| gpt-oss-20b | `openai/gpt-oss-20b` | Default chat model in GPU mode, served by vLLM as `virelo-chat` | Apache-2.0 | The repo also ships a short `USAGE_POLICY` (comply with applicable law). Not gated. About 14 GB downloaded. |
| Qwen3.5-4B (GGUF, Q4_K_M) | `ggml-org/Qwen3.5-4B-GGUF` (base model `Qwen/Qwen3.5-4B`) | Default chat model in CPU mode, served by llama.cpp | Apache-2.0 | Only `Qwen3.5-4B-Q4_K_M.gguf` is downloaded, by `install.sh --cpu-only`. |
| Qwen2.5-Coder-1.5B | `Qwen/Qwen2.5-Coder-1.5B` | Optional autocomplete (fill-in-the-middle) model, served by vLLM as `virelo-autocomplete` with FP8 weights (`install.sh --autocomplete`) | Apache-2.0 | Base model, not the instruct variant. Only the 0.5B, 1.5B, 7B, 14B and 32B Qwen2.5-Coder models are Apache-2.0; the 3B is under a research licence and is not used. |
| BGE-M3 | `BAAI/bge-m3` | Embeddings for the knowledge base (TEI) | MIT | PyTorch weights only. |
| bge-reranker-v2-m3 | `BAAI/bge-reranker-v2-m3` | Reranking search results (TEI) | Apache-2.0 | |
| FLUX.1 [schnell] fp8 | `Comfy-Org/flux1-schnell` @ `d31e040` (upstream `black-forest-labs/FLUX.1-schnell`) | Fast text-to-image (ComfyUI) | Apache-2.0 | Comfy-Org's single-file repackaging; not gated. |
| Qwen-Image-2512 fp8, Qwen2.5-VL-7B text encoder, VAE | `Comfy-Org/Qwen-Image_ComfyUI` @ `1f12b17` (upstream `Qwen/Qwen-Image-2512`) | High-quality text-to-image | Apache-2.0 | |
| Qwen-Image-2512 Lightning 8-step LoRA | `lightx2v/Qwen-Image-2512-Lightning` @ `4609161` | Speeds Qwen-Image up to 8 steps | Apache-2.0 | |
| FLUX.2 [klein] 4B, Qwen3-4B text encoder, VAE | `Comfy-Org/flux2-klein` @ `5b3abca` (upstream `black-forest-labs/FLUX.2-klein-4B`) | Image editing | Apache-2.0 | |
| Wan 2.2 TI2V-5B, UMT5-XXL fp8, VAE | `Comfy-Org/Wan_2.2_ComfyUI_Repackaged` @ `5df3a4a` (upstream `Wan-AI/Wan2.2-TI2V-5B`) | Text- and image-to-video | Apache-2.0 | |
| Real-ESRGAN x4plus | `Comfy-Org/Real-ESRGAN_repackaged` @ `5fd49b7` (upstream `xinntao/Real-ESRGAN`) | Image upscaling | BSD-3-Clause | |
| Kokoro-82M | `hexgrad/Kokoro-82M` @ `f3ff357` | Text to speech | Apache-2.0 | |
| faster-whisper large-v3-turbo | `mobiuslabsgmbh/faster-whisper-large-v3-turbo` @ `0a363e9` (upstream `openai/whisper-large-v3-turbo`) | Transcription and subtitles | MIT | CTranslate2 conversion. |
| Qwen3-TTS 1.7B VoiceDesign | `Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign` @ `5ecdb67` | Text to speech: a new voice from a description | Apache-2.0 | Always downloaded with the speech models (4.5 GB). |
| Qwen3-TTS 1.7B CustomVoice | `Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice` @ `0c0e305` | Text to speech: 9 preset speakers, with style instructions | Apache-2.0 | Downloaded when `VIRELO_QWEN_TTS_SIZE=1.7b` (the default). |
| Qwen3-TTS 1.7B Base | `Qwen/Qwen3-TTS-12Hz-1.7B-Base` @ `fd4b254` | Voice cloning from a consented voice profile | Apache-2.0 | Downloaded when `VIRELO_QWEN_TTS_SIZE=1.7b`. |
| Qwen3-TTS 0.6B CustomVoice | `Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice` @ `85e237c` | Preset speakers on smaller GPUs (no style instructions) | Apache-2.0 | Downloaded when `VIRELO_QWEN_TTS_SIZE=0.6b`. |
| Qwen3-TTS 0.6B Base | `Qwen/Qwen3-TTS-12Hz-0.6B-Base` @ `5d83992` | Voice cloning on smaller GPUs | Apache-2.0 | Downloaded when `VIRELO_QWEN_TTS_SIZE=0.6b`. |

## Optional (in the catalog, not downloaded by default)

| Model | Hugging Face repo @ commit | Role | Licence | Notes |
| --- | --- | --- | --- | --- |
| Gemma 4 26B-A4B, AWQ INT4 | `cyankiwi/gemma-4-26B-A4B-it-qat-AWQ-INT4` @ `7637300` (base `google/gemma-4-26B-A4B-it-qat-q4_0-unquantized`, from `google/gemma-4-26B-A4B-it`) | Alternative chat model in GPU mode | Apache-2.0 | Licence read from the quantisation's card and Google's base model card; the card links Google's Gemma 4 licence page, which is Apache 2.0. Not gated. About 17.2 GB. |
| Qwen3-ASR 1.7B | `Qwen/Qwen3-ASR-1.7B` @ `7278e1e` | Optional speech-to-text engine (`VIRELO_ASR_ENGINE=qwen3`, or `engine` per job); Whisper stays the default and the fallback | Apache-2.0 | Licence read from the model card on 2026-12-05. Not gated. About 4.7 GB. More accurate than Whisper large-v3-turbo, above all in Hindi; see [MODEL_REGISTRY.md](MODEL_REGISTRY.md#speech-to-text) and [docs/models.md](docs/models.md#speech-to-text-whisper-or-qwen3-asr). |

The image, video and speech models are downloaded by `services/comfyui/scripts/pull-models.sh` and
`services/speech/scripts/pull-models.sh`, or one by one from the admin console (Models → Install), each pinned
to the commit above. Each Qwen3-TTS repository contains its own copy of the speech tokenizer
(`Qwen/Qwen3-TTS-Tokenizer-12Hz`, Apache-2.0), so that repository is not downloaded separately. Voice cloning
is only possible from a voice profile whose speaker consented; see [docs/VOICE.md](docs/VOICE.md).

## Evaluated and not adopted

| Model | Hugging Face repo | Licence | Status |
| --- | --- | --- | --- |
| Qwen3.8-27B, AWQ INT4 quantisation | `cyankiwi/Qwen3.8-27B-AWQ-INT4` (base `Qwen/Qwen3.8-27B`) | Apache-2.0 (quant and base model, per their model cards) | Rejected for a single 24 GB L4: too slow and too little room for context. Measurements in [MODEL_REGISTRY.md](MODEL_REGISTRY.md). |
| gpt-oss-120b | `openai/gpt-oss-120b` | Apache-2.0 | Too large for the reference server (65.8 GB of weights, 64 GB of RAM). See [MODEL_REGISTRY.md](MODEL_REGISTRY.md). |
| Qwen3-ASR 0.6B | `Qwen/Qwen3-ASR-0.6B` @ `5eb1441` | Apache-2.0 | Less accurate than Qwen3-ASR-1.7B except in English; 1.7B is the optional engine. See [MODEL_REGISTRY.md](MODEL_REGISTRY.md#speech-to-text). |
| Qwen3-ForcedAligner 0.6B | `Qwen/Qwen3-ForcedAligner-0.6B` | Apache-2.0 | Not used: timestamps for 11 languages only (not Hindi). Subtitle cues come from voice activity detection instead. |
| Qwen3-Embedding-0.6B | `Qwen/Qwen3-Embedding-0.6B` @ `97b0c61` | Apache-2.0 | Worse than BGE-M3 on multilingual retrieval. See [MODEL_REGISTRY.md](MODEL_REGISTRY.md#search-embeddings-and-reranking). |
| Qwen3-Reranker-0.6B (sequence-classification conversion) | `tomaarsen/Qwen3-Reranker-0.6B-seq-cls` @ `6a5829f` (from `Qwen/Qwen3-Reranker-0.6B`) | Apache-2.0 | Slightly better than bge-reranker-v2-m3, but Virelo's reranking server (TEI 1.10) cannot run it. See [MODEL_REGISTRY.md](MODEL_REGISTRY.md#search-embeddings-and-reranking). |

## Deliberately not used

| Model | Reason |
| --- | --- |
| FLUX.1-dev (`black-forest-labs/FLUX.1-dev`) | Its licence is the "FLUX.1 [dev] Non-Commercial License". Virelo uses FLUX.1-schnell (Apache-2.0) instead. |

## Your own models

Administrators can download any model with `virelo-cli models pull` and point
`/srv/virelo/config/llm.env` at it. You are responsible for following the
licence of any model you choose. Check the model card before you download.
