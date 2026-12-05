# SPDX-License-Identifier: AGPL-3.0-or-later
# ComfyUI (GPL-3.0, upstream https://github.com/Comfy-Org/ComfyUI) built from a pinned release tarball, run
# headless as a separate service. Virelo talks to it over HTTP only. PyTorch 2.15 / CUDA 13.2 runs on
# Ada (sm_89, L4) and newer.
FROM pytorch/pytorch:2.15.0-cuda13.2-cudnn9-runtime

ARG COMFYUI_VERSION=0.47.2
ARG COMFYUI_SHA256=4de0e55ecf058e4a6df4670aadbcc50ea37bbeb620663973058053883d39f6a5

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    # No telemetry, no model or frontend downloads at runtime.
    HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1 DO_NOT_TRACK=1 \
    COMFYUI_DISABLE_PRODUCT_TIPS=1 \
    HOME=/data/user

# Fetch the release tarball and check it against the pinned hash.
RUN python - <<PY
import hashlib, tarfile, urllib.request, io, os
url = "https://github.com/Comfy-Org/ComfyUI/archive/refs/tags/v${COMFYUI_VERSION}.tar.gz"
data = urllib.request.urlopen(url, timeout=300).read()
digest = hashlib.sha256(data).hexdigest()
assert digest == "${COMFYUI_SHA256}", f"ComfyUI tarball hash mismatch: {digest}"
with tarfile.open(fileobj=io.BytesIO(data)) as t:
    t.extractall("/opt", filter="data")
os.rename("/opt/ComfyUI-${COMFYUI_VERSION}", "/opt/comfyui")
PY

# Exact versions of ComfyUI's requirements (requirements.lock, generated in this base image).
# --no-deps: nothing is resolved at build time; torch comes from the base image and is not replaced.
# The base image keeps its Python packages in /usr/local/lib/python3.12/dist-packages (Ubuntu's system
# Python); installing next to them needs pip's PEP 668 override.
COPY requirements.lock /tmp/requirements.lock
RUN PIP_BREAK_SYSTEM_PACKAGES=1 pip install --no-deps -r /tmp/requirements.lock && rm /tmp/requirements.lock \
    && python -c "import torch, torchvision; print('torch', torch.__version__, 'cuda', torch.version.cuda)"

RUN groupadd -g 10001 virelo && useradd -u 10001 -g 10001 -M -d /data/user virelo \
    && mkdir -p /data/input /data/output /data/temp /data/user /opt/virelo \
    && rm -rf /opt/comfyui/models /opt/comfyui/input /opt/comfyui/output /opt/comfyui/custom_nodes/* \
    && mkdir -p /opt/comfyui/models /opt/comfyui/input /opt/comfyui/output /opt/comfyui/custom_nodes \
    && chown -R 10001:10001 /data /opt/comfyui/models /opt/comfyui/input /opt/comfyui/output
COPY extra_model_paths.yaml entrypoint.sh idle_free.py /opt/virelo/

WORKDIR /opt/comfyui
USER 10001:10001
EXPOSE 8188
VOLUME ["/data"]
ENTRYPOINT ["/opt/virelo/entrypoint.sh"]
