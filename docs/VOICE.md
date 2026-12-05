# Voice: Qwen3-TTS voice design and consented voice cloning

<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->

Virelo speaks with two text-to-speech engines, both running on your own GPU:

- **Kokoro** (82M parameters, the default): fast, 41 preset voices in 7 languages.
- **Qwen3-TTS** (Apache-2.0): 9 preset speakers with style instructions, **voice design** (a new voice from a
  written description) and **voice cloning** from a **voice profile**: a reference recording of a person
  who has consented. 10 languages: English, Chinese, Japanese, Korean, German, French, Russian, Portuguese,
  Spanish and Italian.

Cloning never takes a raw audio file. It only takes a voice profile, and a profile exists only after a
workspace member has affirmed a consent statement. That statement is stored with the profile and in the audit
log.

This page is for operators (first part) and API users (second part).

## For operators

### What runs where

Qwen3-TTS runs inside the existing **speech** service (`services/speech`) on the media GPU (GPU 1), next to
Kokoro and Whisper. It does not get a container of its own. The same worker process also runs the optional
Qwen3-ASR transcription engine, one model at a time ([docs/models.md](models.md#speech-to-text-whisper-or-qwen3-asr)).

- It runs in a separate worker process (`app/qwen_worker.py`) with its own Python environment, `/opt/qwen`.
  `qwen-tts` 0.1.1 pins `transformers==4.57.3`, but Kokoro needs transformers 5. The `/opt/qwen` environment
  holds only the packages that differ (`requirements-qwen.txt`) and shares PyTorch, NumPy and the rest with
  the main environment through a `.pth` file.
- The model is **loaded on first use** and **unloaded after `SPEECH_QWEN_IDLE_SECONDS`** (default 300 s)
  without requests. Unloading ends the worker process, so all of its GPU memory is returned, CUDA context
  included.
- One Qwen3-TTS model is in memory at a time: preset (CustomVoice), design (VoiceDesign) or clone (Base).
  A request for another mode swaps the model, which takes a few seconds.
- **Not enough GPU memory is a retryable error, never a crash.** Before loading, the service compares the
  free GPU memory with the variant's need plus `SPEECH_QWEN_VRAM_MARGIN_MB`. If there is not enough, it
  answers `503` with `{"detail": {"code": "vram_short", "need_mb", "free_mb"}}` and `Retry-After`. The worker
  also caps its own allocator at the free memory it was given. An out-of-memory error during generation
  unloads the model and returns the same retryable `503`.
- The worker side (`speech.tts` job) handles `vram_short` in two steps. If ComfyUI is idle (its queue is
  empty), the job asks it once to unload its models (`POST /free`). It then waits and retries for up to
  `VIRELO_SPEECH_QWEN_WAIT_S` (default 300 s), heartbeating meanwhile. After that it fails with a
  retryable error. Kokoro and Whisper are unaffected: they stay resident as before.
- No network at runtime. The image sets `HF_HUB_OFFLINE=1` and the worker loads with `local_files_only`.
  The weights are read-only under `/models/Qwen`.

### Models and downloads

Each repository is pinned to a commit (`MODEL_LICENSES.md`, `backend/src/virelo/inference/catalog.py`,
`services/speech/scripts/pull-models.sh`). Each one includes its own copy of the speech tokenizer. Sizes are
those measured on disk after download.

| Model (Hugging Face repo @ commit) | Used for | Downloaded when | Size on disk |
| --- | --- | --- | --- |
| `Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign` @ `5ecdb67` | voice design | always (voice design exists only as 1.7B) | 4.52 GB |
| `Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice` @ `0c0e305` | preset speakers, with style | `VIRELO_QWEN_TTS_SIZE=1.7b` (default) | 4.52 GB |
| `Qwen/Qwen3-TTS-12Hz-1.7B-Base` @ `fd4b254` | cloning | `VIRELO_QWEN_TTS_SIZE=1.7b` (default) | 4.54 GB |
| `Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice` @ `85e237c` | preset speakers, no style | `VIRELO_QWEN_TTS_SIZE=0.6b` | 2.50 GB |
| `Qwen/Qwen3-TTS-12Hz-0.6B-Base` @ `5d83992` | cloning | `VIRELO_QWEN_TTS_SIZE=0.6b` | 2.52 GB |

The default download (1.7b) is **13.6 GB**; with `0.6b` it is **9.5 GB**. The files go to
`/srv/virelo/models/Qwen/<repo name>/`. They are downloaded by `install.sh` with the other media models
(`MEDIA_SPEECH_GB` is now 16), by `services/speech/scripts/pull-models.sh`, or one at a time from
**Admin → Models**. `VIRELO_QWEN_TTS=0` skips them and switches the engine off.

### Settings

Speech service (`compose.yaml`, service `speech`):

| Variable | Default | Meaning |
| --- | --- | --- |
| `SPEECH_QWEN_ENABLED` (`VIRELO_QWEN_TTS`) | `1` | `0` switches Qwen3-TTS off. Kokoro is unaffected. |
| `SPEECH_QWEN_SIZE` (`VIRELO_QWEN_TTS_SIZE`) | `1.7b` | Size used for preset speakers and cloning: `1.7b` or `0.6b`. Design is always 1.7B. |
| `SPEECH_QWEN_IDLE_SECONDS` (`VIRELO_QWEN_TTS_IDLE_SECONDS`) | `300` | Unload after this many seconds without requests |
| `SPEECH_QWEN_VRAM_MARGIN_MB` | `512` | Free memory required above a variant's need before loading |
| `SPEECH_QWEN_VRAM_MB` | | Per-variant override of the need, for example `1.7b-design=7000,0.6b-clone=5000` |
| `SPEECH_QWEN_MAX_TEXT_CHARS` | `2000` | Longest text per request |
| `SPEECH_QWEN_MAX_NEW_TOKENS` | `4096` | Generation limit (12.5 tokens per second of audio, so about 5 minutes) |
| `SPEECH_QWEN_TIMEOUT` | `600` | Seconds one generation may take |
| `SPEECH_CLONE_REF_MIN_SECONDS`, `SPEECH_CLONE_REF_MAX_SECONDS` | `3`, `60` | Allowed length of a reference recording |

The service's memory limit is raised from 4 GB to 8 GB, because the worker holds the model in host memory
while loading.

Platform (read by the worker and the API):

| Variable | Default | Meaning |
| --- | --- | --- |
| `VIRELO_SPEECH_QWEN_WAIT_S` | `300` | How long a job waits for GPU memory before failing (retryable) |
| `VIRELO_SPEECH_QWEN_FREE_COMFYUI` | `true` | Ask an idle ComfyUI to unload its models when memory is short |
| `VIRELO_VOICE_REQUIRE_SPOKEN_CONSENT` | `false` | Require a spoken consent recording for every new voice profile |
| `VIRELO_VOICE_CONSENT_MIN_SIMILARITY` | `0.8` | How closely the spoken consent must match the phrase (word-level, 0 to 1) |

### GPU memory

Measured on the development server (NVIDIA L4, 24 GB; PyTorch 2.14, bf16, no flash-attention), with
`services/speech/scripts/qwen_measure.py` and `nvidia-smi` sampling the worker process twice a second:

| 1.7B variant | Load | GPU memory after loading (allocator) | Process peak, 22 s paragraph (`nvidia-smi`) |
| --- | --- | --- | --- |
| CustomVoice (preset speakers) | 2.2 s | 4.1 GB | 5,156 MiB |
| VoiceDesign | 0.9 s | 4.1 GB | 5,206 MiB |
| Base (cloning) | 2.3 s | 4.1 GB | 5,330 MiB |

Memory grows with the length of the audio (about 40 MB per second of speech). The longest allowed request
(2,000 characters, which ran to the 4,096-token limit: 328 s of audio) peaked at 6,198 MB reserved by the
allocator, about 6.4 GiB for the process. So the service reserves **6.5 GB** for any 1.7B variant
(`NEED_MB`), plus a 512 MB margin (`SPEECH_QWEN_VRAM_MARGIN_MB`).

The 0.6B models, measured the same way on the live server (2026-12-05): **2.1 GB** allocated after loading
(CustomVoice and Base alike) and a **3.3 GB** worker peak while generating 51 s of audio. Preset speech ran
faster than real time (9.2 s of English in 8.9 s, 3.9 s of Chinese in 2.6 s). The service reserves
**4.5 GB** for a 0.6B variant, which leaves room for the longest requests (memory grows with the length of
the audio, as with 1.7B).

Measure on your own hardware with `services/speech/scripts/qwen_measure.py` (run it in the speech container).
It loads each variant in a worker, generates a sentence and a paragraph, and reports load time, allocator
memory and real-time factor; sample `nvidia-smi --query-compute-apps` alongside for the process total. Set
`SPEECH_QWEN_VRAM_MB` (for example `1.7b-design=7000`) to override.

The default size is **1.7b**. Voice design exists only at 1.7B, so the largest memory need is the same
whichever size you pick. The 1.7B models also follow style instructions for preset
speakers, which 0.6B ignores. Choose `0.6b` to make preset speakers and cloning lighter and faster, for
example when ComfyUI leaves less than about 7 GB free.

On GPU 1 of the development server the other services hold about 6 GB while ComfyUI is idle (two TEI servers,
1.4 GB each; Kokoro and Whisper in the speech service, about 3.2 GB), so a 24 GB card has room for Qwen3-TTS
1.7B (6.5 GB plus the margin) only while ComfyUI holds less than about 10 GB. That is why the job asks an idle ComfyUI to free its models.
ComfyUI reloads them on its next job, which costs that job a few seconds.

### Speed

On CPU only (development server, `0.6B-CustomVoice`), the worker took 73 s for 6.2 s of audio,
about 12 times slower than real time.

On the L4, every 1.7B variant generates faster than real time once loaded: a real-time factor of 0.71 to
0.74 (a 22 s paragraph in about 16 s); the first sentence after loading is a little slower (0.79 to 0.86).
The longest allowed request, 328 s of audio, took 248 s.

The end-to-end test (`backend/tests/e2e/test_voice.py`) passes on the GPU in 40 seconds (one 1.7B voice
design, consented profiles and a 1.7B clone, Kokoro recordings and the Whisper checks). It also passed on CPU
in 2 minutes 15 seconds on a 12-CPU container.

### Upgrading an installation

1. Download the models: `services/speech/scripts/pull-models.sh` (or **Admin → Models**).
2. Rebuild the `speech`, `backend` (API and worker) and `web` images.
3. Run the database migration `voice_01` (`virelo-cli db upgrade`).
4. Restart `speech`, `api`, `worker` and `web`.

## For API users

### Engines

`GET /api/voice/engines`: what can be used right now:

```json
{
  "kokoro": {"available": true, "model": "hexgrad/Kokoro-82M", "voices": 41},
  "qwen3": {"available": true, "modes": {"preset": true, "design": true, "clone": true}, "size": "1.7b",
            "speakers": [{"id": "aiden", "name": "Aiden", "description": "...", "native_lang": "en"}],
            "default_speaker": "aiden", "languages": ["auto", "en", "zh", "..."], "preset_style": true,
            "max_text_chars": 2000, "clone_ref_seconds": [3, 60]}
}
```

A mode is `false` when its model is not downloaded.

### Generating speech

`POST /api/workspaces/{ws}/jobs` with `kind: "speech.tts"`:

| Input | Engine | Meaning |
| --- | --- | --- |
| `text` | both | Up to 5000 characters (Kokoro) or 2000 (Qwen3-TTS) |
| `engine` | | `"kokoro"` (default) or `"qwen3"` |
| `voice`, `speed` | Kokoro | As before. `speed` other than 1.0 is refused for Qwen3-TTS. |
| `lang` | both | Qwen3-TTS: `auto` (default), `en`, `zh`, `ja`, `ko`, `de`, `fr`, `ru`, `pt`, `es`, `it` (`en-us`, `pt-br` and similar are accepted) |
| `speaker`, `style` | Qwen3-TTS preset | One of `aiden`, `ryan`, `vivian`, `serena`, `uncle_fu`, `dylan`, `eric`, `ono_anna`, `sohee`. `style` is an instruction such as "cheerful, a little faster" (1.7B only). |
| `voice_description` | Qwen3-TTS design | The voice to invent, for example "a calm, warm female narrator" |
| `voice_profile_id` | Qwen3-TTS clone | A voice profile of this workspace whose status is `ready` |
| `seed` | Qwen3-TTS | For repeatable output |
| `name` | both | File name of the result |

Give at most one of `speaker`, `voice_description` and `voice_profile_id`. With none of them, the default
speaker is used. Qwen3-TTS options without `engine: "qwen3"` are refused (`422`).

The resulting audio file's provenance records `engine`, `mode`, `model`, `model_revision`, `variant`, `seed`,
`voice_profile_id`, `voice_description` or `speaker` and `style`. For cloned speech it also records
`synthetic_voice_of` (the speaker's name), and the file's metadata has `synthetic_voice: true`. Using a profile
writes a `voice_profile.use` audit entry.

The agent tool `create_speech` takes the same options: `engine`, `speaker`, `style`, `voice_description`,
`voice_profile` (an id or a profile name) and `language`.

### Voice profiles

| Method and path | Who | Meaning |
| --- | --- | --- |
| `GET /api/voice/consent` | any user | The current consent statements (`self`, `permission`), the spoken phrase, its version, and whether spoken consent is required |
| `GET /api/workspaces/{ws}/voice-profiles` | members | List |
| `POST /api/workspaces/{ws}/voice-profiles` | owner, admin, member | Create (multipart, below) |
| `GET /api/voice-profiles/{id}` | members | One profile |
| `PATCH /api/voice-profiles/{id}` | owner, admin, member | Change `name`, `description` or `language`. Nothing else can change. |
| `DELETE /api/voice-profiles/{id}` | owner, admin, member | Delete the profile and its recordings |

Creating takes multipart form fields:

- `name` (required).
- `speaker_name` (required): whose voice it is.
- `consent_basis`: `self` (my own voice) or `permission` (someone who gave me permission).
- `consent_affirmed=true` and `consent_version` (the version from `/api/voice/consent`).
- `reference`: the audio file, 3 to 60 seconds.
- `reference_text` (optional): what is said in it.
- `language` (optional).
- `description` (optional).
- `spoken_consent` (optional): an audio file of the speaker saying the consent phrase.

The answer is `201` with the profile in status `pending` and the `prepare_job_id`.

Refusals:

- `422`: consent not affirmed, or a required spoken consent recording missing.
- `409`: a stale consent version, more than 100 profiles in the workspace, or CPU mode.
- `403`: viewers.
- `404`: profiles in other workspaces, as for every workspace resource.

### Consent design

- **The statement is shown in full, and the user ticks it.** The API fills in the speaker's name and the
  basis. It then stores the exact text, the version, the user and the time with the profile, and in the
  audit log (`voice_profile.create`, with the client IP). The database enforces the rules too
  (`voice_profiles_guard`):
  - Consent can only be recorded by the user who inserts the row, and only at the current time.
  - The status starts as `pending`.
  - The consent, the speaker and the recordings can never be changed. A recording can only disappear, when its
    file is deleted.
  - Only the system can mark a profile `ready`.
  - A profile cannot point at a recording from another workspace.
- **A profile is checked before it can be used.** A `voice.prepare` job reads the reference recording:
  - It decodes the recording and checks that it is 3 to 60 seconds long.
  - If no transcript was given, it transcribes the recording with Whisper; the Base model needs the
    transcript to clone well.
  - It records the language.

  Only then is the profile `ready`. If a check fails, the profile becomes `failed` with a reason, and cloning
  with it is refused.
- **Spoken consent is optional, and Whisper checks it.** The speaker records themselves saying "I, {speaker},
  agree that my voice may be used to create a synthetic voice." Whisper transcribes it as English (the
  phrase is in English, whatever the profile's language), and the transcript must
  match the phrase with a word-level similarity of at least 0.8. This shows that the person in the recording
  agreed, not only the user who uploaded it.

  It is optional by default because many legitimate uses have the speaker's written permission but no
  recording of it. Operators who want it for every profile set `VIRELO_VOICE_REQUIRE_SPOKEN_CONSENT=true`.
  Whisper does not check that the voice in the consent recording is the voice in the reference. That would need
  a speaker-verification model, which Virelo does not ship.
- **Deleting stops use.** Deleting a profile deletes its recordings. Any queued job that names it fails with
  "does not exist". The job checks the profile again after generation and discards the audio if the profile
  was deleted meanwhile. Audio already created stays, with its provenance.
- **Cloning only through profiles.** `speech.tts` has no field that takes an audio file. The speech service's
  `/v1/tts/clone` endpoint is internal (backend network only) and is called only by the worker, with the
  profile's recording.

## Limitations

- `qwen-tts` 0.1.1 needs `torchaudio` only for its 25 Hz tokenizer, which Virelo does not use. No torchaudio
  build matches PyTorch 2.14, so the worker installs a stub module in its place.
- One Qwen3-TTS request at a time per speech service. Swapping between preset, design and clone reloads the
  model.
- No streaming: the whole WAV (24 kHz mono) is returned at the end.
- Whisper's language detection for the reference can be wrong on short clips. Give `language` when you know it.
