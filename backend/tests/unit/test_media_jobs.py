# SPDX-License-Identifier: AGPL-3.0-or-later
"""Media job kinds: registration, input bounds, frame maths and error mapping (no GPU needed)."""

from __future__ import annotations

import uuid

import pytest
from pydantic import ValidationError
from temporalio.exceptions import ApplicationError

from virelo.jobs import handlers  # noqa: F401  (registers kinds)
from virelo.jobs.base import KINDS, JobContext
from virelo.jobs.handlers import media
from virelo.media.comfy import ComfyOutput, ComfyResult
from virelo.media.errors import MediaError


def test_kinds_registered_on_media_queues():
    expect = {
        "image.generate": "gpu1-media",
        "image.edit": "gpu1-media",
        "image.upscale": "gpu1-media",
        "video.generate": "gpu1-media",
        "speech.tts": "gpu1-speech",
        "speech.transcribe": "gpu1-speech",
    }
    for name, queue in expect.items():
        assert KINDS[name].queue == queue
        assert KINDS[name].quota  # every media kind counts against a daily allowance


def test_costs_follow_quantity():
    assert KINDS["image.generate"].cost(media.ImageGenerateIn(prompt="x", count=3)) == 3
    assert KINDS["video.generate"].cost(media.VideoGenerateIn(prompt="x", seconds=4)) == 4
    assert KINDS["speech.tts"].cost(media.TTSIn(text="a" * 150)) == 10


@pytest.mark.parametrize(
    "model,data",
    [
        (media.ImageGenerateIn, {"prompt": ""}),
        (media.ImageGenerateIn, {"prompt": "x", "width": 4096}),
        (media.ImageGenerateIn, {"prompt": "x", "count": 9}),
        (media.VideoGenerateIn, {"prompt": "x", "seconds": 30}),
        (media.TTSIn, {"text": "a" * 5001}),
        (media.ImageUpscaleIn, {"image_asset_id": str(uuid.uuid4()), "factor": 3}),
    ],
)
def test_inputs_are_bounded(model, data):
    with pytest.raises(ValidationError):
        model.model_validate(data)


@pytest.mark.parametrize("seconds,fps", [(0.5, 8), (2, 24), (5, 24), (5, 30), (3.3, 17)])
def test_frames_are_4n_plus_1_and_in_range(seconds, fps):
    n = media._frames(seconds, fps)
    assert (n - 1) % 4 == 0 and 5 <= n <= 121


def test_media_error_mapping():
    retry = MediaError("busy", retryable=True)
    assert media._media_error(retry) is retry
    final = media._media_error(MediaError("bad prompt", retryable=False))
    assert isinstance(final, ApplicationError) and final.non_retryable


def test_stem_is_safe():
    assert media._stem("A cat / on ../../etc <b>", "x") == "A-cat-on-etc-b"
    assert media._stem("!!!", "image") == "image"


async def test_image_generate_stores_each_image(monkeypatch):
    calls, stored = [], []

    async def fake_comfy(ctx, template, params):
        calls.append((template, params))
        return ComfyResult(
            prompt_id="p",
            workflow=template,
            seed=params.get("seed", 7),
            params=params,
            models=["m.safetensors"],
            timings={"execution_s": 1.5},
            outputs=[ComfyOutput("9", "a.png", "", "output", "image/png", b"\x89PNG")],
        )

    async def fake_store(ctx, result, **kw):
        stored.append(kw)
        return {"asset_ids": [str(uuid.uuid4())], "seed": result.seed}

    monkeypatch.setattr(media, "_comfy", fake_comfy)
    monkeypatch.setattr(media, "_store_comfy", fake_store)

    async def nothing_stored(ctx, slot):
        return None

    monkeypatch.setattr(media, "_stored", nothing_stored)
    ctx = JobContext(
        job_id=uuid.uuid4(), workspace_id=uuid.uuid4(), user_id=uuid.uuid4(), kind="image.generate", input={}
    )

    async def no_heartbeat(fraction, note=""):
        pass

    ctx.progress = no_heartbeat  # type: ignore[method-assign]  (outside an activity)
    out = await media.image_generate(
        ctx, media.ImageGenerateIn(prompt="a lighthouse", model="quality", width=2048, seed=10, count=2)
    )
    assert [c[0] for c in calls] == ["qwen_image_t2i"] * 2
    assert calls[0][1]["width"] == 1664 and calls[0][1]["seed"] == 10 and calls[1][1]["seed"] == 11
    assert len(out["asset_ids"]) == 2 and out["seeds"] == [10, 11]
    assert all(k["parent"] is None and k["usage_kind"] == "images" for k in stored)


def test_catalog_comfy_links_are_downloaded_files():
    from virelo.inference.catalog import CATALOG

    for e in CATALOG:
        for _folder, rel in e.get("comfy_links", []):
            assert rel in e["include"], (e["id"], rel)


def test_link_comfy_files(tmp_path, monkeypatch):
    import os
    from types import SimpleNamespace

    from virelo.inference import registry

    monkeypatch.setattr(registry, "get_settings", lambda: SimpleNamespace(models_dir=tmp_path))
    monkeypatch.setattr(registry, "model_dir", lambda repo: tmp_path / repo)
    f = tmp_path / "Comfy-Org/flux1-schnell/flux1-schnell-fp8.safetensors"
    f.parent.mkdir(parents=True)
    f.write_bytes(b"w")
    assert registry.link_comfy_files("flux.1-schnell") == [
        "comfyui/checkpoints/flux1-schnell-fp8.safetensors"
    ]
    link = tmp_path / "comfyui/checkpoints/flux1-schnell-fp8.safetensors"
    assert os.readlink(link) == "../../Comfy-Org/flux1-schnell/flux1-schnell-fp8.safetensors"
    assert link.read_bytes() == b"w"
    assert registry.link_comfy_files("flux.1-schnell")  # idempotent
    assert registry.link_comfy_files("gpt-oss-20b") == []


def test_gpu_kinds_unavailable_in_cpu_mode(monkeypatch):
    from types import SimpleNamespace

    from virelo import config
    from virelo.jobs.base import kind_available

    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(gpu_count=0))
    assert not kind_available(KINDS["image.generate"]) and not kind_available(KINDS["speech.tts"])
    assert kind_available(KINDS["knowledge.ingest"])
    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(gpu_count=2))
    assert kind_available(KINDS["video.generate"])


def test_media_links_are_kept_truthful():
    from pydantic_ai.messages import ModelRequest, ToolReturnPart

    from virelo.agents.media_links import ensure_media_links, tool_media_links

    real = "/api/assets/0b9c2a1e-1111-4222-8333-944455556666/content"
    msgs = [
        ModelRequest(
            parts=[ToolReturnPart("create_image", f"Created 1 file(s):\n![robot.png]({real})", "c1")]
        ),
        ModelRequest(
            parts=[
                ToolReturnPart(
                    "web_search", "![x](/api/assets/00000000-0000-4000-8000-000000000000/content)", "c2"
                )
            ]
        ),
    ]
    links = tool_media_links(msgs)
    assert links == [f"![robot.png]({real})"]  # only media tools count
    fake = "Here it is:\n\n![A robot](https://api.openai.com/v1/files/abc/content)\n\nEnjoy!"
    fixed = ensure_media_links(fake, links)
    assert "openai.com" not in fixed and fixed.endswith(f"![robot.png]({real})")
    good = f"Here it is: ![A robot]({real})"
    assert ensure_media_links(good, links) == good  # nothing duplicated
    assert ensure_media_links(fake, []) == fake  # untouched when no media was made
