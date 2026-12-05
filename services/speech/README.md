# Speech service

<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->

A small FastAPI service that keeps two models resident on one GPU and loads a third on demand:

- **Text to speech:** Kokoro-82M (Apache-2.0), resident.
- **Speech to text:** Whisper large-v3-turbo (MIT), run by faster-whisper on CTranslate2, resident.
- **Text to speech, second engine:** Qwen3-TTS (Apache-2.0): preset speakers, voice design and voice cloning.
  It is loaded on first use in a worker process and unloaded when idle. See [docs/VOICE.md](../../docs/VOICE.md)
  for the design, settings, models and the consent rules for cloning.

The platform calls it through `virelo.media.speech` (`backend/src/virelo/media/speech.py`).

## API

| Method and path | Body | Returns |
| --- | --- | --- |
| `GET /health` | | `200` when both models are loaded, `503` while loading or after a load error. Reports model state, limits and GPU memory. |
| `GET /v1/engines` | | Kokoro and Qwen3-TTS availability, Qwen3-TTS modes, speakers, languages and limits |
| `GET /v1/voices` | | `{"voices": [{"id", "lang", "lang_code", "gender"}], "default": "af_heart"}` |
| `POST /v1/tts` | JSON `{"text", "voice": "af_heart", "speed": 1.0, "lang": null}` | `audio/wav` (24 kHz, mono, 16-bit). Headers `X-Audio-Duration`, `X-Processing-Time`. |
| `POST /v1/tts` (Qwen3-TTS) | JSON `{"text", "engine": "qwen3", "mode": "preset"\|"design", "speaker", "instruct", "lang", "seed"}` | `audio/wav` (24 kHz, mono, 16-bit). Headers also `X-Engine`, `X-Model`, `X-Model-Revision`, `X-Model-Variant`. |
| `POST /v1/tts/clone` | multipart: `file` (reference, 3 to 60 s), `text`, `ref_text`, `lang`, `seed` | As above. Called only by the platform's worker, with a consented voice profile's recording. |
| `POST /v1/asr?format=json\|srt\|vtt` | multipart: `file` (any format FFmpeg decodes), optional `language` (ISO 639-1, default: detect), optional `vad` (default `true`) | JSON `{"text", "language", "language_probability", "duration", "segments": [{"start", "end", "text"}]}`, or SubRip / WebVTT text |

`speed` is 0.5 to 2.0. `lang` accepts `en-us`, `en-gb`, `es`, `fr`, `hi`, `it`, `pt-br` (or the Kokoro
letter code); by default it follows the voice's prefix (`a` = American English, `b` = British English,
`e` Spanish, `f` French, `h` Hindi, `i` Italian, `p` Brazilian Portuguese).

Errors: `413` over a limit, `422` invalid input (unknown voice, unreadable audio), `503` model not ready.
Qwen3-TTS also answers `409` when the model is not downloaded, and `503` with
`{"detail": {"code": "vram_short" | "busy", ...}}` and `Retry-After` when the GPU lacks memory or the worker is
busy restarting; the platform retries those.

### Limits

Requests over a limit are refused, never truncated. All are environment variables:

| Variable | Default | Meaning |
| --- | --- | --- |
| `SPEECH_MAX_TEXT_CHARS` | 5000 | Longest TTS text (characters, after trimming) |
| `SPEECH_MAX_AUDIO_SECONDS` | 1800 | Longest ASR input (checked from the container header first, then after decoding) |
| `SPEECH_MAX_UPLOAD_MB` | 100 | Largest request body (checked from `Content-Length` and while streaming) |
| `SPEECH_ASR_COMPUTE_TYPE` | `float16` | CTranslate2 compute type; `int8_float16` saves VRAM at a small accuracy cost |
| `SPEECH_ASR_BEAM_SIZE` | 5 | Whisper beam size |
| `SPEECH_PRELOAD_LANGS` | `a,b` | Kokoro language pipelines built at start-up; others are built on first use |
| `SPEECH_DEVICE` | `cuda` | `cuda` or `cpu` |

Qwen3-TTS settings (`SPEECH_QWEN_*`) are listed in [docs/VOICE.md](../../docs/VOICE.md#settings).

Requests are serialised per model (one TTS and one ASR at a time); FastAPI runs them in worker threads so
`/health` stays responsive.

## Models

Downloaded with `scripts/pull-models.sh` (runs `virelo-cli models pull` as UID 10001, each repository pinned
to a commit) into `/srv/virelo/models`. Licences were read from the model cards on 2026-12-04. Nothing is downloaded at runtime: the image sets `HF_HUB_OFFLINE=1` and installs
the spaCy English model at build time.

| Model | Hugging Face repo | Files | Licence | Size |
| --- | --- | --- | --- | --- |
| Kokoro-82M | `hexgrad/Kokoro-82M` @ `f3ff357` | `kokoro-v1_0.pth`, `config.json`, `voices/*.pt` (54 voice packs) | Apache-2.0 | 355 MB (weights 327 MB) |
| Whisper large-v3-turbo, CTranslate2 fp16 conversion | `mobiuslabsgmbh/faster-whisper-large-v3-turbo` @ `0a363e9` (from `openai/whisper-large-v3-turbo`, MIT) | `model.bin`, `config.json`, `preprocessor_config.json`, `tokenizer.json`, `vocabulary.json` | MIT | 1.62 GB |

The image also contains `en_core_web_sm` 3.8.0 (spaCy English pipeline, MIT), used by Kokoro's English
grapheme-to-phoneme step, and espeak-ng through `espeakng-loader` (GPL-3.0; used as a fallback for
out-of-vocabulary words and for the non-English voices).

## Measurements

NVIDIA L4 (24 GB), GPU 1 of the development server, image `virelo/speech` as in this folder, 2026-12-04.
Numbers come from `scripts/roundtrip.py`; GPU memory is that of the service's process, sampled every 200 ms
with `nvidia-smi --query-compute-apps`.

| What | Result |
| --- | --- |
| Start-up to ready (both models, warm page cache) | 8 s (Whisper 1.7 s, Kokoro 6.2 s incl. warm-up) |
| GPU memory, idle after loading | 2.8 GB |
| GPU memory, peak during the test (Whisper `float16`) | **3.8 GB** |
| GPU memory, peak with `SPEECH_ASR_COMPUTE_TYPE=int8_float16` | 2.1 GB |
| System RAM of the container after the test | 1.9 GB |
| TTS, one sentence (4.4 s of audio) | 0.06 s |
| TTS, paragraph (53 s of audio) | 0.64 s (about 80x real time) |
| ASR, one sentence (4.4 s) | 0.4 to 0.6 s |
| ASR, 53 s of speech, beam 5, VAD on | 3.1 s (about 17x real time), 12 segments |

On GPU 1 the service shares the card with the TEI embedding and reranking servers (1.4 GB each) and ComfyUI
(up to 15.5 GB per job with `--reserve-vram 8`); the measured total peak with all of them busy or resident was
21.6 GB of 22.6 GB. See the GPU memory plan in `services/comfyui/README.md`.

Round trip (Kokoro voice to Whisper, word error rate after lower-casing and removing punctuation):

| Voice | Language | WER |
| --- | --- | --- |
| `af_heart` | en-us | 0.00 |
| `am_michael` | en-us | 0.00 |
| `bf_emma` | en-gb | 0.00 |
| `ef_dora` | es | 0.00 |
| `ff_siwis` | fr | 0.10 ("parole" heard as "paroles") |
| `af_heart`, 53 s paragraph | en-us | 0.007 |

Limit checks passed: 100,000 characters of text gives `413`; an unknown voice and a non-audio upload give
`422`; with `SPEECH_MAX_AUDIO_SECONDS=30` a 35 s WAV gives `413` (also when its header lies about the
length); with `SPEECH_MAX_UPLOAD_MB=1` a 2 MB upload gives `413`.

## Run

```sh
services/speech/scripts/pull-models.sh
docker build -t virelo/speech:0.1.0 services/speech
docker run -d --name speech --device nvidia.com/gpu=1 \
  -v /srv/virelo/models:/models:ro --network virelo_backend virelo/speech:0.1.0
curl -s http://speech:8000/health          # from a container on the backend network
```

Round-trip test (TTS sentences in five voices and three languages, ASR them back, compare word error
rate, check subtitles and limits), run from the backend image on the same network:

```sh
docker run --rm --network virelo_backend \
  -v "$PWD/backend/src/virelo/media:/app/src/virelo/media:ro" \
  -v "$PWD/services/speech/scripts/roundtrip.py:/roundtrip.py:ro" \
  virelo/backend:local python /roundtrip.py --url http://speech:8000
```

## Dependencies

Qwen3-TTS runs in `/opt/qwen`, a second environment holding only `requirements-qwen.txt` (generated from
`requirements-qwen.in`, command in its header), because `qwen-tts` pins transformers 4.57.3 and Kokoro needs
transformers 5. A `.pth` file makes the main environment's packages (PyTorch and the rest) visible behind it.

`requirements.in` lists the direct dependencies; `requirements.txt` is the complete lock generated from it
with `uv pip compile` (command in its header) and installed with `--no-deps`. PyTorch is the CUDA 12.6
build (2.14.1+cu126) because the CTranslate2 4.9 wheels link against CUDA 12 cuBLAS and cuDNN 9; the
image points `LD_LIBRARY_PATH` at the copies those PyTorch wheels ship, so no CUDA base image is needed.
The NVIDIA libraries are under NVIDIA's own licence terms, as in the other GPU images.

## Limitations

- **Image size: 11.9 GB.** Most of it is the CUDA libraries that the PyTorch wheels bring (cuBLAS, cuDNN,
  NCCL and others). A slimmer image would need Kokoro on ONNX Runtime instead of PyTorch.
- **Languages.** TTS voices for American and British English, Spanish, French, Hindi, Italian and Brazilian
  Portuguese (41 voices). The Japanese and Mandarin voices are hidden: they need the `misaki[ja]` and
  `misaki[zh]` extras (pyopenjtalk, jieba and others), which are not installed. Non-English voices go
  through espeak-ng and sound less natural than the English ones. ASR covers Whisper's ~100 languages.
- **One request per model at a time.** Concurrent requests queue inside the service. That is enough for a
  handful of users; scale out with more replicas on other GPUs.
- **No streaming.** TTS returns the whole WAV; ASR returns after the whole file. Both are fast enough for
  short inputs; streaming would need a WebSocket API.
- **No translation task** (`task=translate`): large-v3-turbo was not trained for it.
- **Whisper on silence or music** can return an empty or hallucinated transcript; VAD (`vad=true`, the
  default) removes most of it.
- faster-whisper 1.2.1's `decode_audio` is incompatible with PyAV 19, so the service decodes audio itself
  with PyAV (`app/asr.py`).
