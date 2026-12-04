# SPDX-License-Identifier: AGPL-3.0-or-later
"""Live test of the speech service through virelo.media.speech: TTS sentences, ASR them back, compare.

Runs inside the backend image (needs httpx and the virelo package):

    python roundtrip.py --url http://speech:8000 [--out /out]

Prints one JSON line per check and exits non-zero if any check fails.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import pathlib
import re
import sys
import time

from virelo.media.errors import MediaError
from virelo.media.speech import SpeechClient, SpeechError, Transcript

CASES = [
    ("af_heart", None, "The quick brown fox jumps over the lazy dog near the riverbank."),
    ("am_michael", None, "Virelo runs speech recognition and synthesis on your own hardware."),
    ("bf_emma", "en-gb", "Please schedule the meeting for half past three on Thursday afternoon."),
    ("ef_dora", "es", "El servidor procesa el audio localmente sin enviar datos a terceros."),
    ("ff_siwis", "fr", "Le modèle transforme le texte en parole en quelques millisecondes."),
]
LONG = (
    "Self-hosting gives you control over where your data lives. "
    "This paragraph is long enough to produce roughly a minute of speech, so that the transcription "
    "timing reflects a realistic request rather than a single short sentence. "
) * 4


def words(s: str) -> list[str]:
    return re.sub(r"[^\w\s']", " ", s.lower()).split()


def wer(ref: str, hyp: str) -> float:
    r, h = words(ref), words(hyp)
    d = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(h) + 1):
            cur = min(d[j] + 1, d[j - 1] + 1, prev + (r[i - 1] != h[j - 1]))
            prev, d[j] = d[j], cur
    return d[len(h)] / max(len(r), 1)


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--out", type=pathlib.Path, default=None)
    a = ap.parse_args()
    failures = 0

    def report(**kw) -> None:
        nonlocal failures
        failures += 0 if kw.get("ok", True) else 1
        print(json.dumps(kw, ensure_ascii=False), flush=True)

    async with SpeechClient(a.url, timeout=600) as c:
        health = await c.health()
        report(check="health", ok=health["status"] == "ok", status=health["status"], gpu=health.get("gpu"))
        voices = await c.voices()
        report(check="voices", ok=len(voices) > 20, count=len(voices))

        for voice, lang, text in CASES:
            t0 = time.monotonic()
            clip = await c.tts(text, voice=voice, lang=lang)
            t1 = time.monotonic()
            tr = await c.asr(clip.audio, filename=f"{voice}.wav")
            t2 = time.monotonic()
            assert isinstance(tr, Transcript)
            if a.out:
                a.out.mkdir(parents=True, exist_ok=True)
                (a.out / f"tts-{voice}.wav").write_bytes(clip.audio)
            err = wer(text, tr.text)
            report(
                check="roundtrip",
                voice=voice,
                ok=err <= 0.15,
                wer=round(err, 3),
                language=tr.language,
                audio_s=clip.duration,
                tts_s=round(t1 - t0, 3),
                asr_s=round(t2 - t1, 3),
                text=text,
                heard=tr.text,
            )

        clip = await c.tts(LONG, voice="af_heart")
        t0 = time.monotonic()
        tr = await c.asr(clip.audio, filename="long.wav", language="en")
        t1 = time.monotonic()
        err = wer(LONG, tr.text)
        report(
            check="long",
            ok=err <= 0.1,
            wer=round(err, 3),
            audio_s=clip.duration,
            tts_processing_s=clip.processing_s,
            asr_s=round(t1 - t0, 3),
            segments=len(tr.segments),
        )
        srt = await c.asr(clip.audio, filename="long.wav", language="en", format="srt")
        vtt = await c.asr(clip.audio, filename="long.wav", language="en", format="vtt")
        report(
            check="subtitles",
            ok=srt.startswith("1\n00:00:") and vtt.startswith("WEBVTT\n\n00:00:"),
            srt_head=srt[:60],
            vtt_head=vtt[:40],
        )

        for name, coro, status in (
            ("text_too_long", c.tts("a" * 100_000), 413),
            ("unknown_voice", c.tts("hello", voice="xx_nobody"), 422),
            ("not_audio", c.asr(b"this is not audio", filename="x.wav"), 422),
        ):
            try:
                await coro
                report(check=name, ok=False, error="accepted")
            except SpeechError as e:
                report(check=name, ok=e.status == status, status=e.status)
            except MediaError as e:
                report(check=name, ok=False, error=str(e))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
