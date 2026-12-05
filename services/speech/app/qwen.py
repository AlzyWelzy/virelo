# SPDX-License-Identifier: AGPL-3.0-or-later
"""Qwen3 engine: Qwen3-TTS (preset speakers, voice design, voice cloning) and Qwen3-ASR (speech to text), all
Apache-2.0 models from local files only.

The models run in a separate process (app/qwen_worker.py, /opt/qwen environment with the transformers
version the official `qwen-tts` package pins). This class starts that process on the first request, keeps at
most one model loaded, and stops the process after an idle timeout so the GPU memory goes back to the other
services on the card (ComfyUI, TEI). Before loading a model it checks that the GPU has enough free memory for
it; if not, the request fails with `VramShort` (HTTP 503 + Retry-After), which callers retry later, instead of
pushing another service out of memory. The worker's allocator is capped as well, so a generation that needs
more than planned fails inside the worker (also a retryable 503) and the worker is restarted. Speech synthesis
and transcription share the worker and its one-model-at-a-time rule.
"""

from __future__ import annotations

import json
import logging
import queue
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import Config

log = logging.getLogger("virelo.speech.qwen")

REPOS = {
    "0.6b-preset": "Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice",
    "1.7b-preset": "Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice",
    "1.7b-design": "Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign",
    "0.6b-clone": "Qwen/Qwen3-TTS-12Hz-0.6B-Base",
    "1.7b-clone": "Qwen/Qwen3-TTS-12Hz-1.7B-Base",
    "asr-1.7b": "Qwen/Qwen3-ASR-1.7B",
}
ASR_VARIANT = "asr-1.7b"
# GPU memory a variant needs (MiB), CUDA context included, for the longest generation allowed (max_new_tokens 4096,
# about 330 s of audio). 1.7B MEASURED on an NVIDIA L4 (docs/VOICE.md#gpu-memory): about 5.2-5.3 GiB per process
# for a 22 s paragraph, and an allocator peak of 6.2 GiB (about 6.4 GiB with the CUDA context) for 2000 characters
# that ran to the token limit. 0.6B is an ESTIMATE (not measured): the 1.7B figure less the 2 GB difference in
# weights. Override with SPEECH_QWEN_VRAM_MB; measure with scripts/qwen_measure.py.
NEED_MB = {
    "0.6b-preset": 4500,
    "1.7b-preset": 6500,
    "1.7b-design": 6500,
    "0.6b-clone": 4500,
    "1.7b-clone": 6500,
    # MEASURED on an L4: 4.9 GB allocator peak for a batch of eight 15 s segments, about 5.5 GB for the process.
    "asr-1.7b": 6000,
}
# The nine CustomVoice speakers and their descriptions from the model card.
SPEAKERS = {
    "vivian": ("Vivian", "Bright, slightly edgy young female voice", "zh"),
    "serena": ("Serena", "Warm, gentle young female voice", "zh"),
    "uncle_fu": ("Uncle_Fu", "Seasoned male voice with a low, mellow timbre", "zh"),
    "dylan": ("Dylan", "Youthful Beijing male voice with a clear, natural timbre", "zh"),
    "eric": ("Eric", "Lively Chengdu male voice with a slightly husky brightness", "zh"),
    "ryan": ("Ryan", "Dynamic male voice with strong rhythmic drive", "en"),
    "aiden": ("Aiden", "Sunny American male voice with a clear midrange", "en"),
    "ono_anna": ("Ono_Anna", "Playful Japanese female voice with a light, nimble timbre", "ja"),
    "sohee": ("Sohee", "Warm Korean female voice with rich emotion", "ko"),
}
DEFAULT_SPEAKER = "aiden"
LANGUAGES = {
    "auto": "Auto",
    "en": "English",
    "zh": "Chinese",
    "ja": "Japanese",
    "ko": "Korean",
    "de": "German",
    "fr": "French",
    "ru": "Russian",
    "pt": "Portuguese",
    "es": "Spanish",
    "it": "Italian",
}
_LANG_ALIASES = {
    **{name.lower(): name for name in LANGUAGES.values()},
    "en-us": "English",
    "en-gb": "English",
    "pt-br": "Portuguese",
    "pt-pt": "Portuguese",
    "zh-cn": "Chinese",
    "fr-fr": "French",
}


class QwenInputError(ValueError):
    """The request cannot be synthesised (unknown speaker or language, missing description)."""


class QwenNotInstalled(RuntimeError):
    """The engine is disabled or the model files are missing (not retryable)."""


class VramShort(RuntimeError):
    """Not enough free GPU memory right now (retryable)."""

    def __init__(self, message: str, *, need_mb: int = 0, free_mb: int = 0) -> None:
        super().__init__(message)
        self.need_mb, self.free_mb = need_mb, free_mb


class QwenBusy(RuntimeError):
    """The worker failed, timed out or another request held it too long (retryable)."""


def resolve_language(lang: str | None) -> str:
    if not lang:
        return "Auto"
    key = lang.strip().lower()
    if key in LANGUAGES:
        return LANGUAGES[key]
    if key in _LANG_ALIASES:
        return _LANG_ALIASES[key]
    raise QwenInputError(
        f"unsupported language {lang!r}; use one of {sorted(LANGUAGES)} or {sorted(_LANG_ALIASES)}"
    )


def resolve_speaker(speaker: str | None) -> str:
    key = (speaker or DEFAULT_SPEAKER).strip().lower()
    if key not in SPEAKERS:
        raise QwenInputError(f"unknown Qwen3-TTS speaker {speaker!r}; use one of {sorted(SPEAKERS)}")
    return SPEAKERS[key][0]


def variant_for(mode: str, size: str) -> str:
    if mode == "design":
        return "1.7b-design"  # the only voice-design model
    if size not in ("0.6b", "1.7b"):
        raise QwenNotInstalled(f"SPEECH_QWEN_SIZE must be 0.6b or 1.7b, not {size!r}")
    return f"{size}-{mode}"


def parse_need_overrides(spec: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for part in spec.split(","):
        if "=" in part:
            k, v = part.split("=", 1)
            if k.strip() in REPOS and v.strip().isdigit():
                out[k.strip()] = int(v.strip())
    return out


@dataclass
class QwenResult:
    wav: bytes
    seconds: float
    processing_s: float
    variant: str
    repo: str
    revision: str | None
    memory: dict[str, Any]


class _Worker:
    """One worker process and a reader thread that turns its stdout lines into a queue."""

    def __init__(self, python: str, cwd: Path, device: str) -> None:
        import os

        env = dict(os.environ, SPEECH_DEVICE=device)
        self.proc = subprocess.Popen(
            [python, "-m", "app.qwen_worker"],
            cwd=str(cwd),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            env=env,
        )
        self.lines: queue.Queue[str | None] = queue.Queue()
        threading.Thread(target=self._read, name="qwen-reader", daemon=True).start()

    def _read(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def recv(self, timeout: float) -> dict[str, Any]:
        try:
            line = self.lines.get(timeout=timeout)
        except queue.Empty:
            raise QwenBusy(f"the Qwen3-TTS worker did not answer within {timeout:.0f}s") from None
        if line is None:
            raise QwenBusy(f"the Qwen3-TTS worker exited (code {self.proc.poll()})")
        return json.loads(line)

    def call(self, timeout: float, **req: Any) -> dict[str, Any]:
        assert self.proc.stdin is not None
        try:
            self.proc.stdin.write(json.dumps(req) + "\n")
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError) as e:
            raise QwenBusy(f"the Qwen3-TTS worker is gone: {e}") from e
        return self.recv(timeout)

    def alive(self) -> bool:
        return self.proc.poll() is None

    def stop(self) -> None:
        if self.alive():
            try:
                self.call(10, op="exit")
            except Exception:
                pass
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(5)


class QwenEngine:
    def __init__(self, cfg: Config, *, free_mb=None, worker_factory=None) -> None:
        self.cfg = cfg
        self._lock = threading.Lock()
        self._worker: _Worker | None = None
        self._loaded: str | None = None
        self._last_used = 0.0
        self._need = {**NEED_MB, **parse_need_overrides(cfg.qwen_vram_mb)}
        self._free_mb = free_mb or self._device_free_mb
        self._factory = worker_factory or (
            lambda: _Worker(cfg.qwen_python, Path(__file__).resolve().parent.parent, cfg.device)
        )
        self.last_error: str | None = None
        self._stop = threading.Event()

    # ------------------------------------------------------------------ state

    def model_dir(self, variant: str) -> Path:
        return self.cfg.qwen_dir / REPOS[variant].split("/", 1)[1]

    def installed(self, variant: str) -> bool:
        d = self.model_dir(variant)
        if variant == ASR_VARIANT:  # sharded weights
            return (d / "config.json").is_file() and any(d.glob("*.safetensors"))
        return (d / "model.safetensors").is_file() and (
            d / "speech_tokenizer" / "model.safetensors"
        ).is_file()

    def asr_available(self) -> bool:
        return self.cfg.qwen_asr_enabled and self.installed(ASR_VARIANT)

    def revision(self, variant: str) -> str | None:
        try:
            meta = json.loads((self.model_dir(variant) / ".virelo-model.json").read_text())
            return str(meta.get("revision") or "") or None
        except (OSError, ValueError):
            return None

    def modes(self) -> dict[str, str | None]:
        """mode -> variant used for it, or None when its model is not installed."""
        out: dict[str, str | None] = {}
        for mode in ("preset", "design", "clone"):
            try:
                v = variant_for(mode, self.cfg.qwen_size)
            except QwenNotInstalled:
                out[mode] = None
                continue
            out[mode] = v if self.cfg.qwen_enabled and self.installed(v) else None
        return out

    def status(self) -> dict[str, Any]:
        modes = self.modes()
        asr = ASR_VARIANT if self.asr_available() else None
        return {
            "enabled": self.cfg.qwen_enabled,
            "asr": (
                {
                    "variant": asr,
                    "repo": REPOS[asr],
                    "revision": self.revision(asr),
                    "need_mb": self._need[asr] + self.cfg.qwen_vram_margin_mb,
                }
                if asr
                else None
            ),
            "size": self.cfg.qwen_size,
            "modes": {
                m: (
                    {
                        "variant": v,
                        "repo": REPOS[v],
                        "revision": self.revision(v),
                        "need_mb": self._need[v] + self.cfg.qwen_vram_margin_mb,
                    }
                    if v
                    else None
                )
                for m, v in modes.items()
            },
            "loaded": self._loaded,
            "worker_running": bool(self._worker and self._worker.alive()),
            "idle_seconds": self.cfg.qwen_idle_seconds,
            "last_error": self.last_error,
        }

    def public_info(self) -> dict[str, Any]:
        modes = self.modes()
        return {
            "available": any(modes.values()),
            "modes": {m: v is not None for m, v in modes.items()},
            "asr": self.asr_available(),
            "size": self.cfg.qwen_size,
            "speakers": [
                {"id": k, "name": name, "description": d, "native_lang": lang}
                for k, (name, d, lang) in SPEAKERS.items()
            ],
            "default_speaker": DEFAULT_SPEAKER,
            "languages": sorted(LANGUAGES),
            # Style instructions for preset speakers need the 1.7B CustomVoice model.
            "preset_style": self.cfg.qwen_size == "1.7b",
            "max_text_chars": self.cfg.qwen_max_text_chars,
            "clone_ref_seconds": [self.cfg.clone_ref_min_seconds, self.cfg.clone_ref_max_seconds],
        }

    @staticmethod
    def _device_free_mb() -> int | None:
        try:
            import torch

            if not torch.cuda.is_available():
                return None
            return int(torch.cuda.mem_get_info()[0] // 2**20)
        except Exception:
            return None

    # ------------------------------------------------------------------ lifecycle

    def _kill(self) -> None:
        w, self._worker, self._loaded = self._worker, None, None
        if w is not None:
            w.stop()

    def _ensure(self, variant: str) -> _Worker:
        if self._worker is not None and not self._worker.alive():
            self._worker, self._loaded = None, None
        if self._loaded == variant and self._worker is not None:
            return self._worker
        if self._worker is not None and self._loaded is not None:
            # Free the current model before measuring what is left for the next one.
            self._worker.call(60, op="unload")
            self._loaded = None
        need = self._need[variant] + self.cfg.qwen_vram_margin_mb
        if self.cfg.device.startswith("cuda"):
            free = self._free_mb()
            # A running worker already holds its CUDA context (part of `need`).
            held = 400 if self._worker is not None else 0
            if free is not None and free + held < need:
                if self._worker is not None:
                    self._kill()
                raise VramShort(
                    f"not enough free GPU memory for Qwen3 {variant}: needs {need} MB, {free} MB free",
                    need_mb=need,
                    free_mb=free,
                )
        if self._worker is None:
            w = self._factory()
            hello = w.recv(120)
            if not hello.get("ok"):
                w.stop()
                raise QwenBusy(f"the Qwen3-TTS worker failed to start: {hello}")
            self._worker = w
        extra: dict[str, Any] = {}
        if variant == ASR_VARIANT:
            extra = {"batch": self.cfg.qwen_asr_batch, "max_new_tokens": self.cfg.qwen_asr_max_new_tokens}
        r = self._worker.call(300, op="load", path=str(self.model_dir(variant)), max_mb=need, **extra)
        if not r.get("ok"):
            msg = r.get("message", "")
            self._kill()
            if r.get("error") == "oom":
                raise VramShort(f"Qwen3 {variant} ran out of GPU memory while loading: {msg}", need_mb=need)
            raise QwenBusy(f"Qwen3 {variant} failed to load: {msg}")
        log.info("loaded %s in %ss, memory %s", variant, r.get("load_s"), r.get("memory"))
        self._loaded = variant
        return self._worker

    def reap_idle(self) -> bool:
        """Stop the worker if it has been idle for too long. Returns True when it stopped it."""
        if self._worker is None or time.monotonic() - self._last_used < self.cfg.qwen_idle_seconds:
            return False
        if not self._lock.acquire(blocking=False):
            return False
        try:
            if self._worker is not None and time.monotonic() - self._last_used >= self.cfg.qwen_idle_seconds:
                log.info("stopping the idle Qwen3-TTS worker (%s)", self._loaded)
                self._kill()
                return True
            return False
        finally:
            self._lock.release()

    def start_reaper(self) -> None:
        def loop() -> None:
            while not self._stop.wait(min(15.0, max(1.0, self.cfg.qwen_idle_seconds / 4))):
                try:
                    self.reap_idle()
                except Exception:
                    log.exception("idle reaper")

        threading.Thread(target=loop, name="qwen-reaper", daemon=True).start()

    def shutdown(self) -> None:
        self._stop.set()
        with self._lock:
            self._kill()

    # ------------------------------------------------------------------ synthesis

    def synthesize(
        self,
        mode: str,
        text: str,
        *,
        language: str | None = None,
        speaker: str | None = None,
        instruct: str | None = None,
        ref_wav: bytes | None = None,
        ref_text: str | None = None,
        seed: int | None = None,
    ) -> QwenResult:
        """Blocking: call from a worker thread."""
        if not self.cfg.qwen_enabled:
            raise QwenNotInstalled("Qwen3-TTS is disabled on this server (SPEECH_QWEN_ENABLED=false)")
        req: dict[str, Any] = {
            "op": "generate",
            "mode": mode,
            "text": text,
            "language": resolve_language(language),
            "max_new_tokens": self.cfg.qwen_max_new_tokens,
        }
        if seed is not None:
            req["seed"] = seed
        if mode == "preset":
            req["speaker"] = resolve_speaker(speaker)
            if instruct:
                req["instruct"] = instruct
        elif mode == "design":
            if not (instruct or "").strip():
                raise QwenInputError("voice design needs a description of the voice")
            req["instruct"] = instruct.strip()
        elif mode == "clone":
            if not ref_wav:
                raise QwenInputError("voice cloning needs a reference recording")
            import base64

            req["ref_wav_b64"] = base64.b64encode(ref_wav).decode()
            req["ref_text"] = (ref_text or "").strip()
        else:
            raise QwenInputError(f"unknown mode {mode!r}")
        variant = variant_for(mode, self.cfg.qwen_size)
        if not self.installed(variant):
            raise QwenNotInstalled(
                f"Qwen3-TTS model {REPOS[variant]} is not installed (expected in {self.model_dir(variant)})"
            )
        r = self._run(
            variant, req, label="Qwen3-TTS", wait=self.cfg.qwen_queue_timeout, timeout=self.cfg.qwen_timeout
        )
        import base64

        return QwenResult(
            wav=base64.b64decode(r["wav_b64"]),
            seconds=float(r["seconds"]),
            processing_s=float(r["processing_s"]),
            variant=variant,
            repo=REPOS[variant],
            revision=self.revision(variant),
            memory=r.get("memory") or {},
        )

    # ------------------------------------------------------------------ transcription

    def transcribe(
        self, pcm16: bytes, spans: list[tuple[int, int]], language: str | None, *, audio_seconds: float
    ) -> list[dict[str, str]]:
        """Qwen3-ASR on each span [(start, end) in samples] of 16 kHz mono int16 PCM. Blocking.

        `language` is a Qwen3-ASR language name, or None to detect it. Returns [{"text", "language"}] per span.
        The audio goes to the worker through a temporary file, not the pipe (30 minutes are about 58 MB).
        """
        if not self.cfg.qwen_asr_enabled:
            raise QwenNotInstalled("Qwen3-ASR is disabled on this server (SPEECH_QWEN_ASR_ENABLED=false)")
        if not self.installed(ASR_VARIANT):
            raise QwenNotInstalled(
                f"Qwen3-ASR model {REPOS[ASR_VARIANT]} is not installed (expected in {self.model_dir(ASR_VARIANT)})"
            )
        import os
        import tempfile

        fd, path = tempfile.mkstemp(prefix="virelo-asr-", suffix=".pcm")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(pcm16)
            req = {
                "op": "transcribe",
                "pcm16_path": path,
                "spans": [[int(a), int(b)] for a, b in spans],
                "language": language,
                "pad_s": self.cfg.qwen_asr_pad_seconds,
            }
            # At least one second of processing time per second of audio, never less than the TTS timeout.
            timeout = max(self.cfg.qwen_timeout, audio_seconds)
            r = self._run(
                ASR_VARIANT, req, label="Qwen3-ASR", wait=self.cfg.qwen_asr_queue_timeout, timeout=timeout
            )
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
        segs = r.get("segments") or []
        if len(segs) != len(spans):
            raise QwenBusy(f"Qwen3-ASR returned {len(segs)} segments for {len(spans)}")
        return [{"text": str(x.get("text") or ""), "language": str(x.get("language") or "")} for x in segs]

    # ------------------------------------------------------------------ requests

    def _run(
        self, variant: str, req: dict[str, Any], *, label: str, wait: float, timeout: float
    ) -> dict[str, Any]:
        """Send one request to the worker with `variant` loaded; map failures to the engine's exceptions."""
        if not self._lock.acquire(timeout=wait):
            raise QwenBusy(f"{label} is busy with other requests; try again shortly")
        try:
            self._last_used = time.monotonic()
            try:
                w = self._ensure(variant)
                r = w.call(timeout, **req)
            except QwenBusy:
                self._kill()  # a worker that timed out or died is restarted on the next request
                raise
            if not r.get("ok"):
                err, msg = r.get("error"), r.get("message", "")
                if err == "input":
                    raise QwenInputError(msg)
                if err == "oom":
                    self._kill()
                    raise VramShort(f"{label} ran out of GPU memory: {msg}")
                self._kill()
                raise QwenBusy(f"{label} failed: {msg}")
            self.last_error = None
            return r
        except (VramShort, QwenBusy) as e:
            self.last_error = str(e)
            raise
        finally:
            self._last_used = time.monotonic()
            self._lock.release()
