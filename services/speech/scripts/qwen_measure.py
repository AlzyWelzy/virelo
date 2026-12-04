# SPDX-License-Identifier: AGPL-3.0-or-later
"""Measure Qwen3-TTS variants through the worker process: load time, speed and GPU memory.

Run inside the speech image (it starts app.qwen_worker with the /opt/qwen environment):

    python /srv/speech/scripts/qwen_measure.py --models /models/Qwen --variants 0.6b-preset,1.7b-design \
        --keep-free-mb 1500

Each variant is loaded in a fresh worker process. Before loading, the script checks the GPU's free memory and
refuses to start when less than `--keep-free-mb` would remain for the other services after the variant's
weights; the worker's allocator is capped at (free - keep-free) so it can never take that reserve. Per-process
GPU memory (CUDA context included) is best sampled from the host with `nvidia-smi --query-compute-apps`.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import subprocess
import sys
import time
import wave
from pathlib import Path

VARIANTS = {
    "0.6b-preset": "Qwen3-TTS-12Hz-0.6B-CustomVoice",
    "1.7b-preset": "Qwen3-TTS-12Hz-1.7B-CustomVoice",
    "1.7b-design": "Qwen3-TTS-12Hz-1.7B-VoiceDesign",
    "0.6b-clone": "Qwen3-TTS-12Hz-0.6B-Base",
    "1.7b-clone": "Qwen3-TTS-12Hz-1.7B-Base",
}
SENTENCE = "The quick brown fox jumps over the lazy dog, and then it takes a well deserved nap."
PARAGRAPH = (
    "Virelo is a self-hosted AI operating system. It runs language, image and speech models on your own "
    "hardware, keeps your documents in your own database, and never sends anything to a paid service. "
    "This paragraph is long enough to measure how quickly the speech model produces audio once it is "
    "warm, and how much memory the generation needs on top of the weights."
)
DESIGN = "A calm, warm female narrator in her forties with a clear, slightly low voice and a gentle pace."


def weights_mb(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*.safetensors")) // 2**20


class Worker:
    def __init__(self, python: str) -> None:
        self.p = subprocess.Popen(
            [python, "-m", "app.qwen_worker"],
            cwd="/srv/speech",
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        self.read()

    def read(self) -> dict:
        line = self.p.stdout.readline()
        if not line:
            raise RuntimeError("worker exited")
        return json.loads(line)

    def call(self, **req) -> dict:
        self.p.stdin.write(json.dumps(req) + "\n")
        self.p.stdin.flush()
        return self.read()

    def close(self) -> None:
        try:
            self.call(op="exit")
        except Exception:
            pass
        self.p.wait(30)


def device_free_mb() -> tuple[int, int]:
    import torch

    free, total = torch.cuda.mem_get_info()
    return free // 2**20, total // 2**20


def wav_seconds(b64: str) -> float:
    with wave.open(io.BytesIO(base64.b64decode(b64))) as w:
        return w.getnframes() / w.getframerate()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", default="/models/Qwen")
    ap.add_argument("--variants", default=",".join(VARIANTS))
    ap.add_argument("--keep-free-mb", type=int, default=1500)
    ap.add_argument("--python", default="/opt/qwen/bin/python")
    ap.add_argument("--ref", default="", help="reference WAV for clone variants (default: a design output)")
    ap.add_argument(
        "--ref-text", default=SENTENCE, help="transcript of --ref (empty: speaker embedding only)"
    )
    ap.add_argument("--out", default="", help="directory to save generated WAVs")
    args = ap.parse_args()
    results = []
    ref_b64 = base64.b64encode(Path(args.ref).read_bytes()).decode() if args.ref else ""
    ref_text = SENTENCE if not args.ref else args.ref_text
    for name in args.variants.split(","):
        path = Path(args.models) / VARIANTS[name]
        if not path.is_dir():
            results.append({"variant": name, "skipped": "not downloaded"})
            continue
        free, total = device_free_mb()
        need = weights_mb(path)
        budget = free - args.keep_free_mb
        if budget < need + 300:
            results.append(
                {"variant": name, "skipped": f"only {free} MB free; need > {need + 300 + args.keep_free_mb}"}
            )
            continue
        w = Worker(args.python)
        row: dict = {"variant": name, "weights_mb": need, "free_before_mb": free, "cap_mb": budget}
        try:
            r = w.call(op="load", path=str(path), max_mb=budget)
            if not r["ok"]:
                row["load_error"] = r
                results.append(row)
                continue
            row["load_s"] = r["load_s"]
            row["after_load"] = r["memory"]
            info = w.call(op="info")
            row["speakers"] = info.get("speakers")
            row["languages"] = info.get("languages")
            mode = name.split("-", 1)[1]
            for label, text in (
                ("sentence", SENTENCE),
                ("sentence_warm", SENTENCE),
                ("paragraph", PARAGRAPH),
            ):
                req = {"op": "generate", "mode": mode, "text": text, "language": "English", "seed": 1}
                if mode == "preset":
                    req["speaker"] = "Ryan"
                elif mode == "design":
                    req["instruct"] = DESIGN
                else:
                    if not ref_b64:
                        row[label] = {"skipped": "no reference"}
                        continue
                    req["ref_wav_b64"], req["ref_text"] = ref_b64, ref_text
                t0 = time.monotonic()
                g = w.call(**req)
                if not g["ok"]:
                    row[label] = g
                    continue
                if args.out and label != "sentence_warm":
                    Path(args.out, f"{name}-{label}.wav").write_bytes(base64.b64decode(g["wav_b64"]))
                if mode == "design" and label == "sentence" and not args.ref:
                    ref_b64 = g["wav_b64"]  # reuse the designed voice as the clone reference
                row[label] = {
                    "audio_s": g["seconds"],
                    "processing_s": g["processing_s"],
                    "wall_s": round(time.monotonic() - t0, 2),
                    "rtf": round(g["processing_s"] / max(g["seconds"], 0.01), 2),
                    "memory": g["memory"],
                }
        finally:
            w.close()
        results.append(row)
        print(json.dumps(row), flush=True)
    json.dump(
        results, sys.stdout if not args.out else open(os.path.join(args.out, "results.json"), "w"), indent=1
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
