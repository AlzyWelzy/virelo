# SPDX-License-Identifier: AGPL-3.0-or-later
"""Model loading in the speech service (services/speech/app/loading.py): a model that fails to load (CUDA out
of memory while the language model on a shared GPU restarts) is loaded again later instead of leaving the
service unhealthy until someone restarts it."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest

SPEECH = Path(__file__).resolve().parents[3] / "services" / "speech"
pytestmark = pytest.mark.skipif(
    not (SPEECH / "app" / "loading.py").is_file(), reason="services/speech not present"
)


@pytest.fixture(scope="module")
def loading():
    sys.path.insert(0, str(SPEECH))
    try:
        yield importlib.import_module("app.loading")
    finally:
        sys.path.remove(str(SPEECH))
        for name in [m for m in sys.modules if m == "app" or m.startswith("app.")]:
            del sys.modules[name]


def flaky(failures: int):
    calls = {"n": 0}

    def fn():
        calls["n"] += 1
        if calls["n"] <= failures:
            raise RuntimeError("CUDA failed with error out of memory")

    return fn, calls


def test_loads_at_once(loading):
    state = {"ready": False, "error": None, "load_seconds": None}
    slept: list[float] = []
    assert loading.load_with_retry("asr", flaky(0)[0], state, sleep=slept.append)
    assert state["ready"] and state["error"] is None and state["attempts"] == 1 and slept == []


def test_out_of_memory_then_loaded(loading):
    state = {"ready": False, "error": None, "load_seconds": None}
    slept: list[float] = []
    fn, calls = flaky(3)
    assert loading.load_with_retry("asr", fn, state, delays=(15, 30, 60), sleep=slept.append)
    assert calls["n"] == 4 and slept == [15, 30, 60]
    assert state["ready"] and state["error"] is None and state["attempts"] == 4


def test_waits_at_most_the_last_delay(loading):
    state = {"ready": False, "error": None}
    slept: list[float] = []
    fn, _ = flaky(7)
    assert loading.load_with_retry("tts", fn, state, delays=(1, 5), sleep=slept.append)
    assert slept == [1, 5, 5, 5, 5, 5, 5]


def test_error_reported_while_waiting(loading):
    state = {"ready": False, "error": None}
    seen: list[str | None] = []
    fn, _ = flaky(1)
    loading.load_with_retry("asr", fn, state, delays=(1,), sleep=lambda _s: seen.append(state["error"]))
    assert seen == ["RuntimeError: CUDA failed with error out of memory"]  # /health says why meanwhile


def test_gives_up_when_not_forever(loading):
    state = {"ready": False, "error": None}
    slept: list[float] = []
    fn, calls = flaky(10)
    assert not loading.load_with_retry("asr", fn, state, delays=(1, 2), sleep=slept.append, forever=False)
    assert calls["n"] == 3 and slept == [1, 2] and not state["ready"] and "out of memory" in state["error"]
