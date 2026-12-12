# SPDX-License-Identifier: AGPL-3.0-or-later
"""sandboxd configuration, read once from the environment.

Every limit here is an upper bound that callers cannot raise: requests may ask for less, never more.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")


def _int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


@dataclass(frozen=True)
class Config:
    # Docker Engine API through the filtering socket proxy (never the socket itself).
    docker_url: str = "http://sandbox-socket-proxy:2375"
    docker_api: str = "1.44"
    runtime: str = "runsc"
    # Container names start with this prefix; the socket proxy only allows container endpoints for it.
    name_prefix: str = "virelo-sbx-"
    # Ownership label value, so two installations (or a test run) on one host never touch each other's sandboxes.
    owner: str = "virelo"
    # Allowlisted images: short name -> exact reference. Nothing else can be started.
    images: dict[str, str] = field(default_factory=lambda: {"dev": "virelo/sandbox-dev:local"})
    default_image: str = "dev"
    # Project directories: where sandboxd sees them, and the same directory on the host (for bind mounts).
    projects_dir: Path = Path("/projects")
    projects_host_dir: str = "/srv/virelo/projects"
    # Internet access goes through the egress proxy only. Each project with access gets its own internal
    # network (a subnet of `net_pool`) shared with nothing but the proxy container, which sandboxd connects to
    # it; the sandbox has no route anywhere else. The proxy reaches public addresses only.
    egress_container: str = "virelo-egress-1"
    proxy_port: int = 3128
    net_pool: str = "10.253.64.0/18"
    net_prefix: int = 28
    uid: int = 10001
    gid: int = 10001
    # Per-sandbox limits
    cpus: float = 2.0
    memory_mb: int = 2048
    pids: int = 512
    tmp_mb: int = 512
    home_mb: int = 256
    disk_mb: int = 5120
    file_mb: int = 1024
    nofile: int = 4096
    # Time limits
    exec_timeout_max_s: int = 1800
    tty_max_s: int = 8 * 3600
    # A sandbox whose only activity is terminals nobody has typed in for this long may be stopped when
    # another project needs a slot (otherwise a few forgotten terminals block everyone's sandboxes).
    tty_idle_s: int = 20 * 60
    # Open preview connections (port relays) per sandbox; a page and its live reload need a handful.
    max_relays: int = 64
    idle_s: int = 30 * 60
    max_lifetime_s: int = 8 * 3600
    max_running: int = 8
    max_output_bytes: int = 1024 * 1024
    git_timeout_s: int = 600
    git_memory_mb: int = 1024
    git_tmp_mb: int = 1024
    reap_interval_s: int = 60
    token: str = ""

    def container_name(self, project_id: str) -> str:
        return f"{self.name_prefix}{project_id}"

    def project_dir(self, project_id: str) -> Path:
        return self.projects_dir / project_id

    def project_host_dir(self, project_id: str) -> str:
        return f"{self.projects_host_dir.rstrip('/')}/{project_id}"


def _pool(value: str, prefix: int) -> str:
    pool = ipaddress.ip_network(value.strip(), strict=True)
    if not isinstance(pool, ipaddress.IPv4Network) or not pool.is_private:
        raise RuntimeError("SANDBOX_NET_POOL must be a private IPv4 network")
    if not pool.prefixlen <= prefix <= 29:
        raise RuntimeError("SANDBOX_NET_PREFIX must be between the pool's prefix length and 29")
    return str(pool)


def _read_token() -> str:
    path = os.environ.get("SANDBOXD_TOKEN_FILE", "")
    if path:
        # Fail closed: a configured but unreadable or empty token file must not silently disable auth.
        try:
            token = Path(path).read_text().strip()
        except OSError as e:
            raise RuntimeError(f"cannot read SANDBOXD_TOKEN_FILE {path}: {e.strerror}") from e
        if len(token) < 16:
            raise RuntimeError("SANDBOXD_TOKEN_FILE must contain a token of at least 16 characters")
        return token
    return os.environ.get("SANDBOXD_TOKEN", "").strip()


@lru_cache
def get_config() -> Config:
    images = json.loads(os.environ.get("SANDBOX_IMAGES", '{"dev": "virelo/sandbox-dev:local"}'))
    if not isinstance(images, dict) or not images:
        raise RuntimeError("SANDBOX_IMAGES must be a non-empty JSON object")
    prefix = os.environ.get("SANDBOX_NAME_PREFIX", "virelo-sbx-")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,30}-", prefix):
        raise RuntimeError("SANDBOX_NAME_PREFIX must be lowercase letters, digits and dashes, ending in '-'")
    return Config(
        docker_url=os.environ.get("DOCKER_URL", "http://sandbox-socket-proxy:2375").rstrip("/"),
        docker_api=os.environ.get("DOCKER_API_VERSION", "1.44"),
        runtime=os.environ.get("SANDBOX_RUNTIME", "runsc"),
        name_prefix=prefix,
        owner=os.environ.get("SANDBOX_OWNER", "virelo"),
        images={str(k): str(v) for k, v in images.items()},
        default_image=os.environ.get("SANDBOX_DEFAULT_IMAGE", "dev"),
        projects_dir=Path(os.environ.get("SANDBOX_PROJECTS_DIR", "/projects")),
        projects_host_dir=os.environ.get("SANDBOX_PROJECTS_HOST_DIR", "/srv/virelo/projects"),
        egress_container=os.environ.get("SANDBOX_EGRESS_CONTAINER", "virelo-egress-1"),
        proxy_port=_int("SANDBOX_PROXY_PORT", 3128),
        net_pool=_pool(os.environ.get("SANDBOX_NET_POOL", "10.253.64.0/18"), _int("SANDBOX_NET_PREFIX", 28)),
        net_prefix=_int("SANDBOX_NET_PREFIX", 28),
        uid=_int("SANDBOX_UID", 10001),
        gid=_int("SANDBOX_GID", 10001),
        cpus=float(os.environ.get("SANDBOX_CPUS", "2")),
        memory_mb=_int("SANDBOX_MEMORY_MB", 2048),
        pids=_int("SANDBOX_PIDS", 512),
        tmp_mb=_int("SANDBOX_TMP_MB", 512),
        home_mb=_int("SANDBOX_HOME_MB", 256),
        disk_mb=_int("SANDBOX_DISK_MB", 5120),
        file_mb=_int("SANDBOX_FILE_MB", 1024),
        nofile=_int("SANDBOX_NOFILE", 4096),
        exec_timeout_max_s=_int("SANDBOX_EXEC_TIMEOUT_MAX_S", 1800),
        tty_max_s=_int("SANDBOX_TTY_MAX_S", 8 * 3600),
        tty_idle_s=_int("SANDBOX_TTY_IDLE_S", 20 * 60),
        max_relays=_int("SANDBOX_MAX_RELAYS", 64),
        idle_s=_int("SANDBOX_IDLE_S", 30 * 60),
        max_lifetime_s=_int("SANDBOX_MAX_LIFETIME_S", 8 * 3600),
        max_running=_int("SANDBOX_MAX_RUNNING", 8),
        max_output_bytes=_int("SANDBOX_MAX_OUTPUT_BYTES", 1024 * 1024),
        git_timeout_s=_int("SANDBOX_GIT_TIMEOUT_S", 600),
        git_memory_mb=_int("SANDBOX_GIT_MEMORY_MB", 1024),
        git_tmp_mb=_int("SANDBOX_GIT_TMP_MB", 1024),
        reap_interval_s=_int("SANDBOX_REAP_INTERVAL_S", 60),
        token=_read_token(),
    )
