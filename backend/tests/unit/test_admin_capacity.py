# SPDX-License-Identifier: AGPL-3.0-or-later
"""Model runtime metadata, usage attribution to catalog models (incl. media), and inference service probes."""

from __future__ import annotations

import httpx
import pytest

from virelo.inference.catalog import CATALOG
from virelo.services import capacity as C


def test_runtime_for_media_and_text_tasks():
    assert C.runtime_for("image") == {
        "service": "comfyui",
        "kinds": ["image.generate"],
        "queues": ["gpu1-media"],
    }
    assert C.runtime_for("video")["queues"] == ["gpu1-media"]
    assert C.runtime_for("upscale")["kinds"] == ["image.upscale"]
    assert C.runtime_for("tts") == {"service": "speech", "kinds": ["speech.tts"], "queues": ["gpu1-speech"]}
    assert C.runtime_for("asr")["queues"] == ["gpu1-speech"]
    assert C.runtime_for("embedding")["queues"] == ["cpu-default"]
    assert C.runtime_for("chat") == {"service": "llm", "kinds": [], "queues": []}
    assert C.runtime_for("unknown") == {"service": "", "kinds": [], "queues": []}


def test_every_catalog_task_has_a_runtime():
    assert {e["task"] for e in CATALOG} <= set(C.TASK_RUNTIME)


def test_model_keys_include_comfy_file_names():
    flux = next(e for e in CATALOG if e["id"] == "flux.1-schnell")
    assert "flux1-schnell-fp8.safetensors" in C.model_keys(flux)
    qwen = next(e for e in CATALOG if e["id"] == "qwen-image")
    assert "qwen_image_2512_fp8_e4m3fn.safetensors" in C.model_keys(qwen)


def test_attribute_usage_to_media_and_speech_models():
    rows = [
        # A Qwen-Image job loads the diffusion model, text encoder, VAE and the Lightning LoRA.
        (
            (
                "qwen_image_2512_fp8_e4m3fn.safetensors,qwen_2.5_vl_7b_fp8_scaled.safetensors,"
                "qwen_image_vae.safetensors,Qwen-Image-2512-Lightning-8steps-V1.0-bf16.safetensors"
            ),
            "images",
            "images",
            2,
            2.0,
            56.0,
        ),
        ("flux1-schnell-fp8.safetensors", "images", "images", 10, 10.0, 80.0),
        ("kokoro-82m", "speech_seconds", "seconds", 4, 120.0, 6.0),
        ("whisper-large-v3-turbo", "speech_seconds", "seconds", 1, 600.0, 0.0),
        ("", "llm_tokens", "tokens", 3, 900.0, 0.0),  # no model recorded: ignored
        ("some-unknown.safetensors", "images", "images", 1, 1.0, 1.0),
    ]
    out = C.attribute_usage(rows)
    assert out["flux.1-schnell"] == [
        {
            "kind": "images",
            "unit": "images",
            "events": 10,
            "quantity": 10.0,
            "gpu_seconds": 80.0,
            "gpu_seconds_per_unit": 8.0,
        }
    ]
    assert out["qwen-image"][0]["gpu_seconds_per_unit"] == 28.0
    assert out["qwen-image-lightning"][0]["events"] == 2  # counted for every model the job used
    assert out["kokoro-82m"][0]["gpu_seconds_per_unit"] == 0.05
    assert out["whisper-large-v3-turbo"][0]["gpu_seconds_per_unit"] is None  # no GPU time recorded
    assert "some-unknown.safetensors" not in str(out)


def test_attribute_usage_matches_registry_models_by_id_and_repo():
    extra = [{"id": "my-model", "repo": "acme/my-model-7b"}]
    out = C.attribute_usage([("acme/my-model-7b", "llm_tokens", "tokens", 1, 50.0, 0.0)], extra)
    assert out["my-model"][0]["quantity"] == 50.0


@pytest.fixture
def services(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        host, path = request.url.host, request.url.path
        if host == "llm":
            return httpx.Response(
                200, json={"data": [{"id": "gpt-oss-20b", "root": "/models/openai/gpt-oss-20b"}]}
            )
        if host == "embed":
            return httpx.Response(200, json={})
        if host == "rerank":
            raise httpx.ConnectError("refused", request=request)
        if host == "comfyui" and path == "/system_stats":
            return httpx.Response(
                200,
                json={
                    "system": {"comfyui_version": "0.3.99"},
                    "devices": [
                        {"name": "cuda:0 NVIDIA L4", "vram_total": 24 * 1024**3, "vram_free": 8 * 1024**3}
                    ],
                },
            )
        if host == "speech":
            return httpx.Response(
                503, json={"status": "loading", "models": {"tts": {"ready": True}, "asr": {"ready": False}}}
            )
        return httpx.Response(404)

    monkeypatch.setattr(C, "TRANSPORT", httpx.MockTransport(handler))


async def test_probe_services_in_gpu_mode(services, monkeypatch):
    from virelo.config import get_settings

    monkeypatch.setattr(get_settings(), "gpu_count", 2)
    by = {s["service"]: s for s in await C.probe_services()}
    assert by["llm"]["ok"] and by["llm"]["served"] == ["/models/openai/gpt-oss-20b"]
    assert by["embed"]["ok"] and not by["rerank"]["ok"] and by["rerank"]["detail"] == "ConnectError"
    assert by["comfyui"]["devices"] == [
        {"name": "cuda:0 NVIDIA L4", "vram_total_mb": 24576, "vram_free_mb": 8192}
    ]
    assert by["comfyui"]["detail"] == "ComfyUI 0.3.99"
    assert not by["speech"]["ok"] and by["speech"]["detail"] == "loading"
    assert by["speech"]["models"] == {"tts": True, "asr": False}
    assert all(s["expected"] for s in by.values())


async def test_gpu_services_are_not_expected_in_cpu_mode(services, monkeypatch):
    from virelo.config import get_settings

    monkeypatch.setattr(get_settings(), "gpu_count", 0)
    by = {s["service"]: s for s in await C.probe_services()}
    assert not by["comfyui"]["expected"] and not by["speech"]["expected"] and by["llm"]["expected"]
