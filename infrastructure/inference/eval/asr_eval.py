# SPDX-License-Identifier: AGPL-3.0-or-later
"""Compare Whisper large-v3-turbo (Virelo's speech service) with Qwen3-ASR on public test clips.

Stages (each reads/writes under DATA=/eval/data, results in /eval/out):
  prep     40 LibriSpeech test-clean clips (en) + 40 FLEURS test clips each for hi, de, zh, with references
  service E  POST every clip to http://speech:8000/v1/asr with its language and engine E (whisper or qwen3):
           Virelo's real path, including Qwen3-ASR's voice-activity segments. Writes whisper.json or
           service-qwen3.json, with the number of segments and any fallback to Whisper.
  qwen M   transcribe every clip with Qwen3-ASR from /models/Qwen/M (transformers backend, bf16)
  score    WER per language (CER for zh) after the same normalisation for every system
"""

import io
import json
import os
import re
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
from pathlib import Path

BASE = os.environ.get("EVAL_DIR", "/eval")
DATA, OUT = f"{BASE}/data", f"{BASE}/out"
N = 40
LANGS = {"en": "English", "hi": "Hindi", "de": "German", "zh": "Chinese"}
FLEURS = {"hi": "hi_in", "de": "de_de", "zh": "cmn_hans_cn"}


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path, obj, **kw):
    Path(path).write_text(json.dumps(obj, ensure_ascii=False, **kw), encoding="utf-8")


def clips():
    return read_json(f"{OUT}/clips.json")


def prep():
    import pyarrow.parquet as pq

    os.makedirs(f"{OUT}/audio", exist_ok=True)
    out = []
    # LibriSpeech test-clean: rows API, evenly spaced over the 2,620 utterances (many speakers).
    for k in range(N):
        off = k * 2620 // N
        q = urllib.parse.urlencode(
            {
                "dataset": "openslr/librispeech_asr",
                "config": "clean",
                "split": "test",
                "offset": off,
                "length": 1,
            }
        )
        row = json.load(
            urllib.request.urlopen(f"https://datasets-server.huggingface.co/rows?{q}", timeout=60)
        )
        r = row["rows"][0]["row"]
        a = r["audio"][0] if isinstance(r["audio"], list) else r["audio"]
        path = f"{OUT}/audio/en-{k:02d}.flac"
        with open(path, "wb") as f:
            f.write(urllib.request.urlopen(a["src"], timeout=120).read())
        out.append({"id": f"en-{k:02d}", "lang": "en", "path": path, "ref": r["text"]})
    # FLEURS test: evenly spaced rows; `raw_transcription` keeps casing and punctuation, which norm() removes.
    for lang, cfg in FLEURS.items():
        t = pq.read_table(
            f"{DATA}/fleurs-{cfg}-test.parquet", columns=["audio", "transcription", "raw_transcription"]
        )
        n = t.num_rows
        for k in range(N):
            i = k * n // N
            row = t.slice(i, 1).to_pylist()[0]
            path = f"{OUT}/audio/{lang}-{k:02d}.wav"
            with open(path, "wb") as f:
                f.write(row["audio"]["bytes"])
            out.append({"id": f"{lang}-{k:02d}", "lang": lang, "path": path, "ref": row["raw_transcription"]})
    write_json(f"{OUT}/clips.json", out, indent=1)
    print("prepared", len(out), "clips")


def service(engine):
    res = {}
    t0 = time.perf_counter()
    for c in clips():
        boundary = "----virelo-eval"
        body = io.BytesIO()
        for name, val in (("language", c["lang"]), ("engine", engine)):
            body.write(
                f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{val}\r\n'.encode()
            )
        body.write(
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{os.path.basename(c["path"])}"\r\n'
            "Content-Type: application/octet-stream\r\n\r\n".encode()
        )
        body.write(Path(c["path"]).read_bytes())
        body.write(f"\r\n--{boundary}--\r\n".encode())
        req = urllib.request.Request(
            "http://speech:8000/v1/asr?format=json",
            data=body.getvalue(),
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        t = time.perf_counter()
        with urllib.request.urlopen(req, timeout=600) as r:
            d = json.load(r)
            used = r.headers.get("X-Engine", "")
        res[c["id"]] = {
            "hyp": d.get("text", ""),
            "s": time.perf_counter() - t,
            "segments": len(d.get("segments") or []),
            "engine": used,
            "fallback": d.get("fallback"),
        }
    name = "whisper" if engine == "whisper" else f"service-{engine}"
    write_json(f"{OUT}/{name}.json", res, indent=1)
    fell = sum(1 for v in res.values() if v["fallback"])
    print(name, "done in", round(time.perf_counter() - t0, 1), "s;", fell, "fell back to Whisper")


def qwen(model):
    import torch
    from qwen_asr import Qwen3ASRModel

    m = Qwen3ASRModel.from_pretrained(
        f"/models/Qwen/{model}", dtype=torch.bfloat16, device_map="cuda:0", max_new_tokens=256
    )
    cs = clips()
    m.transcribe(audio=[cs[0]["path"]], language=[LANGS[cs[0]["lang"]]])  # warm-up
    res = {}
    t0 = time.perf_counter()
    for c in cs:
        t = time.perf_counter()
        r = m.transcribe(audio=[c["path"]], language=[LANGS[c["lang"]]])[0]
        res[c["id"]] = {"hyp": r.text, "s": time.perf_counter() - t}
    write_json(f"{OUT}/{model}.json", res, indent=1)
    print(
        model,
        "done in",
        round(time.perf_counter() - t0, 1),
        "s; peak GPU",
        round(torch.cuda.max_memory_allocated() / 1e9, 2),
        "GB",
    )


def norm(s, lang):
    s = unicodedata.normalize("NFKC", s).lower()
    # Drop punctuation and symbols in every script; keep letters, marks (Devanagari vowel signs) and digits.
    s = "".join(ch if unicodedata.category(ch)[0] in "LMN" or ch.isspace() else " " for ch in s)
    s = re.sub(r"\s+", " ", s).strip()
    return list(s.replace(" ", "")) if lang == "zh" else s.split()


def edits(a, b):
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y)))
        prev = cur
    return prev[-1]


def score(systems):
    cs = clips()
    audio_s = {}
    for c in cs:
        import soundfile as sf

        info = sf.info(c["path"])
        audio_s[c["id"]] = info.frames / info.samplerate
    rows = []
    for sysname in systems:
        res = read_json(f"{OUT}/{sysname}.json")
        for lang in LANGS:
            e = n = 0
            secs = audio = 0.0
            for c in cs:
                if c["lang"] != lang:
                    continue
                ref, hyp = norm(c["ref"], lang), norm(res[c["id"]]["hyp"], lang)
                e += edits(ref, hyp)
                n += len(ref)
                secs += res[c["id"]]["s"]
                audio += audio_s[c["id"]]
            rows.append((sysname, lang, 100 * e / n, audio / secs))
    print(f"{'system':28} {'lang':4} {'error %':>8} {'x realtime':>10}")
    for s, lang, err, rtf in rows:
        print(f"{s:28} {lang:4} {err:8.2f} {rtf:10.1f}")
    write_json(f"{OUT}/scores.json", rows)


if __name__ == "__main__":
    stage = sys.argv[1]
    if stage == "prep":
        prep()
    elif stage == "service":
        service(sys.argv[2])
    elif stage == "qwen":
        qwen(sys.argv[2])
    elif stage == "score":
        score(sys.argv[2:])
