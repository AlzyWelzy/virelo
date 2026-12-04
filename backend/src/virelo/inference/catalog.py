# SPDX-License-Identifier: AGPL-3.0-or-later
"""The built-in model catalog: open-weight models Virelo knows how to run, with their licences.

Only models whose licence permits free use are listed. `commercial_use` is informational, for people who run
Virelo in a business; it is never used to gate anything. An administrator can add more models through the
API; catalog entries are re-synced on start-up without touching their install status.
"""

from __future__ import annotations

from typing import Any

CATALOG: list[dict[str, Any]] = [
    # chat
    dict(
        id="gpt-oss-20b",
        task="chat",
        repo="openai/gpt-oss-20b",
        backend="vllm",
        license="Apache-2.0",
        size_gb=13.8,
        vram_gb=19.5,
        gpu=0,
        default_for_task=True,
        exclude=["original/*", "metal/*"],
        notes="Default chat model (MXFP4). Tool calling verified.",
    ),
    dict(
        id="qwen3.5-4b-gguf",
        task="chat",
        repo="ggml-org/Qwen3.5-4B-GGUF",
        backend="llama.cpp",
        license="Apache-2.0",
        size_gb=2.7,
        vram_gb=0,
        include=["Qwen3.5-4B-Q4_K_M.gguf"],
        notes="CPU-only installations.",
    ),
    # knowledge
    dict(
        id="bge-m3",
        task="embedding",
        repo="BAAI/bge-m3",
        backend="tei",
        license="MIT",
        size_gb=2.3,
        vram_gb=1.5,
        gpu=1,
        default_for_task=True,
        exclude=["onnx/*", "imgs/*", "*.jpg", "*.safetensors"],  # only PyTorch weights are published
        notes="Multilingual dense embeddings, 1024 dimensions, 8k tokens.",
    ),
    dict(
        id="bge-reranker-v2-m3",
        task="rerank",
        repo="BAAI/bge-reranker-v2-m3",
        backend="tei",
        license="Apache-2.0",
        size_gb=2.3,
        vram_gb=1.5,
        gpu=1,
        default_for_task=True,
        exclude=["onnx/*", "*.bin"],
        notes="Cross-encoder reranker.",
    ),
    # speech
    dict(
        id="whisper-large-v3-turbo",
        task="asr",
        repo="openai/whisper-large-v3-turbo",
        backend="speech",
        license="MIT",
        size_gb=1.6,
        vram_gb=3,
        gpu=1,
        default_for_task=True,
        exclude=["*.bin", "flax_model*", "tf_model*"],
        notes="Transcription, 99 languages.",
    ),
    dict(
        id="kokoro-82m",
        task="tts",
        repo="hexgrad/Kokoro-82M",
        backend="speech",
        license="Apache-2.0",
        size_gb=0.4,
        vram_gb=1,
        gpu=1,
        default_for_task=True,
        notes="Fast text-to-speech, preset voices.",
    ),
    # image
    dict(
        id="flux.1-schnell",
        task="image",
        repo="Comfy-Org/flux1-schnell",
        backend="comfyui",
        license="Apache-2.0",
        size_gb=17.2,
        vram_gb=16,
        gpu=1,
        default_for_task=True,
        notes="Fast text-to-image (4 steps).",
    ),
    dict(
        id="qwen-image",
        task="image",
        repo="Comfy-Org/Qwen-Image_ComfyUI",
        backend="comfyui",
        license="Apache-2.0",
        size_gb=29,
        vram_gb=22,
        gpu=1,
        notes="High-quality text-to-image with strong text rendering; slower.",
    ),
    # video
    dict(
        id="wan2.2-ti2v-5b",
        task="video",
        repo="Comfy-Org/Wan_2.2_ComfyUI_Repackaged",
        backend="comfyui",
        license="Apache-2.0",
        size_gb=16,
        vram_gb=20,
        gpu=1,
        default_for_task=True,
        include=[
            "split_files/diffusion_models/wan2.2_ti2v_5B_fp16.safetensors",
            "split_files/vae/wan2.2_vae.safetensors",
            "split_files/text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors",
        ],
        notes="Text/image-to-video, 720p, ~5 s clips.",
    ),
]
