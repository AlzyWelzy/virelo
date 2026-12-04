# SPDX-License-Identifier: AGPL-3.0-or-later
"""ComfyUI client: template filling and validation, the queue/wait/download cycle, errors (mocked HTTP)."""

from __future__ import annotations

import json

import httpx
import pytest

from virelo.media import comfy
from virelo.media.comfy import ComfyClient, ComfyError, WorkflowTemplate, model_files
from virelo.media.errors import MediaError, MediaTimeout, MediaUnavailable
from virelo.media.settings import _REPO_WORKFLOWS

GRAPH = {
    "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "flux1-schnell-fp8.safetensors"}},
    "2": {"class_type": "CLIPTextEncode", "inputs": {"text": "", "clip": ["1", 1]}},
    "3": {"class_type": "EmptySD3LatentImage", "inputs": {"width": 1024, "height": 1024, "batch_size": 1}},
    "4": {"class_type": "KSampler", "inputs": {"seed": 0, "steps": 4, "model": ["1", 0]}},
    "5": {"class_type": "LoadImage", "inputs": {"image": "placeholder.png"}},
    "9": {"class_type": "SaveImage", "inputs": {"images": ["4", 0], "filename_prefix": "virelo/test"}},
}
SIDECAR = {
    "kind": "image",
    "title": "test",
    "params": {
        "prompt": {"type": "string", "required": True, "max_length": 100, "targets": [["2", "text"]]},
        "width": {
            "type": "int",
            "default": 1024,
            "min": 256,
            "max": 2048,
            "multiple_of": 16,
            "targets": [["3", "width"]],
        },
        "height": {
            "type": "int",
            "default": 1024,
            "min": 256,
            "max": 2048,
            "multiple_of": 16,
            "targets": [["3", "height"]],
        },
        "steps": {"type": "int", "min": 1, "max": 8, "targets": [["4", "steps"]]},
        "seed": {"type": "seed", "targets": [["4", "seed"]]},
        "image": {"type": "image", "targets": [["5", "image"]]},
    },
    "outputs": ["9"],
}
PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 32


@pytest.fixture
def template() -> WorkflowTemplate:
    return WorkflowTemplate.from_dict("test", GRAPH, SIDECAR)


def test_fill_applies_params_and_defaults(template):
    graph, resolved = template.fill({"prompt": "a red fox", "width": 768, "seed": 42})
    assert graph["2"]["inputs"]["text"] == "a red fox"
    assert graph["3"]["inputs"]["width"] == 768
    assert graph["3"]["inputs"]["height"] == 1024  # default from the sidecar
    assert graph["4"]["inputs"]["seed"] == 42
    assert graph["4"]["inputs"]["steps"] == 4  # no default: the template's value stays
    assert resolved == {"prompt": "a red fox", "width": 768, "height": 1024, "seed": 42}
    assert GRAPH["2"]["inputs"]["text"] == ""  # the template itself is not modified


def test_fill_random_seed(template):
    seeds = {template.fill({"prompt": "x"})[1]["seed"] for _ in range(5)}
    assert len(seeds) > 1 and all(0 <= s <= comfy.MAX_SEED for s in seeds)


@pytest.mark.parametrize(
    "values, message",
    [
        ({}, "required"),
        ({"prompt": "x", "width": 96}, "at least"),
        ({"prompt": "x", "width": 4096}, "at most"),
        ({"prompt": "x", "width": 1000}, "multiple of 16"),
        ({"prompt": "x", "width": "1024"}, "integer"),
        ({"prompt": "x", "width": True}, "integer"),
        ({"prompt": "x" * 101}, "longer than"),
        ({"prompt": "x", "seed": -1}, "between"),
        ({"prompt": "x", "cfg": 3}, "unknown parameters"),
    ],
)
def test_fill_rejects_bad_values(template, values, message):
    with pytest.raises(MediaError, match=message) as e:
        template.fill(values)
    assert e.value.retryable is False


def test_sidecar_validation():
    bad = {"params": {"prompt": {"type": "string", "targets": [["7", "text"]]}}}
    with pytest.raises(ValueError, match="missing node"):
        WorkflowTemplate.from_dict("bad", GRAPH, bad)
    bad = {"params": {"prompt": {"type": "string", "targets": [["2", "nope"]]}}}
    with pytest.raises(ValueError, match="missing input"):
        WorkflowTemplate.from_dict("bad", GRAPH, bad)
    with pytest.raises(ValueError, match="unknown type"):
        WorkflowTemplate.from_dict(
            "bad", GRAPH, {"params": {"p": {"type": "blob", "targets": [["2", "text"]]}}}
        )
    with pytest.raises(ValueError, match="output node"):
        WorkflowTemplate.from_dict("bad", GRAPH, {"outputs": ["99"]})


def test_load_rejects_path_traversal(tmp_path):
    with pytest.raises(ValueError):
        WorkflowTemplate.load("../etc/passwd", tmp_path)


def test_model_files(template):
    assert model_files(template.graph) == ["flux1-schnell-fp8.safetensors"]


@pytest.mark.skipif(not _REPO_WORKFLOWS.is_dir(), reason="services/comfyui/workflows not in this checkout")
def test_repo_templates_are_valid():
    names = sorted(p.name[: -len(".params.json")] for p in _REPO_WORKFLOWS.glob("*.params.json"))
    assert names, "no templates found"
    for name in names:
        tpl = WorkflowTemplate.load(name, _REPO_WORKFLOWS)
        assert tpl.outputs, name
        assert tpl.models and all(m.get("license") for m in tpl.models), name
        assert any(p.type == "seed" for p in tpl.params.values()) or tpl.kind == "upscale", name
        files = model_files(tpl.graph)
        assert {m["file"] for m in tpl.models} == set(files), name
        required = {
            p.name: ("x" if p.type in ("string", "image") else 1) for p in tpl.params.values() if p.required
        }
        graph, _ = tpl.fill(required)
        json.dumps(graph)


class FakeComfy:
    """A minimal ComfyUI: /upload/image, /prompt, /history, /view, /queue, /interrupt."""

    def __init__(
        self,
        *,
        polls_before_done: int = 2,
        fail: bool = False,
        node_errors: bool = False,
        interrupted: bool = False,
    ):
        self.interrupted = interrupted
        self.polls_before_done = polls_before_done
        self.fail = fail
        self.node_errors = node_errors
        self.prompts: list[dict] = []
        self.uploads: list[str] = []
        self.calls: list[str] = []
        self.polls = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append(f"{request.method} {path}")
        if path == "/upload/image":
            body = request.content
            assert b'name="type"' in body and b"input" in body
            name = request.content.split(b'filename="')[1].split(b'"')[0].decode()
            self.uploads.append(name)
            return httpx.Response(200, json={"name": name, "subfolder": "", "type": "input"})
        if path == "/prompt":
            body = json.loads(request.content)
            if self.node_errors:
                return httpx.Response(
                    400,
                    json={
                        "error": {
                            "type": "prompt_outputs_failed_validation",
                            "message": "Prompt outputs failed",
                        },
                        "node_errors": {"1": {"errors": [{"message": "Value not in list"}]}},
                    },
                )
            self.prompts.append(body)
            return httpx.Response(200, json={"prompt_id": "p-1", "number": 0, "node_errors": {}})
        if path == "/history/p-1":
            self.polls += 1
            if self.polls <= self.polls_before_done:
                return httpx.Response(200, json={})
            if self.interrupted:
                status = {
                    "status_str": "error",
                    "completed": False,
                    "messages": [["execution_interrupted", {"prompt_id": "p-1", "node_id": "4"}]],
                }
                return httpx.Response(200, json={"p-1": {"status": status, "outputs": {}}})
            if self.fail:
                status = {
                    "status_str": "error",
                    "completed": False,
                    "messages": [
                        ["execution_start", {"prompt_id": "p-1", "timestamp": 1000}],
                        [
                            "execution_error",
                            {
                                "node_id": "4",
                                "node_type": "KSampler",
                                "exception_message": "CUDA out of memory",
                            },
                        ],
                    ],
                }
                return httpx.Response(200, json={"p-1": {"status": status, "outputs": {}}})
            status = {
                "status_str": "success",
                "completed": True,
                "messages": [
                    ["execution_start", {"prompt_id": "p-1", "timestamp": 1_000_000}],
                    ["execution_success", {"prompt_id": "p-1", "timestamp": 1_004_250}],
                ],
            }
            outputs = {
                "9": {
                    "images": [
                        {"filename": "virelo/test_00001_.png", "subfolder": "", "type": "output"},
                        {"filename": "preview.png", "subfolder": "", "type": "temp"},
                    ]
                },
                "4": {"images": [{"filename": "ignored.png", "subfolder": "", "type": "output"}]},
            }
            return httpx.Response(200, json={"p-1": {"status": status, "outputs": outputs}})
        if path == "/view":
            assert request.url.params["type"] == "output"
            return httpx.Response(200, content=b"IMG:" + request.url.params["filename"].encode())
        if path in ("/queue", "/interrupt", "/history"):
            return httpx.Response(200, json={})
        return httpx.Response(404)


def client_for(fake: FakeComfy) -> ComfyClient:
    http = httpx.AsyncClient(transport=httpx.MockTransport(fake))
    return ComfyClient("http://comfy", client=http, poll_interval=0.001)


async def test_run_end_to_end(template):
    fake = FakeComfy()
    beats = []
    async with client_for(fake) as c:
        result = await c.run(template, {"prompt": "a fox", "seed": 7, "image": PNG}, heartbeat=beats.append)
    assert result.prompt_id == "p-1" and result.seed == 7 and result.workflow == "test"
    sent = fake.prompts[0]["prompt"]
    assert sent["2"]["inputs"]["text"] == "a fox"
    assert sent["5"]["inputs"]["image"] == fake.uploads[0] and fake.uploads[0].endswith(".png")
    assert [o.filename for o in result.outputs] == ["virelo/test_00001_.png"]  # only the listed output node
    assert result.outputs[0].data == b"IMG:virelo/test_00001_.png"
    assert result.outputs[0].content_type == "image/png"
    assert result.models == ["flux1-schnell-fp8.safetensors"]
    assert "image" not in result.params and result.params["prompt"] == "a fox"
    assert result.timings["execution_s"] == 4.25 and result.timings["total_s"] >= 0
    assert len(beats) == 2 and beats[0]["state"] == "queued"
    assert "POST /history" in fake.calls  # history entry removed afterwards


async def test_execution_error_is_reported(template):
    async with client_for(FakeComfy(fail=True)) as c:
        with pytest.raises(ComfyError, match="KSampler.*CUDA out of memory") as e:
            await c.run(template, {"prompt": "x"})
    assert e.value.retryable is False


async def test_interrupted_job_is_reported(template):
    async with client_for(FakeComfy(interrupted=True)) as c:
        with pytest.raises(ComfyError, match="interrupted"):
            await c.run(template, {"prompt": "x"})


async def test_validation_error_is_not_retryable(template):
    async with client_for(FakeComfy(node_errors=True)) as c:
        with pytest.raises(ComfyError, match="Prompt outputs failed") as e:
            await c.run(template, {"prompt": "x"})
    assert e.value.status == 400 and e.value.retryable is False
    assert "1" in e.value.details["node_errors"]


async def test_timeout_cancels_the_job(template):
    fake = FakeComfy(polls_before_done=10_000)
    async with client_for(fake) as c:
        with pytest.raises(MediaTimeout) as e:
            await c.run(template, {"prompt": "x"}, timeout=0.05)
    assert e.value.retryable is True
    assert "POST /queue" in fake.calls and "POST /interrupt" in fake.calls


async def test_unreachable_and_5xx_are_retryable(template):
    def down(request):
        raise httpx.ConnectError("connection refused")

    c = ComfyClient("http://comfy", client=httpx.AsyncClient(transport=httpx.MockTransport(down)))
    with pytest.raises(MediaUnavailable) as e:
        await c.run(template, {"prompt": "x"})
    assert e.value.retryable is True

    c = ComfyClient(
        "http://comfy",
        client=httpx.AsyncClient(
            transport=httpx.MockTransport(lambda r: httpx.Response(502, text="bad gateway"))
        ),
    )
    with pytest.raises(MediaUnavailable):
        await c.run(template, {"prompt": "x"})


async def test_rejects_non_image_upload(template):
    async with client_for(FakeComfy()) as c:
        with pytest.raises(MediaError, match="not a PNG"):
            await c.run(template, {"prompt": "x", "image": b"GIF89a"})


def test_base_url_from_environment(monkeypatch):
    from virelo.media.settings import get_media_settings

    monkeypatch.setenv("VIRELO_COMFYUI_URL", "http://gpu-box:8188/")
    get_media_settings.cache_clear()
    try:
        assert ComfyClient().base_url == "http://gpu-box:8188"
        monkeypatch.delenv("VIRELO_COMFYUI_URL")
        get_media_settings.cache_clear()
        assert ComfyClient().base_url == "http://comfyui:8188"
    finally:
        get_media_settings.cache_clear()
