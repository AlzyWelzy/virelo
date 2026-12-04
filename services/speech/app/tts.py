# SPDX-License-Identifier: AGPL-3.0-or-later
"""Text to speech with Kokoro-82M (Apache-2.0), loaded from local files only."""

from __future__ import annotations

import io
import threading
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np

SAMPLE_RATE = 24_000
REPO_ID = "hexgrad/Kokoro-82M"

# Kokoro language codes this image supports. Japanese ('j') and Mandarin ('z') need the misaki[ja] and
# misaki[zh] extras, which are not installed, so their voices are hidden.
LANGS: dict[str, str] = {
    "a": "en-us",
    "b": "en-gb",
    "e": "es",
    "f": "fr",
    "h": "hi",
    "i": "it",
    "p": "pt-br",
}
_ALIASES = {
    "en": "a",
    "en-us": "a",
    "en_us": "a",
    "en-gb": "b",
    "en_gb": "b",
    "es": "e",
    "fr": "f",
    "fr-fr": "f",
    "hi": "h",
    "it": "i",
    "pt": "p",
    "pt-br": "p",
    "pt_br": "p",
}
_GENDER = {"f": "female", "m": "male"}


class TTSInputError(ValueError):
    """The request cannot be synthesised (unknown voice or language)."""


def resolve_lang(lang: str | None, voice: str) -> str:
    if not lang:
        return voice[0]
    key = lang.strip().lower()
    if key in LANGS:
        return key
    if key in _ALIASES:
        return _ALIASES[key]
    raise TTSInputError(f"unsupported language {lang!r}; use one of {sorted(set(_ALIASES) | set(LANGS))}")


@dataclass
class Voice:
    id: str
    lang: str
    gender: str
    path: Path

    def public(self) -> dict:
        return {"id": self.id, "lang": LANGS[self.lang], "lang_code": self.lang, "gender": self.gender}


def wav_bytes(audio: np.ndarray, sample_rate: int = SAMPLE_RATE) -> bytes:
    pcm = (np.clip(audio, -1.0, 1.0) * 32767.0).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


class KokoroTTS:
    def __init__(self, model_dir: Path, device: str) -> None:
        self.model_dir = model_dir
        self.device = device
        self.voices: dict[str, Voice] = {}
        self._model = None
        self._pipelines: dict[str, object] = {}
        self._lock = threading.Lock()

    def load(self, preload_langs: tuple[str, ...] = ("a",)) -> None:
        from kokoro import KModel

        for p in sorted((self.model_dir / "voices").glob("*.pt")):
            vid = p.stem
            if len(vid) > 3 and vid[0] in LANGS and vid[1] in _GENDER and vid[2] == "_":
                self.voices[vid] = Voice(vid, vid[0], _GENDER[vid[1]], p)
        if not self.voices:
            raise RuntimeError(f"no Kokoro voices found in {self.model_dir / 'voices'}")
        self._model = (
            KModel(
                repo_id=REPO_ID,
                config=str(self.model_dir / "config.json"),
                model=str(self.model_dir / "kokoro-v1_0.pth"),
            )
            .to(self.device)
            .eval()
        )
        for lang in preload_langs:
            self._pipeline(lang)
        # Warm up CUDA kernels so the first request is not slow.
        self.synthesize("Ready.", next(iter(self.voices)), 1.0, None)

    @property
    def ready(self) -> bool:
        return self._model is not None

    def _pipeline(self, lang: str):
        pipe = self._pipelines.get(lang)
        if pipe is None:
            from kokoro import KPipeline

            pipe = KPipeline(lang_code=lang, repo_id=REPO_ID, model=self._model)
            self._pipelines[lang] = pipe
        return pipe

    def synthesize(self, text: str, voice: str, speed: float, lang: str | None) -> tuple[bytes, float]:
        """Return (wav bytes, seconds of audio). Blocking: call from a worker thread."""
        v = self.voices.get(voice)
        if v is None:
            raise TTSInputError(f"unknown voice {voice!r}; see GET /v1/voices")
        code = resolve_lang(lang, voice)
        chunks: list[np.ndarray] = []
        with self._lock:
            pipe = self._pipeline(code)
            for result in pipe(text, voice=str(v.path), speed=speed, split_pattern=r"\n+"):
                if result.audio is not None:
                    chunks.append(result.audio.detach().cpu().numpy())
        audio = np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)
        return wav_bytes(audio), len(audio) / SAMPLE_RATE
