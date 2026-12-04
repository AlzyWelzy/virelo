# SPDX-License-Identifier: AGPL-3.0-or-later
# Virelo speech service: Kokoro-82M text to speech + Whisper large-v3-turbo (faster-whisper) speech to text.
# CUDA comes from the pinned PyTorch cu126 wheels (cuBLAS, cuDNN 9), which CTranslate2 also uses.
FROM python:3.12.16-slim-trixie

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    VIRTUAL_ENV=/opt/venv PATH=/opt/venv/bin:$PATH \
    UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 UV_PYTHON_DOWNLOADS=never \
    # Models are read from /models only; nothing is fetched at runtime and nothing phones home.
    HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1 DO_NOT_TRACK=1 \
    SPEECH_KOKORO_DIR=/models/hexgrad/Kokoro-82M \
    SPEECH_WHISPER_DIR=/models/mobiuslabsgmbh/faster-whisper-large-v3-turbo

RUN groupadd -g 10001 virelo && useradd -u 10001 -g 10001 -m -d /home/virelo virelo
COPY --from=ghcr.io/astral-sh/uv:0.11.32 /uv /usr/local/bin/uv

COPY requirements.txt /tmp/requirements.txt
# --no-deps: install exactly the locked set, nothing resolved at build time.
RUN --mount=type=cache,target=/root/.cache/uv \
    export UV_HTTP_TIMEOUT=600 UV_HTTP_RETRIES=10 && \
    uv venv /opt/venv && \
    uv pip install --python /opt/venv/bin/python --no-deps --index-strategy unsafe-best-match \
      -r /tmp/requirements.txt && \
    rm /tmp/requirements.txt

# CTranslate2 loads libcublas.so.12 and libcudnn*.so.9 by name: point it at the copies the wheels ship.
ENV LD_LIBRARY_PATH=/opt/venv/lib/python3.12/site-packages/nvidia/cublas/lib:/opt/venv/lib/python3.12/site-packages/nvidia/cudnn/lib:/opt/venv/lib/python3.12/site-packages/nvidia/cuda_runtime/lib

WORKDIR /srv/speech
COPY app ./app
USER 10001:10001
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--timeout-graceful-shutdown", "20"]
