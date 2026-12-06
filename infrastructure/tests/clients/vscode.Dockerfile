# SPDX-License-Identifier: AGPL-3.0-or-later
# A VS Code extension from Open VSX in a pinned VS Code, driven headless (xvfb) through the extension's own API,
# with git, Python and pytest for the fixture project and Virelo's command line. Built by clients.sh.
# PACKAGE: "<publisher>.<name>@<version> sha256:<checksum of the .vsix> vscode@<VS Code version>".
FROM node:22-bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl git python3 python3-pip \
      python3-pytest ripgrep xvfb xauth libnss3 libgtk-3-0 libxss1 libasound2 libgbm1 libxkbfile1 libsecret-1-0 \
      libdrm2 libxshmfence1 \
 && rm -rf /var/lib/apt/lists/* && mkdir -m 1777 /home/dev \
 && npm install -g --no-fund --no-audit --no-update-notifier @vscode/test-electron@3.1.0
ARG PACKAGE
# hadolint ignore=SC2086
RUN set -e; set -- $PACKAGE; id=${1%@*}; ver=${1##*@}; sum=${2#sha256:}; vscode=${3#vscode@}; \
    node -e 'require("/usr/local/lib/node_modules/@vscode/test-electron").downloadAndUnzipVSCode({version: process.argv[1], cachePath: "/opt/vscode-test"}).then(p => console.log(p))' "$vscode" >/opt/vscode-path; \
    curl -fsSL -o "/opt/$id.vsix" "https://open-vsx.org/api/${id%%.*}/${id#*.}/$ver/file/$id-$ver.vsix"; \
    echo "$sum  /opt/$id.vsix" | sha256sum -c -; \
    code="$(dirname "$(cat /opt/vscode-path)")/bin/code"; \
    "$code" --install-extension "/opt/$id.vsix" --extensions-dir /opt/vscode-ext --user-data-dir /tmp/ud --no-sandbox; \
    rm -rf /tmp/ud "/opt/$id.vsix"; chmod -R a+rwX /opt/vscode-ext
COPY --from=sdk . /tmp/sdk
RUN pip install --no-cache-dir --break-system-packages /tmp/sdk && rm -rf /tmp/sdk
ENV HOME=/home/dev
