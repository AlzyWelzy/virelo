# SPDX-License-Identifier: AGPL-3.0-or-later
# A coding tool from npm, with git, Python and pytest for the fixture project, and Virelo's command line (the
# `sdk` build context) for `virelo setup`. Built by clients.sh.
FROM node:22-bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates git python3 python3-pip \
      python3-pytest ripgrep \
 && rm -rf /var/lib/apt/lists/* && mkdir -m 1777 /home/dev
ARG PACKAGE
RUN npm install -g --no-fund --no-audit --no-update-notifier "$PACKAGE"
COPY --from=sdk . /tmp/sdk
RUN pip install --no-cache-dir --break-system-packages /tmp/sdk && rm -rf /tmp/sdk
ENV HOME=/home/dev
