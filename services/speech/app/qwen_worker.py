# SPDX-License-Identifier: AGPL-3.0-or-later
"""Qwen3 worker process: Qwen3-TTS and Qwen3-ASR (run with the /opt/qwen overlay environment, never imported
by the service).

The speech service starts this process when a Qwen3-TTS request arrives and stops it after an idle timeout,
so all of its GPU memory (CUDA context included) is returned when it is not in use. It holds at most one
Qwen3 model at a time (a TTS model or Qwen3-ASR). It reads one JSON request per line on stdin and writes one
JSON response per line on a private copy of stdout; anything libraries print goes to stderr (the container log).

Requests
  {"op": "load", "path": "/models/Qwen/...", "max_mb": 6000}   load a model (unloads the previous one); a
                                                                Qwen3-ASR directory also takes "batch" and
                                                                "max_new_tokens"
  {"op": "unload"}                                              free the model's GPU memory
  {"op": "generate", "mode": "preset"|"design"|"clone", "text", "language",
   "speaker"?, "instruct"?, "ref_wav_b64"?, "ref_text"?, "seed"?, "max_new_tokens"?}
  {"op": "transcribe", "pcm16_path", "spans": [[start, end], ...], "language"?}
                                                                Qwen3-ASR on each span (samples) of a file of
                                                                16 kHz mono int16 PCM -> {"segments": [{text,
                                                                language}]}; language: a Qwen3-ASR name or null
  {"op": "info"}                                                speakers and languages of the loaded model
  {"op": "exit"}
Responses: {"ok": true, ...} or {"ok": false, "error": "oom"|"input"|"internal", "message": "..."}.

Nothing is downloaded: the models are local directories, and HF_HUB_OFFLINE / TRANSFORMERS_OFFLINE are set.
"""

from __future__ import annotations

import base64
import gc
import io
import json
import os
import sys
import time
import types
from typing import Any

# The protocol uses a private duplicate of stdout; fd 1 is pointed at stderr so stray prints from
# transformers or qwen_tts can never corrupt a response.
_proto = os.fdopen(os.dup(1), "w", buffering=1, encoding="utf-8")
os.dup2(2, 1)
sys.stdout = sys.stderr

os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
# Without a C compiler, PyTorch's Triton-backed native ops fail at generation time (see the Dockerfile).
os.environ.setdefault("TORCH_DISABLE_NATIVE_JIT", "1")


def _stub_torchaudio() -> None:
    """qwen_tts imports torchaudio only for its 25 Hz tokenizer, which the 12 Hz models never use.

    No torchaudio build matches the image's PyTorch, so a stub stands in; using it raises a clear error.
    """
    try:
        import torchaudio  # noqa: F401

        return
    except Exception:
        pass

    def _missing(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("torchaudio is not installed; only the 25 Hz Qwen3-TTS tokenizer needs it")

    from importlib.machinery import ModuleSpec

    root = types.ModuleType("torchaudio")
    comp = types.ModuleType("torchaudio.compliance")
    kaldi = types.ModuleType("torchaudio.compliance.kaldi")
    for m in (root, comp, kaldi):
        m.__spec__ = ModuleSpec(m.__name__, None)  # find_spec() must not fail on the stub

    def _attr(name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        return _missing

    kaldi.__getattr__ = _attr  # type: ignore[attr-defined]
    comp.kaldi = kaldi  # type: ignore[attr-defined]
    root.compliance = comp  # type: ignore[attr-defined]
    sys.modules.update(
        {"torchaudio": root, "torchaudio.compliance": comp, "torchaudio.compliance.kaldi": kaldi}
    )


_stub_torchaudio()


def _stub_nagisa() -> None:
    """qwen_asr imports nagisa (a Japanese tokenizer with a compiled DyNet backend) for Qwen3-ForcedAligner,
    which Virelo does not use: segments come from voice activity detection (app/segments.py)."""
    try:
        import nagisa  # noqa: F401

        return
    except Exception:
        pass
    from importlib.machinery import ModuleSpec

    m = types.ModuleType("nagisa")
    m.__spec__ = ModuleSpec("nagisa", None)

    def _attr(name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        raise RuntimeError("nagisa is not installed; only Qwen3-ForcedAligner needs it")

    m.__getattr__ = _attr  # type: ignore[attr-defined]
    sys.modules["nagisa"] = m


import numpy as np  # noqa: E402
import soundfile as sf  # noqa: E402
import torch  # noqa: E402

DEVICE = os.environ.get("SPEECH_DEVICE", "cuda")
ATTN = os.environ.get("SPEECH_QWEN_ATTN", "sdpa")

_model: Any = None
_path: str | None = None
_kind: str | None = None  # "tts" | "asr"
ASR_RATE = 16_000


def _mb(n: int) -> int:
    return int(n // 2**20)


def _mem() -> dict[str, int]:
    if not DEVICE.startswith("cuda") or not torch.cuda.is_available():
        return {}
    free, total = torch.cuda.mem_get_info()
    return {
        "allocated_mb": _mb(torch.cuda.memory_allocated()),
        "reserved_mb": _mb(torch.cuda.memory_reserved()),
        "peak_allocated_mb": _mb(torch.cuda.max_memory_allocated()),
        "peak_reserved_mb": _mb(torch.cuda.max_memory_reserved()),
        "device_free_mb": _mb(free),
        "device_total_mb": _mb(total),
    }


def _is_oom(e: BaseException) -> bool:
    return isinstance(e, torch.OutOfMemoryError) or "out of memory" in str(e).lower()


def _unload() -> None:
    global _model, _path, _kind
    _model, _path, _kind = None, None, None
    gc.collect()
    if DEVICE.startswith("cuda") and torch.cuda.is_available():
        torch.cuda.empty_cache()
        torch.cuda.reset_peak_memory_stats()


def _model_type(path: str) -> str:
    try:
        with open(os.path.join(path, "config.json"), encoding="utf-8") as f:
            return str(json.load(f).get("model_type") or "")
    except (OSError, ValueError):
        return ""


def _load(req: dict[str, Any]) -> dict[str, Any]:
    global _model, _path, _kind
    path = req["path"]
    if _path == path:
        return {"loaded": path, "load_s": 0.0, "memory": _mem()}
    _unload()
    if DEVICE.startswith("cuda"):
        max_mb = int(req.get("max_mb") or 0)
        if max_mb > 0:
            # Cap this process's caching allocator: a request that needs more fails here with an
            # out-of-memory error instead of taking memory the other GPU services rely on.
            total = torch.cuda.mem_get_info()[1]
            torch.cuda.set_per_process_memory_fraction(min(1.0, max_mb * 2**20 / total))
    start = time.monotonic()
    device_map = DEVICE if DEVICE != "cuda" else "cuda:0"
    dtype = torch.bfloat16 if DEVICE.startswith("cuda") else torch.float32
    if _model_type(path) == "qwen3_asr":
        _stub_nagisa()
        import logging

        from qwen_asr import Qwen3ASRModel

        # "Setting `pad_token_id` to `eos_token_id`" on every segment batch: noise, not a problem.
        logging.getLogger("transformers.generation.utils").setLevel(logging.ERROR)

        _model = Qwen3ASRModel.from_pretrained(
            path,
            dtype=dtype,
            device_map=device_map,
            local_files_only=True,
            max_inference_batch_size=int(req.get("batch") or 8),
            max_new_tokens=int(req.get("max_new_tokens") or 1024),
        )
        _kind = "asr"
    else:
        from qwen_tts import Qwen3TTSModel

        _model = Qwen3TTSModel.from_pretrained(
            path, device_map=device_map, dtype=dtype, attn_implementation=ATTN, local_files_only=True
        )
        _kind = "tts"
    _path = path
    return {"loaded": path, "load_s": round(time.monotonic() - start, 2), "memory": _mem()}


def _info() -> dict[str, Any]:
    if _model is None:
        return {"loaded": None}
    if _kind == "asr":
        return {"loaded": _path, "type": "asr", "languages": sorted(_model.get_supported_languages())}
    m = _model.model
    return {
        "loaded": _path,
        "type": getattr(m, "tts_model_type", None),
        "size": getattr(m, "tts_model_size", None),
        "speakers": sorted(str(s) for s in (m.get_supported_speakers() or [])),
        "languages": sorted(str(s) for s in (m.get_supported_languages() or [])),
    }


def _transcribe(req: dict[str, Any]) -> dict[str, Any]:
    if _model is None or _kind != "asr":
        raise ValueError("no Qwen3-ASR model is loaded")
    audio = np.fromfile(req["pcm16_path"], dtype="<i2").astype(np.float32) / 32768.0
    pad = np.zeros(max(0, int(float(req.get("pad_s") or 0) * ASR_RATE)), dtype=np.float32)
    items = []
    for start, end in req["spans"]:
        start, end = max(0, int(start)), min(len(audio), int(end))
        if end <= start:
            raise ValueError(f"empty span {start}-{end}")
        # Silence around each segment (see SPEECH_QWEN_ASR_PAD_SECONDS); timestamps are unaffected.
        items.append(
            (np.concatenate([pad, audio[start:end], pad]) if len(pad) else audio[start:end], ASR_RATE)
        )
    if DEVICE.startswith("cuda"):
        torch.cuda.reset_peak_memory_stats()
    t0 = time.monotonic()
    out = _model.transcribe(audio=items, language=req.get("language") or None) if items else []
    return {
        "segments": [{"text": r.text, "language": r.language} for r in out],
        "processing_s": round(time.monotonic() - t0, 3),
        "memory": _mem(),
    }


def _generate(req: dict[str, Any]) -> dict[str, Any]:
    if _model is None or _kind != "tts":
        raise ValueError("no Qwen3-TTS model is loaded")
    mode = req["mode"]
    text = req["text"]
    language = req.get("language") or "Auto"
    gen: dict[str, Any] = {}
    if req.get("max_new_tokens"):
        gen["max_new_tokens"] = int(req["max_new_tokens"])
    if req.get("seed") is not None:
        torch.manual_seed(int(req["seed"]))
    if DEVICE.startswith("cuda"):
        torch.cuda.reset_peak_memory_stats()
    start = time.monotonic()
    if mode == "preset":
        wavs, sr = _model.generate_custom_voice(
            text=text, language=language, speaker=req["speaker"], instruct=req.get("instruct") or None, **gen
        )
    elif mode == "design":
        wavs, sr = _model.generate_voice_design(text=text, language=language, instruct=req["instruct"], **gen)
    elif mode == "clone":
        ref, ref_sr = sf.read(io.BytesIO(base64.b64decode(req["ref_wav_b64"])), dtype="float32")
        if ref.ndim > 1:
            ref = ref.mean(axis=1)
        ref_text = (req.get("ref_text") or "").strip()
        wavs, sr = _model.generate_voice_clone(
            text=text,
            language=language,
            ref_audio=(ref, int(ref_sr)),
            ref_text=ref_text or None,
            x_vector_only_mode=not ref_text,
            **gen,
        )
    else:
        raise ValueError(f"unknown mode {mode!r}")
    audio = np.asarray(wavs[0], dtype=np.float32)
    elapsed = time.monotonic() - start
    pcm = (np.clip(audio, -1.0, 1.0) * 32767.0).astype("<i2")
    buf = io.BytesIO()
    sf.write(buf, pcm, int(sr), format="WAV", subtype="PCM_16")
    return {
        "wav_b64": base64.b64encode(buf.getvalue()).decode(),
        "sample_rate": int(sr),
        "seconds": round(len(audio) / int(sr), 3),
        "processing_s": round(elapsed, 3),
        "memory": _mem(),
    }


def _send(body: dict[str, Any]) -> None:
    _proto.write(json.dumps(body) + "\n")
    _proto.flush()


def main() -> None:
    _send({"ok": True, "ready": True, "pid": os.getpid()})
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            req = json.loads(line)
            op = req.get("op")
            if op == "exit":
                _send({"ok": True})
                return
            if op == "load":
                out = _load(req)
            elif op == "unload":
                _unload()
                out = {"memory": _mem()}
            elif op == "generate":
                out = _generate(req)
            elif op == "transcribe":
                out = _transcribe(req)
            elif op == "info":
                out = _info()
            else:
                raise ValueError(f"unknown op {op!r}")
            _send({"ok": True, **out})
        except BaseException as e:  # noqa: BLE001 - every failure must be reported, never kill the loop
            if isinstance(e, KeyboardInterrupt | SystemExit):
                raise
            if _is_oom(e):
                # Leave nothing half-allocated behind; the service decides whether to retry later.
                _unload()
                _send({"ok": False, "error": "oom", "message": str(e)[:500], "memory": _mem()})
            elif isinstance(e, ValueError | KeyError | TypeError):
                _send({"ok": False, "error": "input", "message": str(e)[:500]})
            else:
                print(f"qwen worker error: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
                _send({"ok": False, "error": "internal", "message": f"{type(e).__name__}: {e}"[:500]})


if __name__ == "__main__":
    main()
