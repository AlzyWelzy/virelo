# SPDX-License-Identifier: AGPL-3.0-or-later
# Virelo sandbox dev image: the only image sandboxd will start for code projects.
#
#   docker build -t virelo/sandbox-dev:local services/sandbox-image
#
# It runs under gVisor (runsc) as UID 10001 with a read-only root file system. The only writable places are
# the project (/workspace, a bind mount of the project directory) and size-limited tmpfs mounts (/tmp,
# /home/dev). There is no sudo, no setuid helper that matters (no-new-privileges is set) and no Docker client.

FROM debian:trixie-20261123-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0

ARG DEBIAN_FRONTEND=noninteractive
# Languages and tools for everyday development: Python 3.13 (with pytest, so tests run without internet
# access), Node.js + npm, git, a C/C++ toolchain, ripgrep.
RUN apt-get update -qq \
    && apt-get install -y -qq --no-install-recommends \
        ca-certificates git git-lfs openssh-client \
        python3 python3-venv python3-pip python3-dev python3-pytest \
        nodejs npm \
        build-essential pkg-config make \
        ripgrep fd-find jq less patch file procps psmisc tini \
        curl wget unzip zip xz-utils \
        nano vim-tiny bash-completion locales-all \
    && rm -rf /var/lib/apt/lists/* /var/cache/apt/* /tmp/* \
    && ln -s /usr/bin/fdfind /usr/local/bin/fd \
    && ln -s /usr/bin/python3 /usr/local/bin/python \
    && groupadd -g 10001 dev \
    && useradd -u 10001 -g 10001 -d /home/dev -s /bin/bash -M dev \
    && mkdir -p /workspace /home/dev \
    && chown 10001:10001 /workspace /home/dev \
    && find / -xdev -perm /6000 -type f -exec chmod a-s {} + 2>/dev/null || true

# System-wide git defaults: /workspace is the user's own repository; never prompt for credentials.
COPY gitconfig /etc/gitconfig
COPY bashrc /etc/profile.d/virelo-sandbox.sh
# The code index's parsers (tree-sitter and its grammars, MIT), hash-pinned, in a folder of their own that only
# the code index helper puts on its path: projects' own Python environments do not see them.
COPY repoindex-requirements.txt /tmp/repoindex-requirements.txt
RUN python3 -m pip install --no-cache-dir --no-deps --require-hashes --only-binary=:all: \
        --target /usr/local/lib/virelo/pylib -r /tmp/repoindex-requirements.txt \
    && rm /tmp/repoindex-requirements.txt \
    && find /usr/local/lib/virelo/pylib -name __pycache__ -prune -exec rm -rf {} +
# Helpers that sandboxd and the API run inside the sandbox (read-only, root-owned).
COPY vfs.py dnsfwd.py askpass.sh repoindex.py procs.py /usr/local/lib/virelo/
COPY templates /usr/local/share/virelo/templates
RUN chmod 0755 /usr/local/lib/virelo/askpass.sh \
    && chmod 0644 /usr/local/lib/virelo/vfs.py /usr/local/lib/virelo/dnsfwd.py /usr/local/lib/virelo/repoindex.py \
        /usr/local/lib/virelo/procs.py \
    && python3 -m py_compile /usr/local/lib/virelo/vfs.py /usr/local/lib/virelo/dnsfwd.py \
        /usr/local/lib/virelo/repoindex.py /usr/local/lib/virelo/procs.py \
    && rm -rf /usr/local/lib/virelo/__pycache__ \
    && python3 -I /usr/local/lib/virelo/repoindex.py --help >/dev/null \
    && python3 -I -c "import sys; sys.path.insert(0, '/usr/local/lib/virelo/pylib'); import tree_sitter, tree_sitter_python"

ENV HOME=/home/dev \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_INPUT=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    NPM_CONFIG_UPDATE_NOTIFIER=false \
    NPM_CONFIG_FUND=false \
    NPM_CONFIG_AUDIT=false \
    NEXT_TELEMETRY_DISABLED=1 \
    DO_NOT_TRACK=1 \
    GIT_TERMINAL_PROMPT=0
LABEL org.opencontainers.image.title="virelo-sandbox-dev" \
      org.opencontainers.image.licenses="AGPL-3.0-or-later" \
      virelo.sandbox.image="dev"
WORKDIR /workspace
USER 10001:10001
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["sleep", "infinity"]
