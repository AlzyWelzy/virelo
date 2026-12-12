# SPDX-License-Identifier: AGPL-3.0-or-later
"""The container policy: every built spec passes, and every relaxation of it is refused."""

from __future__ import annotations

import copy

import pytest
from app.spec import PolicyError, SandboxNet, git_spec, net_name, sandbox_spec, validate_spec

from tests.conftest import PID, WID

NET = SandboxNet(f"virelo-sbx-net-{PID}", "10.253.64.2")


def test_built_specs_pass(cfg):
    for net in (None, NET):
        s = sandbox_spec(cfg, PID, WID, net=net)
        validate_spec(cfg, s, PID)
        hc = s["HostConfig"]
        assert hc["Runtime"] == "runsc"
        assert hc["NetworkMode"] == (NET.name if net else "none")
        assert hc["Binds"] == [f"/srv/virelo/projects/{PID}:/workspace:rw"]
        assert hc["ReadonlyRootfs"] and hc["CapDrop"] == ["ALL"] and not hc["Privileged"]
        assert s["User"] == "10001:10001"
        # NetworkMode alone keeps it off the network; NetworkDisabled would also take away loopback under gVisor.
        assert "NetworkDisabled" not in s and s["Labels"]["virelo.sandbox.spec"]
    assert sandbox_spec(cfg, PID, WID, net=None)["Cmd"] == ["sleep", "infinity"]
    networked = sandbox_spec(cfg, PID, WID, net=NET)
    assert networked["Cmd"][-2:] == ["--upstream", "10.253.64.2"]  # DNS through the proxy's relay
    assert "HTTPS_PROXY=http://10.253.64.2:3128" in networked["Env"]
    assert "NO_PROXY=localhost,127.0.0.1,::1" in networked["Env"]
    assert not any("PROXY" in e for e in sandbox_spec(cfg, PID, WID, net=None)["Env"])
    g = git_spec(cfg, PID, WID, net=NET, read_only_project=True)
    validate_spec(cfg, g, PID)
    assert g["HostConfig"]["Binds"][0].endswith(":ro") and g["HostConfig"]["NetworkMode"] == NET.name
    assert net_name(cfg, PID) == NET.name


OTHER_NET = "virelo-sbx-net-99999999-2222-4333-8444-555555555555"
NET_MUTATIONS = [
    ("old shared egress network", lambda s: s["HostConfig"].update(NetworkMode="virelo_egress")),
    ("another project's network", lambda s: s["HostConfig"].update(NetworkMode=OTHER_NET)),
    ("backend network", lambda s: s["HostConfig"].update(NetworkMode="virelo_backend")),
    ("dns outside the pool", lambda s: s.update(Cmd=[*s["Cmd"][:-1], "9.9.9.9"])),
    ("no dns forwarder", lambda s: s.update(Cmd=["sleep", "infinity"])),
]


@pytest.mark.parametrize(("what", "mutate"), NET_MUTATIONS, ids=[m[0] for m in NET_MUTATIONS])
def test_network_relaxations_are_refused(cfg, what, mutate):
    s = copy.deepcopy(sandbox_spec(cfg, PID, WID, net=NET))
    mutate(s)
    with pytest.raises(PolicyError):
        validate_spec(cfg, s, PID)


MUTATIONS = [
    ("privileged", lambda s: s["HostConfig"].update(Privileged=True)),
    ("cap add", lambda s: s["HostConfig"].update(CapAdd=["SYS_ADMIN"])),
    ("caps kept", lambda s: s["HostConfig"].update(CapDrop=[])),
    ("runc runtime", lambda s: s["HostConfig"].update(Runtime="runc")),
    ("no runtime", lambda s: s["HostConfig"].pop("Runtime")),
    ("root user", lambda s: s.update(User="0:0")),
    ("named root", lambda s: s.update(User="root")),
    ("no user", lambda s: s.update(User="")),
    ("writable root", lambda s: s["HostConfig"].update(ReadonlyRootfs=False)),
    ("docker socket", lambda s: s["HostConfig"]["Binds"].append("/var/run/docker.sock:/var/run/docker.sock")),
    ("host root", lambda s: s["HostConfig"].update(Binds=["/:/workspace:rw"])),
    (
        "other project",
        lambda s: s["HostConfig"].update(
            Binds=["/srv/virelo/projects/99999999-2222-4333-8444-555555555555:/workspace:rw"]
        ),
    ),
    ("traversal", lambda s: s["HostConfig"].update(Binds=[f"/srv/virelo/projects/{PID}/..:/workspace:rw"])),
    (
        "mounts api",
        lambda s: s["HostConfig"].update(
            Mounts=[{"Type": "bind", "Source": "/var/run/docker.sock", "Target": "/s"}]
        ),
    ),
    ("devices", lambda s: s["HostConfig"].update(Devices=[{"PathOnHost": "/dev/kvm"}])),
    ("gpus", lambda s: s["HostConfig"].update(DeviceRequests=[{"Count": -1}])),
    ("host network", lambda s: s["HostConfig"].update(NetworkMode="host")),
    ("backend network", lambda s: s["HostConfig"].update(NetworkMode="virelo_backend")),
    ("join container", lambda s: s["HostConfig"].update(NetworkMode="container:virelo-postgres-1")),
    ("host pid", lambda s: s["HostConfig"].update(PidMode="host")),
    ("host ipc", lambda s: s["HostConfig"].update(IpcMode="host")),
    ("host userns", lambda s: s["HostConfig"].update(UsernsMode="host")),
    ("seccomp off", lambda s: s["HostConfig"]["SecurityOpt"].append("seccomp=unconfined")),
    ("apparmor off", lambda s: s["HostConfig"]["SecurityOpt"].append("apparmor=unconfined")),
    ("no nnp", lambda s: s["HostConfig"].update(SecurityOpt=[])),
    ("no memory limit", lambda s: s["HostConfig"].update(Memory=0)),
    ("huge memory", lambda s: s["HostConfig"].update(Memory=1 << 40, MemorySwap=1 << 40)),
    ("swap", lambda s: s["HostConfig"].update(MemorySwap=-1)),
    ("no cpu limit", lambda s: s["HostConfig"].update(NanoCpus=0)),
    ("no pids limit", lambda s: s["HostConfig"].update(PidsLimit=0)),
    ("unlimited pids", lambda s: s["HostConfig"].update(PidsLimit=-1)),
    ("sysctls", lambda s: s["HostConfig"].update(Sysctls={"net.ipv4.ip_forward": "1"})),
    ("ports", lambda s: s["HostConfig"].update(PortBindings={"22/tcp": [{"HostPort": "2222"}]})),
    ("image", lambda s: s.update(Image="docker:dind")),
    ("volumes from", lambda s: s["HostConfig"].update(VolumesFrom=["virelo-api-1"])),
    ("extra tmpfs", lambda s: s["HostConfig"]["Tmpfs"].update({"/etc": "rw"})),
    ("command", lambda s: s.update(Cmd=["bash", "-c", "evil"])),
    ("entrypoint", lambda s: s.update(Entrypoint=["/bin/sh"])),
    ("labels", lambda s: s["Labels"].update({"virelo.project": "x"})),
]


@pytest.mark.parametrize(("what", "mutate"), MUTATIONS, ids=[m[0] for m in MUTATIONS])
def test_relaxations_are_refused(cfg, what, mutate):
    s = copy.deepcopy(sandbox_spec(cfg, PID, WID, net=None))
    mutate(s)
    with pytest.raises(PolicyError):
        validate_spec(cfg, s, PID)


def test_bad_ids_and_images(cfg):
    with pytest.raises(PolicyError):
        sandbox_spec(cfg, "../../etc", WID, net=None)
    with pytest.raises(PolicyError):
        sandbox_spec(cfg, PID, WID, net=None, image_key="docker")
