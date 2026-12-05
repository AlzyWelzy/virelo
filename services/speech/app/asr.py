# SPDX-License-Identifier: AGPL-3.0-or-later
"""Speech to text with Whisper large-v3-turbo (MIT) on faster-whisper / CTranslate2."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO

import numpy as np

SAMPLE_RATE = 16_000
# Uploads are opened as plain files of a known audio (or audio-in-video) container only. Without this, a
# crafted upload (an HLS or DASH playlist, a concat script) makes FFmpeg fetch URLs or read other local files.
DEMUXERS = "wav,w64,mp3,ogg,flac,aac,mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,aiff,caf,amr"
OPEN_OPTIONS = {"protocol_whitelist": "file", "format_whitelist": DEMUXERS}


class AudioInputError(ValueError):
    """The upload is not decodable audio."""


class AudioTooLong(ValueError):
    """The audio exceeds the configured maximum duration."""


@dataclass
class Segment:
    start: float
    end: float
    text: str


@dataclass
class Transcript:
    text: str
    language: str
    language_probability: float
    duration: float
    segments: list[Segment] = field(default_factory=list)

    def public(self) -> dict:
        return {
            "text": self.text,
            "language": self.language,
            "language_probability": round(self.language_probability, 4),
            "duration": round(self.duration, 3),
            "segments": [
                {"start": round(s.start, 3), "end": round(s.end, 3), "text": s.text} for s in self.segments
            ],
        }


def decode_audio(f: BinaryIO, max_seconds: float, rate: int = SAMPLE_RATE) -> np.ndarray:
    """Decode any FFmpeg-readable audio to mono float32 (16 kHz by default), stopping past max_seconds.

    faster-whisper's own decode_audio passes an argument PyAV 19 no longer accepts, so decode here.
    """
    import av

    limit = int(max_seconds * rate) + 1
    resampler = av.audio.resampler.AudioResampler(format="s16", layout="mono", rate=rate)
    chunks: list[np.ndarray] = []
    total = 0
    try:
        with av.open(f, mode="r", options=OPEN_OPTIONS) as c:
            if not c.streams.audio:
                raise AudioInputError("no audio stream found")
            stream = c.streams.audio[0]
            frames = c.decode(stream)
            for frame in _flush_after(frames):
                for out in resampler.resample(frame):
                    arr = out.to_ndarray().reshape(-1)
                    chunks.append(arr)
                    total += arr.shape[0]
                if total > limit:
                    raise AudioTooLong(f"audio is longer than the limit of {max_seconds:.0f}s")
    except (AudioInputError, AudioTooLong):
        raise
    except Exception as e:
        raise AudioInputError(f"cannot decode audio: {e}") from e
    if not chunks:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(chunks).astype(np.float32) / 32768.0


def _flush_after(frames):
    yield from frames
    yield None  # flushes the resampler


def probe_duration(f: BinaryIO) -> float | None:
    """Container duration in seconds without decoding, when the format records it."""
    import av

    try:
        with av.open(f, mode="r", options=OPEN_OPTIONS) as c:
            return c.duration / 1_000_000 if c.duration else None
    except Exception as e:
        raise AudioInputError(f"cannot read audio: {e}") from e
    finally:
        f.seek(0)


class WhisperASR:
    def __init__(self, model_dir: Path, device: str, compute_type: str, beam_size: int) -> None:
        self.model_dir = model_dir
        self.device = device
        self.compute_type = compute_type
        self.beam_size = beam_size
        self._model = None
        self._lock = threading.Lock()

    def load(self) -> None:
        from faster_whisper import WhisperModel

        self._model = WhisperModel(
            str(self.model_dir), device=self.device, compute_type=self.compute_type, local_files_only=True
        )

    @property
    def ready(self) -> bool:
        return self._model is not None

    def transcribe(
        self, f: BinaryIO, language: str | None, max_seconds: float, vad: bool = True
    ) -> Transcript:
        """Blocking: call from a worker thread."""
        known = probe_duration(f)
        if known is not None and known > max_seconds:
            raise AudioTooLong(f"audio is {known:.0f}s; the limit is {max_seconds:.0f}s")
        audio = decode_audio(f, max_seconds)
        duration = len(audio) / SAMPLE_RATE
        if duration > max_seconds:
            raise AudioTooLong(f"audio is {duration:.0f}s; the limit is {max_seconds:.0f}s")
        if duration == 0:
            raise AudioInputError("audio is empty")
        with self._lock:
            segments, info = self._model.transcribe(
                audio,
                language=language or None,
                beam_size=self.beam_size,
                vad_filter=vad,
                condition_on_previous_text=False,
            )
            segs = [Segment(s.start, s.end, s.text.strip()) for s in segments]
        return Transcript(
            text=" ".join(s.text for s in segs if s.text).strip(),
            language=info.language,
            language_probability=info.language_probability,
            duration=duration,
            segments=segs,
        )


def _ts(seconds: float, sep: str) -> str:
    ms = int(round(seconds * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{ms:03d}"


def to_srt(segments: list[Segment]) -> str:
    blocks = [
        f"{i}\n{_ts(s.start, ',')} --> {_ts(s.end, ',')}\n{s.text}\n"
        for i, s in enumerate((s for s in segments if s.text), 1)
    ]
    return "\n".join(blocks)


def to_vtt(segments: list[Segment]) -> str:
    blocks = [f"{_ts(s.start, '.')} --> {_ts(s.end, '.')}\n{s.text}\n" for s in segments if s.text]
    return "WEBVTT\n\n" + "\n".join(blocks)
