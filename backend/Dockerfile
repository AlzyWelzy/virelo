# SPDX-License-Identifier: AGPL-3.0-or-later
FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT=/opt/venv PATH=/opt/venv/bin:$PATH
# ffmpeg (LGPL/GPL build from Debian) renders videos; fonts-dejavu-core is the default caption/overlay font.
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends aria2 ca-certificates curl \
    ffmpeg fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -g 10001 virelo && useradd -u 10001 -g 10001 -m -d /home/virelo virelo
COPY --from=ghcr.io/astral-sh/uv:0.11.32 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-install-project --no-dev
COPY . .
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev && chown -R virelo:virelo /app
USER 10001:10001
EXPOSE 8000
CMD ["virelo-api"]
