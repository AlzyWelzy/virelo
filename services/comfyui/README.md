# ComfyUI service (images and video)

<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->

Virelo runs [ComfyUI](https://github.com/Comfy-Org/ComfyUI) headless as a separate service for image and
video generation. The platform never loads ComfyUI code: Temporal activities send API-format workflows
over HTTP through `virelo.media.comfy` (`backend/src/virelo/media/comfy.py`) and download the results.

- **Upstream:** ComfyUI **v0.47.2**, built from the release tarball, whose SHA-256 is pinned in the
  Dockerfile. ComfyUI is **GPL-3.0**; it runs unmodified as its own program, like the other third-party
  images (see `THIRD_PARTY_LICENSES.md`). Its pip dependencies include GPL-3.0 packages from Comfy-Org
  (`comfy-aimdo`, `comfyui-frontend-package`, `comfyui-embedded-docs`); the others are MIT, BSD or Apache-2.0.
- **Base image:** `pytorch/pytorch:2.15.0-cuda13.2-cudnn9-runtime` (PyTorch BSD-3-Clause; CUDA under
  NVIDIA's licence). Runs on Ada (sm_89, NVIDIA L4) and newer.
- **Dependencies:** `requirements.lock` pins every package ComfyUI needs on top of the base image (generated
  by installing ComfyUI's `requirements.txt` into the base image and freezing); it is installed with
  `--no-deps`, so nothing is resolved at build time and the base image's PyTorch is kept.
- **User:** UID/GID 10001, the same as the other Virelo images.

## How it is configured

`entrypoint.sh` starts `main.py` with:

| Flag | Why |
| --- | --- |
| `--listen 0.0.0.0 --port 8188` | API on the internal `backend` network only; no published port |
| `--extra-model-paths-config /opt/virelo/extra_model_paths.yaml` | Models from `/models/comfyui/{checkpoints,diffusion_models,text_encoders,vae,clip_vision,loras,upscale_models}` |
| `--reserve-vram ${COMFYUI_RESERVE_VRAM:-8}` | Leaves 8 GB of the 24 GB card to the speech service and other small models; larger models are partly offloaded to system RAM |
| `--offline` | Disables the paid partner (API) nodes and makes the web UI unable to reach the internet |
| `--disable-all-custom-nodes` | Only built-in nodes; there is no ComfyUI-Manager, no registry and no auto-update (the Manager is not installed and `--enable-manager` is not set) |
| `--disable-product-tips`, `--preview-method none` | Quiet logs, no previews |
| `--disable-metadata` | Prompts are not embedded in output files |
| `--input/--output/--temp/--user-directory /data/...` | All writable state under `/data`; leftovers older than `COMFYUI_RETENTION_MINUTES` (120) are deleted |
| `--max-upload-size ${COMFYUI_MAX_UPLOAD_MB:-50}` | Bounds input images |

`idle_free.py` runs alongside: after `COMFYUI_IDLE_FREE_MINUTES` (default 15; `0` switches it off) with no job,
it asks ComfyUI to unload its models and clear its cache (`POST /free`). Otherwise ComfyUI keeps the models of
recent jobs in system RAM indefinitely: about 20 GB after a video job on the reference server, all of it given
back by the release. The cost is one slower job after an idle period, while the model reloads from disk:
FLUX.1-schnell at 1024×1024 took 21.7 s instead of 7.3–7.7 s on an L4. `/free` never interrupts a job.
Tests: `python3 -m pytest -q services/comfyui/tests`.

Telemetry: `HF_HUB_DISABLE_TELEMETRY=1`, `DO_NOT_TRACK=1`, `HF_HUB_OFFLINE=1` and `TRANSFORMERS_OFFLINE=1` are
set in the image. ComfyUI's own outbound calls are limited to the partner nodes (disabled by `--offline`), the
optional `--front-end-version` download (not used: the pinned frontend package is installed) and a
"deploy to Comfy Cloud" endpoint that only acts on an explicit request carrying a Comfy account credential;
the service is not reachable by users, only by the Virelo worker.

## Workflow templates

`workflows/<name>.json` is a workflow in ComfyUI's API format; `workflows/<name>.params.json` is its sidecar:
which node inputs are parameters (`type`, `targets` as `[node_id, input]` pairs, `default`, `min`, `max`,
`multiple_of`, `max_length`, `required`), the output node ids, and the model files it loads with their
repository and licence. `virelo.media.comfy` validates the sidecar against the graph when it loads a template
(`backend/tests/unit/test_media_comfy.py` checks every template in this folder).

| Template | Model | Parameters |
| --- | --- | --- |
| `flux_schnell_t2i` | FLUX.1 [schnell] fp8 | prompt, width, height, steps (default 4), seed |
| `qwen_image_t2i` | Qwen-Image-2512 fp8 + Lightning 8-step LoRA | prompt, negative, width, height (default 1328), steps (default 8), seed |
| `flux2_klein_edit` | FLUX.2 [klein] 4B | prompt (edit instruction), image, megapixels, steps (default 4), seed |
| `wan22_ti2v_t2v` | Wan 2.2 TI2V-5B | prompt, negative, width, height, frames, fps, steps, seed |
| `wan22_ti2v_i2v` | Wan 2.2 TI2V-5B | as above + image (first frame) |
| `upscale_realesrgan` | Real-ESRGAN x4plus | image, scale_by (after the 4x model: 0.5 = 2x) |

Image parameters take bytes; the client uploads them to ComfyUI's input folder (`POST /upload/image`) first.

## Models

`scripts/pull-models.sh` downloads these with `virelo-cli models pull` (as UID 10001, resumable, each repository
pinned to a commit) into `/srv/virelo/models/<org>/<repo>/`, then links each file into
`/srv/virelo/models/comfyui/<folder>/` with a relative symlink. Licences were read from each repository's model
card on 2026-12-04; the repackaged Comfy-Org files come from the upstream models named in the last column.

| Folder | File | Hugging Face repo @ commit | Licence | Size | Upstream |
| --- | --- | --- | --- | --- | --- |
| checkpoints | `flux1-schnell-fp8.safetensors` (transformer fp8 + T5-XXL fp8 + CLIP-L + VAE in one file) | `Comfy-Org/flux1-schnell` @ `d31e040` | Apache-2.0 | 17.24 GB | `black-forest-labs/FLUX.1-schnell` (Apache-2.0) |
| diffusion_models | `split_files/diffusion_models/qwen_image_2512_fp8_e4m3fn.safetensors` | `Comfy-Org/Qwen-Image_ComfyUI` @ `1f12b17` | Apache-2.0 | 20.43 GB | `Qwen/Qwen-Image-2512` (Apache-2.0) |
| text_encoders | `split_files/text_encoders/qwen_2.5_vl_7b_fp8_scaled.safetensors` | `Comfy-Org/Qwen-Image_ComfyUI` @ `1f12b17` | Apache-2.0 | 9.38 GB | Qwen2.5-VL-7B (Apache-2.0) |
| vae | `split_files/vae/qwen_image_vae.safetensors` | `Comfy-Org/Qwen-Image_ComfyUI` @ `1f12b17` | Apache-2.0 | 0.25 GB | `Qwen/Qwen-Image` |
| loras | `Qwen-Image-2512-Lightning-8steps-V1.0-bf16.safetensors` | `lightx2v/Qwen-Image-2512-Lightning` @ `4609161` | Apache-2.0 | 0.85 GB | |
| diffusion_models | `split_files/diffusion_models/flux-2-klein-4b.safetensors` | `Comfy-Org/flux2-klein` @ `5b3abca` | Apache-2.0 | 7.75 GB | `black-forest-labs/FLUX.2-klein-4B` (Apache-2.0) |
| text_encoders | `split_files/text_encoders/qwen_3_4b.safetensors` | `Comfy-Org/flux2-klein` @ `5b3abca` | Apache-2.0 | 8.04 GB | `Qwen/Qwen3-4B` (Apache-2.0) |
| vae | `split_files/vae/flux2-vae.safetensors` | `Comfy-Org/flux2-klein` @ `5b3abca` | Apache-2.0 | 0.34 GB | FLUX.2 VAE |
| diffusion_models | `split_files/diffusion_models/wan2.2_ti2v_5B_fp16.safetensors` | `Comfy-Org/Wan_2.2_ComfyUI_Repackaged` @ `5df3a4a` | Apache-2.0 | 10.00 GB | `Wan-AI/Wan2.2-TI2V-5B` (Apache-2.0) |
| text_encoders | `split_files/text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors` | `Comfy-Org/Wan_2.2_ComfyUI_Repackaged` @ `5df3a4a` | Apache-2.0 | 6.74 GB | UMT5-XXL (Apache-2.0) |
| vae | `split_files/vae/wan2.2_vae.safetensors` | `Comfy-Org/Wan_2.2_ComfyUI_Repackaged` @ `5df3a4a` | Apache-2.0 | 1.41 GB | Wan 2.2 VAE |
| upscale_models | `RealESRGAN_x4plus.safetensors` | `Comfy-Org/Real-ESRGAN_repackaged` @ `5fd49b7` | BSD-3-Clause | 0.07 GB | `xinntao/Real-ESRGAN` (BSD-3-Clause) |

Total 82.5 GB. FLUX.1 [dev], FLUX.1 Kontext [dev] and FLUX.2 [dev] are not used: their licence is
non-commercial. The `checkpoints` folder is added to the six requested folders because the compact FLUX.1-schnell
file is a full checkpoint.

**Why these choices.** FLUX.1-schnell: the single 17 GB fp8 file is the most compact permissive FLUX build.
Qwen-Image-2512 (the December 2025 update of Qwen-Image) renders text best; its Lightning LoRA cuts 50 steps to 8.
FLUX.2 [klein] 4B is the permissive model with the best instruction editing that still fits beside the other
services: Qwen-Image-Edit-2511 would also work (Apache-2.0) but needs a second 20 GB transformer and offloading.
Real-ESRGAN x4plus is the common permissive upscaler; popular alternatives such as 4x-UltraSharp are
non-commercial.

## Measurements

NVIDIA L4 (24 GB; 22.6 GB usable), GPU 1 of the development server, 16 vCPU, 60 GB RAM, 2026-12-04.
Each template ran on a freshly started ComfyUI container (`--reserve-vram 8`), through `virelo.media.comfy` (so
wall time includes HTTP, queueing, polling and the download). *Cold* is the first run after start-up and includes
loading the weights from the OS page cache (a cold disk adds its read time); *warm* runs use a new seed.
GPU memory is the peak of the ComfyUI process (`nvidia-smi --query-compute-apps`, 200 ms samples); RAM is the
container's cgroup `memory.peak`. During these runs the speech service (2.8-3.8 GB) and the TEI embedding and
reranking servers (1.4 GB each) were resident on the same GPU.

| Template | Settings | Cold | Warm | GPU memory (peak) | RAM (peak) |
| --- | --- | --- | --- | --- | --- |
| `flux_schnell_t2i` | 1024x1024, 4 steps | 24.9 s | **7.8 s** | 15.1 GB | 20.5 GB |
| `qwen_image_t2i` | 1328x1328, 8 steps (Lightning), partial offload | 63.3 s | **27.9 s** | 15.1 GB | 30.3 GB |
| `flux2_klein_edit` | 1024x1024 input and output, 4 steps | 21.9 s | **7.8 s** | 15.0 GB | 19.5 GB |
| `upscale_realesrgan` | 1024x1024 to 2048x2048 (4x, then 0.5) | 9.1 s | **8.8 s** | 4.5 GB | 2.6 GB |
| `wan22_ti2v_t2v` | 1280x704, 49 frames (2.0 s at 24 fps), 20 steps, H.264 | **163.5 s** | not run | 15.5 GB | 23.6 GB |
| `wan22_ti2v_i2v` | 1280x704, 49 frames, 20 steps, start image | **161.5 s** | not run | 15.0 GB | 20.8 GB |

Whole GPU 1 at the FLUX peak, with everything above resident: **21.6 GB of 22.6 GB**.

Qwen-Image-2512 does fit, with offload: its fp8 transformer is 20.4 GB, so
ComfyUI keeps as much of it on the GPU as the 8 GB reserve allows and streams the rest from system RAM during
each step. That costs time (27.9 s for a warm 8-step 1328x1328 image, text encoding and decoding included) and
needs about 30 GB of host RAM. Not measured: Qwen-Image without the Lightning LoRA (50 steps; expect several
minutes), 5-second (121-frame) Wan clips, and loads from a cold disk.

Every output was checked by eye: the FLUX and Qwen images follow the prompt (Qwen renders the requested sign
text correctly), the klein edit keeps the composition and applies the instruction, and both Wan clips are
coherent 49-frame 1280x704 H.264 files.

## GPU memory plan (GPU 1, 24 GB)

| Resident | GPU memory |
| --- | --- |
| TEI embeddings (`virelo-embed`) | 1.4 GB |
| TEI reranker (`virelo-rerank`) | 1.4 GB |
| Speech service (Kokoro + Whisper fp16) | 2.8 GB idle, 3.8 GB peak (2.1 GB peak with `int8_float16`) |
| ComfyUI, idle | 0.3 GB |
| ComfyUI, one job | up to 15.5 GB (`--reserve-vram 8` caps it; large models are offloaded instead) |

All four stay resident; ComfyUI runs one job at a time (its queue is serial), so the platform should treat
ComfyUI as a single slot. If more services move to GPU 1, raise `COMFYUI_RESERVE_VRAM` accordingly: ComfyUI then
offloads more (slower jobs) instead of running out of memory.

## Run

```sh
services/comfyui/scripts/pull-models.sh            # all models; or: flux qwen klein wan upscale
docker build -t virelo/comfyui:0.47.2 services/comfyui
docker run -d --name comfyui --device nvidia.com/gpu=1 \
  -v /srv/virelo/models:/models:ro --tmpfs /data:size=4g,uid=10001,gid=10001 \
  --network virelo_backend virelo/comfyui:0.47.2
```

Benchmark one template (wall time per run through `virelo.media.comfy`, plus the peak GPU memory of the
ComfyUI process sampled with `nvidia-smi`):

```sh
services/comfyui/scripts/bench.sh comfyui virelo_backend flux_schnell_t2i \
  --param prompt='"a lighthouse at dusk"' --param seed=1 --runs 3
```

## Limitations

- **One job at a time.** Jobs queue inside ComfyUI. Switching between templates swaps models (15-35 s extra on
  the first job after a switch, measured as cold minus warm); group jobs by template when there is a backlog.
- **Host RAM.** Qwen-Image needs about 30 GB of RAM for offloading; the other templates 20-24 GB. Give the
  container a 36 GB limit, or drop the Qwen template on smaller hosts (24 GB is then enough).
- **Video is slow.** About 2.7 minutes per 2-second 720p clip; a 5-second clip will take several times longer.
  Use a long activity timeout (the client default is 30 minutes) and heartbeats (`heartbeat=` callback).
- **Image size: 12.4 GB** (PyTorch, CUDA libraries, ComfyUI frontend and template packages).
- **Ada support.** The official PyTorch 2.15 cu132 wheels ship code for sm_80/86/90/100/120 and run on the L4
  (sm_89) through the sm_86 binaries; fp8 weights are upcast to bf16 per layer ("manual cast"), so fp8 saves
  memory, not compute.
- **Outputs are scratch.** `/data` is meant to be a tmpfs; the client downloads results right after the job, and
  files older than 120 minutes are deleted. Prompts are not embedded in PNGs (`--disable-metadata`).
- **No web UI for users.** The service has no published port and no authentication; expose it only behind the
  admin forward-auth if ever needed.
- **Parameter checks** cover types, ranges and multiples, not every model rule: Wan frame counts should be 4k+1
  (other values are rounded down by the model), and the i2v start image is centre-cropped to the video's aspect
  ratio.
- **Licences of dependencies:** ComfyUI, `comfy-aimdo`, `comfyui-frontend-package` and `comfyui-embedded-docs`
  are GPL-3.0 (`comfy-aimdo`'s licence file also says its author may offer other licences later). They run in
  this separate container and are not linked with Virelo's code.
