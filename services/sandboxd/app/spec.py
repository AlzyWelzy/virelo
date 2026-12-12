# SPDX-License-Identifier: AGPL-3.0-or-later
"""Container specifications for sandboxes, and the policy check every specification must pass.

sandboxd never forwards a caller's container settings. It builds the Docker `containers/create` body itself
from a project id and a handful of validated options, then runs `validate_spec` on the result before it is
sent. The check is deliberately redundant with the builder: if a future change to the builder (or a bug)
produced a privileged container, a host mount, a missing runtime or a missing limit, creation is refused.
"""

from __future__ import annotations

import ipaddress
import re
import time
import uuid
from dataclasses import dataclass
from typing import Any

from app.config import Config

DNSFWD = "/usr/local/lib/virelo/dnsfwd.py"
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
LABEL = "virelo.sandbox"
# Raised when sandbox_spec changes in a way a running sandbox must pick up: sandboxd recreates sandboxes whose
# label differs on their next use. 2: loopback under gVisor (no NetworkDisabled). 3: internet through the
# egress proxy on the project's own network.
SPEC_VERSION = "3"
WORKSPACE_MOUNT = "/workspace"


class PolicyError(Exception):
    """The specification breaks a sandbox rule. Never retried, never overridden."""


def check_uuid(value: str, what: str = "id") -> str:
    v = str(value).lower()
    if not UUID_RE.fullmatch(v):
        raise PolicyError(f"invalid {what}")
    return str(uuid.UUID(v))


@dataclass(frozen=True)
class SandboxNet:
    """A project's own internal network, and the egress proxy's address on it."""

    name: str
    proxy_ip: str


def net_name(cfg: Config, project_id: str) -> str:
    return f"{cfg.name_prefix}net-{project_id}"


def in_pool(cfg: Config, ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip) in ipaddress.ip_network(cfg.net_pool)
    except ValueError:
        return False


def main_command(cfg: Config, net: SandboxNet | None) -> list[str]:
    """The sandbox's main process: idle, or (with internet access) the in-sandbox DNS forwarder, which asks the
    egress proxy's DNS relay."""
    if net:
        return ["python3", "-I", DNSFWD, "--upstream", net.proxy_ip]
    return ["sleep", "infinity"]


def proxy_env(cfg: Config, net: SandboxNet) -> list[str]:
    """Proxy settings most tools honour (curl, git, pip, npm, yarn, pnpm, bun, cargo, go, Node's fetch)."""
    url = f"http://{net.proxy_ip}:{cfg.proxy_port}"
    no = "localhost,127.0.0.1,::1"
    return [
        f"HTTP_PROXY={url}",
        f"HTTPS_PROXY={url}",
        f"http_proxy={url}",
        f"https_proxy={url}",
        f"NO_PROXY={no}",
        f"no_proxy={no}",
        f"YARN_HTTP_PROXY={url}",
        f"YARN_HTTPS_PROXY={url}",
        "NODE_USE_ENV_PROXY=1",
    ]


def _tmpfs(cfg: Config, tmp_mb: int) -> dict[str, str]:
    return {
        "/tmp": f"rw,nosuid,nodev,size={tmp_mb}m,mode=1777",
        "/home/dev": f"rw,nosuid,nodev,size={cfg.home_mb}m,mode=0700,uid={cfg.uid},gid={cfg.gid}",
    }


def _base(
    cfg: Config,
    *,
    image: str,
    project_id: str,
    workspace_id: str,
    kind: str,
    net: SandboxNet | None,
    read_only_project: bool,
    memory_mb: int,
    tmp_mb: int,
    image_key: str,
) -> dict[str, Any]:
    mem = memory_mb * 1024 * 1024
    file_limit = cfg.file_mb * 1024 * 1024
    return {
        "Image": image,
        "Cmd": main_command(cfg, net),
        "User": f"{cfg.uid}:{cfg.gid}",
        "WorkingDir": WORKSPACE_MOUNT,
        "Hostname": "sandbox",
        "Env": [
            "HOME=/home/dev",
            "LANG=C.UTF-8",
            "TERM=xterm-256color",
            *(proxy_env(cfg, net) if net else []),
        ],
        "AttachStdin": False,
        "AttachStdout": False,
        "AttachStderr": False,
        "Tty": False,
        "OpenStdin": False,
        # No NetworkDisabled: NetworkMode "none" already keeps the sandbox off every network, and under gVisor
        # NetworkDisabled also removes the loopback device, so a dev server could not listen on 127.0.0.1.
        "Labels": {
            LABEL: "1",
            f"{LABEL}.owner": cfg.owner,
            f"{LABEL}.kind": kind,
            f"{LABEL}.network": "egress" if net else "none",
            f"{LABEL}.image": image_key,
            f"{LABEL}.spec": SPEC_VERSION,
            f"{LABEL}.created": str(int(time.time())),
            "virelo.project": project_id,
            "virelo.workspace": workspace_id,
        },
        "HostConfig": {
            "Runtime": cfg.runtime,
            "NetworkMode": net.name if net else "none",
            "Binds": [
                f"{cfg.project_host_dir(project_id)}:{WORKSPACE_MOUNT}:{'ro' if read_only_project else 'rw'}"
            ],
            "ReadonlyRootfs": True,
            "Tmpfs": _tmpfs(cfg, tmp_mb),
            "Privileged": False,
            "CapDrop": ["ALL"],
            "CapAdd": [],
            "SecurityOpt": ["no-new-privileges:true"],
            "NanoCpus": int(cfg.cpus * 1e9),
            "Memory": mem,
            "MemorySwap": mem,
            "PidsLimit": cfg.pids,
            "Ulimits": [
                {"Name": "nofile", "Soft": cfg.nofile, "Hard": cfg.nofile},
                {"Name": "fsize", "Soft": file_limit, "Hard": file_limit},
                {"Name": "core", "Soft": 0, "Hard": 0},
            ],
            "ShmSize": 64 * 1024 * 1024,
            "IpcMode": "private",
            "RestartPolicy": {"Name": "no"},
            "AutoRemove": False,
            "LogConfig": {"Type": "json-file", "Config": {"max-size": "1m", "max-file": "1"}},
            "Init": False,
        },
    }


def sandbox_spec(
    cfg: Config, project_id: str, workspace_id: str, *, net: SandboxNet | None, image_key: str | None = None
) -> dict[str, Any]:
    """The long-lived per-project development sandbox."""
    key = image_key or cfg.default_image
    if key not in cfg.images:
        raise PolicyError(f"image {key!r} is not allowed")
    return _base(
        cfg,
        image=cfg.images[key],
        project_id=check_uuid(project_id, "project id"),
        workspace_id=check_uuid(workspace_id, "workspace id"),
        kind="project",
        net=net,
        read_only_project=False,
        memory_mb=cfg.memory_mb,
        tmp_mb=cfg.tmp_mb,
        image_key=key,
    )


def git_spec(
    cfg: Config, project_id: str, workspace_id: str, *, net: SandboxNet, read_only_project: bool
) -> dict[str, Any]:
    """A short-lived container for clone/push: has internet access (through the proxy), runs no project code."""
    key = cfg.default_image
    return _base(
        cfg,
        image=cfg.images[key],
        project_id=check_uuid(project_id, "project id"),
        workspace_id=check_uuid(workspace_id, "workspace id"),
        kind="git",
        net=net,
        read_only_project=read_only_project,
        memory_mb=cfg.git_memory_mb,
        tmp_mb=cfg.git_tmp_mb,
        image_key=key,
    )


_HOST_NAMESPACES = ("NetworkMode", "PidMode", "IpcMode", "UTSMode", "UsernsMode", "CgroupnsMode")
_FORBIDDEN_HOST_KEYS = (
    "Devices",
    "DeviceRequests",
    "DeviceCgroupRules",
    "Mounts",
    "VolumesFrom",
    "Sysctls",
    "CgroupParent",
    "Links",
    "PortBindings",
    "PublishAllPorts",
    "ExtraHosts",
    "VolumeDriver",
    "OomKillDisable",
)


def validate_spec(cfg: Config, spec: dict[str, Any], project_id: str) -> None:
    """Refuse anything that is not a locked-down gVisor sandbox for exactly this project."""
    pid = check_uuid(project_id, "project id")
    hc = spec.get("HostConfig")
    if not isinstance(hc, dict):
        raise PolicyError("missing HostConfig")
    if spec.get("Image") not in set(cfg.images.values()):
        raise PolicyError("image is not on the allowlist")
    if hc.get("Runtime") != cfg.runtime:
        raise PolicyError(f"runtime must be {cfg.runtime}")
    user = str(spec.get("User") or "")
    uid = user.split(":", 1)[0]
    if not uid.isdigit() or int(uid) == 0:
        raise PolicyError("sandboxes must run as a numeric non-root user")
    if hc.get("Privileged"):
        raise PolicyError("privileged containers are not allowed")
    if hc.get("CapAdd"):
        raise PolicyError("adding capabilities is not allowed")
    if [c.upper() for c in hc.get("CapDrop") or []] != ["ALL"]:
        raise PolicyError("all capabilities must be dropped")
    if not hc.get("ReadonlyRootfs"):
        raise PolicyError("the root file system must be read-only")
    sec = [s.replace("=", ":") for s in hc.get("SecurityOpt") or []]
    if "no-new-privileges:true" not in sec:
        raise PolicyError("no-new-privileges is required")
    if any("unconfined" in s or s.startswith(("seccomp", "apparmor", "label:disable")) for s in sec):
        raise PolicyError("security profiles cannot be relaxed")
    for key in _HOST_NAMESPACES:
        v = str(hc.get(key) or "")
        if v == "host" or v.startswith("container:"):
            raise PolicyError(f"{key} cannot share a host or container namespace")
    mode = hc.get("NetworkMode")
    net: SandboxNet | None = None
    if mode != "none":
        cmd = spec.get("Cmd") or [""]
        if mode != net_name(cfg, pid) or not in_pool(cfg, str(cmd[-1])):
            raise PolicyError("network must be 'none' or the project's own network")
        net = SandboxNet(str(mode), str(cmd[-1]))
    for key in _FORBIDDEN_HOST_KEYS:
        if hc.get(key):
            raise PolicyError(f"{key} is not allowed")
    binds = hc.get("Binds") or []
    if len(binds) != 1:
        raise PolicyError("exactly one bind mount (the project) is allowed")
    parts = binds[0].split(":")
    if len(parts) != 3 or parts[1] != WORKSPACE_MOUNT or parts[2] not in ("rw", "ro"):
        raise PolicyError("the project must be mounted at /workspace")
    if parts[0] != cfg.project_host_dir(pid):
        raise PolicyError("only the project's own directory can be mounted")
    for target in hc.get("Tmpfs") or {}:
        if target not in ("/tmp", "/home/dev"):
            raise PolicyError("unexpected tmpfs mount")
    if spec.get("Volumes"):
        raise PolicyError("anonymous volumes are not allowed")
    mem = int(hc.get("Memory") or 0)
    if mem <= 0 or mem > max(cfg.memory_mb, cfg.git_memory_mb) * 1024 * 1024:
        raise PolicyError("a memory limit within the configured maximum is required")
    if int(hc.get("MemorySwap") or 0) != mem:
        raise PolicyError("swap must not exceed the memory limit")
    if not 0 < int(hc.get("NanoCpus") or 0) <= int(cfg.cpus * 1e9):
        raise PolicyError("a CPU limit within the configured maximum is required")
    if not 0 < int(hc.get("PidsLimit") or 0) <= cfg.pids:
        raise PolicyError("a process limit within the configured maximum is required")
    if spec.get("Cmd") != main_command(cfg, net) or spec.get("Entrypoint"):
        raise PolicyError("unexpected main process")
    labels = spec.get("Labels") or {}
    if labels.get("virelo.project") != pid or labels.get(f"{LABEL}.owner") != cfg.owner:
        raise PolicyError("ownership labels are missing")
