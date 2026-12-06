# SPDX-License-Identifier: AGPL-3.0-or-later
# A throwaway environment for the VS Code integration test (headless, with a virtual display).
FROM node:22-bookworm-slim
RUN apt-get update -q && apt-get install -y -q --no-install-recommends xvfb xauth libnss3 libgtk-3-0 libxss1 \
      libasound2 libgbm1 libxkbfile1 libsecret-1-0 libdrm2 libxshmfence1 ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /ext
