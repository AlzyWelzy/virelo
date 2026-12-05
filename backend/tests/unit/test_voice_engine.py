# SPDX-License-Identifier: AGPL-3.0-or-later
"""Qwen3-TTS engine of the speech service (services/speech/app/qwen.py) with a fake worker process:
load on first use, VRAM admission, out-of-memory handling, model switching and the idle timeout."""

from __future__ import annotations

import base64
import importlib
import json
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest

SPEECH = Path(__file__).resolve().parents[3] / "services" / "speech"
# Needs the repository checkout: the speech service is not part of the backend image (e2e.sh runs tests there).
pytestmark = pytest.mark.skipif(
    not (SPEECH / "app" / "qwen.py").is_file(), reason="services/speech not present"
)


@pytest.fixture(scope="module")
def qwen():
    sys.path.insert(0, str(SPEECH))
    try:
        mod = importlib.import_module("app.qwen")
        cfg = importlib.import_module("app.config")
        yield mod, cfg
    finally:
        sys.path.remove(str(SPEECH))
        for name in [m for m in sys.modules if m == "app" or m.startswith("app.")]:
            del sys.modules[name]


class FakeWorker:
    instances: list[FakeWorker] = []

    def __init__(self, script: dict | None = None) -> None:
        self.calls: list[dict] = []
        self.script = script or {}
        self.running = True
        self.loaded: str | None = None
        FakeWorker.instances.append(self)

    def recv(self, timeout: float) -> dict:
        return {"ok": True, "ready": True}

    def call(self, timeout: float, **req) -> dict:
        self.calls.append(req)
        op = req["op"]
        if op in self.script:
            return self.script[op](req) if callable(self.script[op]) else self.script[op]
        if op == "load":
            self.loaded = req["path"]
            return {"ok": True, "load_s": 1.0, "memory": {}}
        if op == "unload":
            self.loaded = None
            return {"ok": True}
        if op == "generate":
            return {
                "ok": True,
                "wav_b64": base64.b64encode(b"RIFFwav").decode(),
                "seconds": 1.5,
                "processing_s": 0.4,
            }
        return {"ok": True}

    def alive(self) -> bool:
        return self.running

    def stop(self) -> None:
        self.running = False


def install(tmp_path: Path, *dirs: str) -> None:
    for d in dirs:
        (tmp_path / d / "speech_tokenizer").mkdir(parents=True)
        (tmp_path / d / "model.safetensors").write_bytes(b"x")
        (tmp_path / d / "speech_tokenizer" / "model.safetensors").write_bytes(b"x")
        (tmp_path / d / ".virelo-model.json").write_text(json.dumps({"revision": f"rev-{d}"}))


def make(qwen, tmp_path, *, free=20000, size="0.6b", script=None, idle=300.0):
    mod, cfgmod = qwen
    cfg = replace(
        cfgmod.Config(),
        device="cuda",
        qwen_dir=tmp_path,
        qwen_size=size,
        qwen_idle_seconds=idle,
        qwen_vram_mb="",
        qwen_enabled=True,
    )
    FakeWorker.instances.clear()
    free_box = {"mb": free}
    eng = mod.QwenEngine(cfg, free_mb=lambda: free_box["mb"], worker_factory=lambda: FakeWorker(script))
    return mod, eng, free_box


def test_loads_on_first_use_and_reports_revision(qwen, tmp_path):
    install(tmp_path, "Qwen3-TTS-12Hz-0.6B-CustomVoice")
    mod, eng, _ = make(qwen, tmp_path)
    assert FakeWorker.instances == []  # nothing runs until the first request
    r = eng.synthesize("preset", "Hello.", language="en", speaker="Ryan")
    assert r.repo == "Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice" and r.variant == "0.6b-preset"
    assert r.revision == "rev-Qwen3-TTS-12Hz-0.6B-CustomVoice"
    w = FakeWorker.instances[0]
    gen = w.calls[-1]
    assert gen["speaker"] == "Ryan" and gen["language"] == "English" and gen["mode"] == "preset"
    load = next(c for c in w.calls if c["op"] == "load")
    assert load["max_mb"] == mod.NEED_MB["0.6b-preset"] + eng.cfg.qwen_vram_margin_mb


def test_refuses_when_vram_is_short_without_starting_a_worker(qwen, tmp_path):
    install(tmp_path, "Qwen3-TTS-12Hz-1.7B-VoiceDesign")
    mod, eng, _ = make(qwen, tmp_path, free=2000)
    with pytest.raises(mod.VramShort) as e:
        eng.synthesize("design", "Hi.", instruct="a calm narrator")
    assert e.value.free_mb == 2000 and e.value.need_mb > 2000
    assert FakeWorker.instances == []


def test_out_of_memory_kills_the_worker_and_is_retryable(qwen, tmp_path):
    install(tmp_path, "Qwen3-TTS-12Hz-0.6B-CustomVoice")
    script = {"generate": {"ok": False, "error": "oom", "message": "CUDA out of memory"}}
    mod, eng, _ = make(qwen, tmp_path, script=script)
    with pytest.raises(mod.VramShort):
        eng.synthesize("preset", "Hello.")
    assert not FakeWorker.instances[0].running
    assert eng.status()["worker_running"] is False and eng.status()["loaded"] is None


def test_input_errors_from_the_worker_are_422_material(qwen, tmp_path):
    install(tmp_path, "Qwen3-TTS-12Hz-0.6B-CustomVoice")
    script = {"generate": {"ok": False, "error": "input", "message": "Unsupported languages"}}
    mod, eng, _ = make(qwen, tmp_path, script=script)
    with pytest.raises(mod.QwenInputError):
        eng.synthesize("preset", "Hello.")
    assert FakeWorker.instances[0].running  # an input error does not restart the worker


def test_validation_before_any_worker(qwen, tmp_path):
    install(tmp_path, "Qwen3-TTS-12Hz-0.6B-CustomVoice", "Qwen3-TTS-12Hz-1.7B-VoiceDesign")
    mod, eng, _ = make(qwen, tmp_path)
    with pytest.raises(mod.QwenInputError):
        eng.synthesize("preset", "Hi", speaker="Nobody")
    with pytest.raises(mod.QwenInputError):
        eng.synthesize("preset", "Hi", language="tlh")
    with pytest.raises(mod.QwenInputError):
        eng.synthesize("design", "Hi", instruct="  ")
    with pytest.raises(mod.QwenInputError):
        eng.synthesize("clone", "Hi")  # no reference recording
    with pytest.raises(mod.QwenNotInstalled):
        eng.synthesize("clone", "Hi", ref_wav=b"RIFF")  # the Base model is not installed
    assert FakeWorker.instances == []


def test_switching_models_unloads_first_and_design_is_always_1_7b(qwen, tmp_path):
    install(tmp_path, "Qwen3-TTS-12Hz-0.6B-CustomVoice", "Qwen3-TTS-12Hz-1.7B-VoiceDesign")
    _mod, eng, _ = make(qwen, tmp_path)
    eng.synthesize("preset", "One.")
    r = eng.synthesize("design", "Two.", instruct="a bright young voice")
    assert r.variant == "1.7b-design"
    ops = [c["op"] for c in FakeWorker.instances[0].calls]
    assert ops == ["load", "generate", "unload", "load", "generate"]
    assert len(FakeWorker.instances) == 1


def test_idle_worker_is_stopped(qwen, tmp_path):
    install(tmp_path, "Qwen3-TTS-12Hz-0.6B-CustomVoice")
    _mod, eng, _ = make(qwen, tmp_path, idle=3600)
    eng.synthesize("preset", "Hello.")
    assert eng.reap_idle() is False and FakeWorker.instances[0].running
    eng.cfg = replace(eng.cfg, qwen_idle_seconds=0.05)
    time.sleep(0.08)
    assert eng.reap_idle() is True
    assert not FakeWorker.instances[0].running and eng.status()["worker_running"] is False


def test_languages_and_need_overrides(qwen):
    mod, _ = qwen
    assert mod.resolve_language(None) == "Auto"
    assert mod.resolve_language("pt-BR") == "Portuguese"
    assert mod.resolve_language("Japanese") == "Japanese"
    assert mod.parse_need_overrides("1.7b-design=7000, bogus=1, 0.6b-clone=x") == {"1.7b-design": 7000}
    assert mod.variant_for("design", "0.6b") == "1.7b-design"
    with pytest.raises(mod.QwenNotInstalled):
        mod.variant_for("preset", "3b")
