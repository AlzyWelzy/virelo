# SPDX-License-Identifier: AGPL-3.0-or-later
# A coding tool from PyPI, with git and pytest for the fixture project, and Virelo's command line (the `sdk`
# build context) for `virelo setup`. Built by clients.sh.
FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates git ripgrep \
 && rm -rf /var/lib/apt/lists/* && mkdir -m 1777 /home/dev
# PACKAGE may name more than one requirement, separated by spaces.
ARG PACKAGE
# hadolint ignore=SC2086
RUN pip install --no-cache-dir --disable-pip-version-check pytest $PACKAGE
COPY --from=sdk . /tmp/sdk
RUN pip install --no-cache-dir --disable-pip-version-check /tmp/sdk && rm -rf /tmp/sdk
ENV HOME=/home/dev
