# SPDX-License-Identifier: AGPL-3.0-or-later
"""sandboxd API and manager behaviour against the fake Docker client."""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import time

import pytest
from app.main import build_app
from app.manager import Manager, QuotaExceeded, _Capture
from app.spec import PolicyError
from fastapi.testclient import TestClient

from tests.conftest import PID, WID

H = {"Authorization": "Bearer t0ken"}


@pytest.fixture
def client(cfg, docker):
    app = build_app(cfg, docker, reaper=False)
    with TestClient(app) as c:
        yield c


def test_auth_required(client):
    assert client.post(f"/v1/projects/{PID}/sandbox", json={"workspace_id": WID}).status_code == 401
    bad = {"Authorization": "Bearer nope"}
    assert (
        client.post(f"/v1/projects/{PID}/sandbox", json={"workspace_id": WID}, headers=bad).status_code == 401
    )


def test_ensure_creates_locked_down_sandbox(client, docker, cfg):
    r = client.post(f"/v1/projects/{PID}/sandbox", json={"workspace_id": WID}, headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["running"] and r.json()["network"] == "none"
    ((name, spec),) = docker.created
    assert name == f"virelo-sbx-{PID}"
    assert spec["HostConfig"]["Runtime"] == "runsc" and spec["HostConfig"]["NetworkMode"] == "none"
    assert (cfg.projects_dir / PID).is_dir()
    # Idempotent while running with the same settings.
    client.post(f"/v1/projects/{PID}/sandbox", json={"workspace_id": WID}, headers=H)
    assert len(docker.created) == 1
    # Turning the network on recreates the container.
    r = client.post(f"/v1/projects/{PID}/sandbox", json={"workspace_id": WID, "network": True}, headers=H)
    assert r.json()["network"] == "egress" and len(docker.created) == 2
    # So does a sandbox made by an older sandboxd (another spec version), on its next use.
    docker.containers[name]["spec"]["Labels"]["virelo.sandbox.spec"] = "1"
    client.post(f"/v1/projects/{PID}/sandbox", json={"workspace_id": WID, "network": True}, headers=H)
    assert len(docker.created) == 3


@pytest.mark.parametrize(
    "extra",
    [
        {"privileged": True},
        {"binds": ["/var/run/docker.sock:/var/run/docker.sock"]},
        {"mounts": [{"source": "/", "target": "/host"}]},
        {"network_mode": "host"},
        {"runtime": "runc"},
        {"user": "root"},
        {"cap_add": ["SYS_ADMIN"]},
    ],
)
def test_container_settings_cannot_be_passed(client, docker, extra):
    r = client.post(f"/v1/projects/{PID}/sandbox", json={"workspace_id": WID, **extra}, headers=H)
    assert r.status_code == 422
    assert not docker.created


def test_unknown_image_refused(client, docker):
    r = client.post(f"/v1/projects/{PID}/sandbox", json={"workspace_id": WID, "image": "docker"}, headers=H)
    assert r.status_code == 400 and r.json()["code"] == "policy"
    assert not docker.created


def test_bad_project_id(client):
    r = client.post("/v1/projects/..%2F..%2Fetc/sandbox", json={"workspace_id": WID}, headers=H)
    assert r.status_code in (400, 404)


def test_foreign_container_with_same_name_is_not_touched(client, docker):
    docker.containers[f"virelo-sbx-{PID}"] = {
        "spec": {"Labels": {"virelo.sandbox.owner": "someone-else", "virelo.project": PID}},
        "running": True,
        "created": 0,
    }
    r = client.post(f"/v1/projects/{PID}/sandbox", json={"workspace_id": WID}, headers=H)
    assert r.status_code == 400
    assert not docker.removed


def test_workspace_mismatch_refused(client):
    client.post(f"/v1/projects/{PID}/sandbox", json={"workspace_id": WID}, headers=H)
    other = "bbbbbbbb-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    r = client.post(f"/v1/projects/{PID}/sandbox", json={"workspace_id": other}, headers=H)
    assert r.status_code == 400


def test_exec_wraps_timeout_and_passes_stdin(client, docker):
    docker.next_output = [(1, b"hello\n"), (2, b"warn\n")]
    body = {
        "sandbox": {"workspace_id": WID},
        "argv": ["cat"],
        "stdin_b64": base64.b64encode(b"data").decode(),
        "timeout_s": 5,
        "env": {"FOO": "bar"},
        "cwd": "/workspace/src",
    }
    r = client.post(f"/v1/projects/{PID}/exec", json=body, headers=H)
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["stdout"] == "hello\n" and j["stderr"] == "warn\n" and j["exit_code"] == 0
    ex = list(docker.execs.values())[-1]
    assert ex["argv"][:4] == ["timeout", "-k", "5", "5"] and ex["argv"][4:] == ["cat"]
    assert ex["env"] == ["FOO=bar"] and ex["workdir"] == "/workspace/src" and ex["stdin"] is True
    assert bytes(docker.streams[-1].sent) == b"data"


@pytest.mark.parametrize(
    "patch",
    [
        {"cwd": "/etc"},
        {"cwd": "/workspace/../etc"},
        {"env": {"VIRELO_GIT_TOKEN": "x"}},
        {"env": {"BAD NAME": "x"}},
        {"argv": []},
        {"privileged": True},
        {"user": "0"},
    ],
)
def test_exec_refusals(client, patch):
    body = {"sandbox": {"workspace_id": WID}, "argv": ["true"], **patch}
    r = client.post(f"/v1/projects/{PID}/exec", json=body, headers=H)
    assert r.status_code in (400, 422), r.text


def test_timeout_is_capped(client, docker, cfg):
    body = {"sandbox": {"workspace_id": WID}, "argv": ["sleep", "1"], "timeout_s": 86000}
    client.post(f"/v1/projects/{PID}/exec", json=body, headers=H)
    ex = list(docker.execs.values())[-1]
    assert ex["argv"][3] == str(cfg.exec_timeout_max_s)


def test_output_is_capped():
    c = _Capture(1000)
    for _ in range(100):
        c.add(b"x" * 100)
    t = c.text()
    assert "bytes of output omitted" in t and len(t) < 1200 and c.dropped == 100 * 100 - 1000


@pytest.mark.asyncio
async def test_wall_clock_limit_stops_sandbox(cfg, docker):
    mgr = Manager(cfg, docker)
    docker.next_delay = 30
    mgr.grace_s = 0.5
    res = await asyncio.wait_for(mgr.exec(PID, WID, ["sleep", "100"], timeout_s=1), 10)
    assert res.timed_out and res.killed and res.exit_code == 137
    assert f"virelo-sbx-{PID}" in docker.removed


@pytest.mark.asyncio
async def test_disk_quota_blocks_commands(cfg, docker):
    d = cfg.projects_dir / PID
    d.mkdir()
    (d / "big.bin").write_bytes(b"\0" * (2 * 1024 * 1024))
    small = dataclasses.replace(cfg, disk_mb=1)
    mgr = Manager(small, docker)
    with pytest.raises(QuotaExceeded):
        await mgr.exec(PID, WID, ["ls"])
    # Deleting files is still possible.
    res = await mgr.exec(PID, WID, ["rm", "big.bin"], allow_over_quota=True)
    assert res.exit_code == 0


@pytest.mark.asyncio
async def test_max_running_evicts_idle_lru(cfg, docker):
    mgr = Manager(cfg, docker)
    p1, p2, p3 = (f"1111111{i}-2222-4333-8444-555555555555" for i in range(3))
    await mgr.ensure(p1, WID)
    await mgr.ensure(p2, WID)
    mgr.last_used[f"virelo-sbx-{p1}"] = 1.0  # oldest
    await mgr.ensure(p3, WID)
    assert f"virelo-sbx-{p1}" in docker.removed
    # When every sandbox is busy, a new one is refused instead of killing work.
    mgr.active[f"virelo-sbx-{p2}"] = 1
    mgr.active[f"virelo-sbx-{p3}"] = 1
    from app.manager import Busy

    with pytest.raises(Busy):
        await mgr.ensure(p1, WID)


@pytest.mark.asyncio
async def test_reaper(cfg, docker):
    mgr = Manager(cfg, docker)
    await mgr.ensure(PID, WID)
    name = f"virelo-sbx-{PID}"
    assert await mgr.reap_once() == []
    mgr.last_used[name] = time.time() - cfg.idle_s - 10
    mgr.active[name] = 1
    assert await mgr.reap_once() == []  # an open terminal keeps it alive
    mgr.active[name] = 0
    assert await mgr.reap_once() == [name]


@pytest.mark.asyncio
async def test_git_validation(cfg, docker):
    mgr = Manager(cfg, docker)
    for url in (
        "http://github.com/a/b.git",
        "file:///etc",
        "ssh://git@github.com/a/b.git",
        "https://user:pw@github.com/a/b.git",
        "https://localhost/x.git",
        "https://github.com/a b.git",
        "ext::sh -c touch% /tmp/pwned",
    ):
        with pytest.raises(PolicyError):
            await mgr.git("clone", PID, WID, url=url)
    for branch in ("-f", "a..b", "x.lock", "--upload-pack=evil", "a b"):
        with pytest.raises(PolicyError):
            await mgr.git("push", PID, WID, url="https://github.com/a/b.git", branch=branch)
    assert not docker.created


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    ["https://10.0.0.5/a.git", "https://[::1]/a.git", "https://169.254.169.254/x", "https://intranet/x.git"],
)
async def test_git_refuses_internal_literals(cfg, docker, url):
    mgr = Manager(cfg, docker)
    with pytest.raises(PolicyError):
        await mgr.git("clone", PID, WID, url=url)
    assert not docker.created


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [["10.1.2.3"], ["140.82.112.3", "127.0.0.1"], ["::ffff:192.168.1.1"], []])
async def test_git_refuses_hosts_resolving_inside(cfg, docker, answer):
    mgr = Manager(cfg, docker)
    docker.resolve_to = answer
    with pytest.raises(PolicyError):
        await mgr.git("clone", PID, WID, url="https://evil.example/a.git")
    # The git container was started for the lookup and is always removed again.
    assert docker.created and not docker.containers


@pytest.mark.asyncio
async def test_git_pins_resolved_addresses(cfg, docker):
    mgr = Manager(cfg, docker)
    docker.resolve_to = ["140.82.112.3", "2606:50c0:8000::153"]
    res = await mgr.git("clone", PID, WID, url="https://github.com/a/b.git", depth=1)
    assert res.exit_code == 0
    clone = next(e for e in docker.execs.values() if "clone" in e["argv"])
    assert "http.curloptResolve=github.com:443:140.82.112.3,[2606:50c0:8000::153]" in clone["argv"]
    assert "http.followRedirects=false" in clone["argv"]


@pytest.mark.asyncio
async def test_push_keeps_token_out_of_project_and_output(cfg, docker):
    mgr = Manager(cfg, docker)
    docker.next_output = [(1, b"To https://github.com/a/b.git secret-token-123\n")]
    res = await mgr.git(
        "push", PID, WID, url="https://github.com/a/b.git", branch="feature/x", token="secret-token-123"
    )
    assert "secret-token-123" not in res.stdout and "***" in res.stdout
    ((name, spec),) = docker.created
    assert spec["HostConfig"]["Binds"][0].endswith(":/workspace:ro")
    assert spec["HostConfig"]["NetworkMode"] == f"virelo-sbx-net-{PID}"
    steps = [e for e in docker.execs.values() if e["name"] == name]
    # Only the final push step sees the token; the fetch from the project runs without it.
    with_token = [s for s in steps if any("VIRELO_GIT_TOKEN" in v for v in s["env"] or [])]
    assert len(with_token) == 1 and "push" in with_token[0]["argv"]
    assert "core.hooksPath=/dev/null" in with_token[0]["argv"]
    assert name in docker.removed  # the git container is always removed


def test_tty_websocket(client, docker):
    docker.next_output = [(1, b"sandbox$ ")]
    url = f"/v1/projects/{PID}/tty?workspace_id={WID}&cols=80&rows=24"
    with client.websocket_connect(url, headers=H) as ws:
        assert ws.receive_bytes() == b"sandbox$ "
    ex = list(docker.execs.values())[-1]
    assert ex["tty"] and ex["stdin"] and ex["size"] == (24, 80)
    assert "bash" in ex["argv"]


def test_tty_cwd_and_env(client, docker):
    import base64
    import json

    docker.next_output = [(1, b"$ ")]
    env = base64.b64encode(json.dumps({"API_URL": "http://x", "TOKEN": "s3cret"}).encode()).decode()
    url = f"/v1/projects/{PID}/tty?workspace_id={WID}&cwd=/workspace/.git/virelo/worktrees/abc"
    with client.websocket_connect(url, headers={**H, "X-Sandbox-Env": env}) as ws:
        assert ws.receive_bytes() == b"$ "
    ex = list(docker.execs.values())[-1]
    assert ex["workdir"] == "/workspace/.git/virelo/worktrees/abc"
    assert "API_URL=http://x" in ex["env"] and "TOKEN=s3cret" in ex["env"] and "TERM=xterm-256color" in ex["env"]


@pytest.mark.parametrize(
    "cwd, env",
    [
        ("/etc", None),
        ("/workspace/../etc", None),
        ("/workspace", {"PATH": "/tmp"}),
        ("/workspace", "not base64!"),
    ],
)
def test_tty_refuses_bad_cwd_or_env(client, docker, cwd, env):
    import base64
    import json

    headers = dict(H)
    if env is not None:
        headers["X-Sandbox-Env"] = env if isinstance(env, str) else base64.b64encode(json.dumps(env).encode()).decode()
    with client.websocket_connect(f"/v1/projects/{PID}/tty?workspace_id={WID}&cwd={cwd}", headers=headers) as ws:
        msg = json.loads(ws.receive_text())
    assert msg["type"] == "error"


def test_relay_pipes_bytes(client, docker):
    docker.next_output = [(1, b"HTTP/1.1 200 OK\r\n\r\nhi")]
    docker.next_delay = 0.2  # the reply comes after the request was written
    with client.websocket_connect(f"/v1/projects/{PID}/relay?workspace_id={WID}&port=5173", headers=H) as ws:
        ws.send_bytes(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
        assert ws.receive_bytes() == b"HTTP/1.1 200 OK\r\n\r\nhi"
    ex = list(docker.execs.values())[-1]
    assert not ex["tty"] and ex["stdin"]
    assert ex["argv"][-3:] == ["/usr/local/lib/virelo/procs.py", "relay", "5173"] and ex["argv"][0] == "timeout"
    assert docker.streams[-1].sent == b"GET / HTTP/1.1\r\nHost: x\r\n\r\n" and docker.streams[-1].closed
    mgr = client.app.state.manager
    name = mgr.cfg.container_name(PID)
    assert mgr.relays[name] == 0 and mgr.active[name] == 0  # released when the connection closed


def test_relay_reports_nothing_listening(client, docker):
    import json

    docker.next_output = [(2, b"Nothing is listening on port 3000 in the sandbox.\n")]
    with client.websocket_connect(f"/v1/projects/{PID}/relay?workspace_id={WID}&port=3000", headers=H) as ws:
        msg = json.loads(ws.receive_text())
    assert msg == {"type": "error", "message": "Nothing is listening on port 3000 in the sandbox."}


def test_relay_limits(client, docker):
    import json

    from starlette.websockets import WebSocketDisconnect

    mgr = client.app.state.manager
    mgr.relays[mgr.cfg.container_name(PID)] = mgr.cfg.max_relays
    with client.websocket_connect(f"/v1/projects/{PID}/relay?workspace_id={WID}&port=3000", headers=H) as ws:
        assert "preview connections" in json.loads(ws.receive_text())["message"]
    mgr.relays.clear()
    for bad in ("0", "70000", "x"):
        with pytest.raises(WebSocketDisconnect), client.websocket_connect(
            f"/v1/projects/{PID}/relay?workspace_id={WID}&port={bad}", headers=H
        ) as ws:
            ws.receive_bytes()
    with pytest.raises(WebSocketDisconnect), client.websocket_connect(
        f"/v1/projects/{PID}/relay?workspace_id={WID}&port=3000"
    ) as ws:
        ws.receive_bytes()


def test_tty_requires_token(client):
    from starlette.websockets import WebSocketDisconnect

    with (
        pytest.raises(WebSocketDisconnect),
        client.websocket_connect(f"/v1/projects/{PID}/tty?workspace_id={WID}") as ws,
    ):
        ws.receive_bytes()


@pytest.mark.asyncio
async def test_network_sandbox_waits_for_dns_forwarder(cfg, docker):
    mgr = Manager(cfg, docker)
    await mgr.ensure(PID, WID, network=False)
    assert not any("127.0.0.11" in " ".join(e["argv"]) for e in docker.execs.values())
    await mgr.ensure(PID, WID, network=True)
    waits = [e for e in docker.execs.values() if "127.0.0.11" in " ".join(e["argv"])]
    assert len(waits) == 1 and waits[0]["name"] == cfg.container_name(PID)


@pytest.mark.asyncio
async def test_git_waits_for_dns_before_resolving(cfg, docker):
    mgr = Manager(cfg, docker)
    await mgr.git("clone", PID, WID, url="https://github.com/a/b.git", depth=1)
    argvs = [" ".join(e["argv"]) for e in docker.execs.values()]
    wait = next(i for i, a in enumerate(argvs) if "127.0.0.11" in a)
    lookup = next(i for i, a in enumerate(argvs) if "getaddrinfo" in a)
    assert wait < lookup


def test_dns_ready_probe_gives_up():
    import subprocess
    import sys

    from app.manager import _DNS_READY

    # Nothing listens on 127.0.0.11:53 here: with no time budget the probe fails fast.
    r = subprocess.run(
        [sys.executable, "-I", "-c", _DNS_READY, "0"], capture_output=True, timeout=30, check=False
    )
    assert r.returncode == 1


@pytest.mark.asyncio
async def test_exec_restarts_a_sandbox_that_stopped_meanwhile(cfg, docker):
    mgr = Manager(cfg, docker)
    await mgr.ensure(PID, WID)
    docker.exec_conflicts = 1  # e.g. stopped at its memory limit, but still reported as running
    res = await mgr.exec(PID, WID, ["echo", "hi"])
    assert res.exit_code == 0
    assert cfg.container_name(PID) in docker.removed
    assert len(docker.created) == 2  # a fresh sandbox was started for the retry


@pytest.mark.asyncio
async def test_exec_gives_up_after_one_restart(cfg, docker):
    from app.docker import DockerError

    mgr = Manager(cfg, docker)
    docker.exec_conflicts = 2
    with pytest.raises(DockerError):
        await mgr.exec(PID, WID, ["echo", "hi"])


@pytest.mark.asyncio
async def test_exec_restarts_when_the_exec_cannot_start(cfg, docker):
    mgr = Manager(cfg, docker)
    await mgr.ensure(PID, WID)
    docker.start_conflicts = 1
    res = await mgr.exec(PID, WID, ["echo", "hi"])
    assert res.exit_code == 0 and len(docker.created) == 2


@pytest.mark.asyncio
async def test_exec_whose_sandbox_vanished_reports_it(cfg, docker):
    mgr = Manager(cfg, docker)
    await mgr.ensure(PID, WID)
    docker.exec_gone = True
    real_stream = docker.exec_stream

    async def stream_then_stop(exec_id, *, tty):
        s = await real_stream(exec_id, tty=tty)
        docker.containers[cfg.container_name(PID)]["running"] = False  # stopped at its memory limit
        return s

    docker.exec_stream = stream_then_stop
    res = await mgr.exec(PID, WID, ["python3", "big.py"])
    assert res.exit_code == 137 and res.killed == "the sandbox stopped"
    assert cfg.container_name(PID) in docker.removed


# ---------------------------------------------------------------------------- hardening pass


@pytest.mark.parametrize(
    "ctl,want",
    [
        ({"rows": 40, "cols": 120}, (40, 120)),
        ({"rows": -3, "cols": 0}, (5, 10)),
        ({"rows": 10**9, "cols": 10**9}, (500, 1000)),
        ({"rows": "x", "cols": 80}, None),
        ({"rows": [1], "cols": 80}, None),
        ({"rows": float("inf"), "cols": 80}, None),
    ],
)
def test_resize_messages_are_bounded_and_junk_is_ignored(ctl, want):
    from app.main import resize_size

    assert resize_size({"type": "resize", **ctl}) == want


@pytest.mark.asyncio
async def test_forgotten_terminals_do_not_block_every_sandbox(cfg, docker):
    mgr = Manager(cfg, docker)
    p1, p2, p3 = (f"1111111{i}-2222-4333-8444-555555555555" for i in range(3))
    await mgr.ensure(p1, WID)
    await mgr.ensure(p2, WID)
    n1, n2 = f"virelo-sbx-{p1}", f"virelo-sbx-{p2}"
    for n in (n1, n2):  # each has an open terminal
        mgr.active[n] += 1
        mgr.ttys[n] += 1
    mgr.last_used[n1] = time.time() - cfg.tty_idle_s - 60  # nobody typed in this one for a while
    mgr.last_used[n2] = time.time()
    await mgr.ensure(p3, WID)
    assert n1 in docker.removed and n2 not in docker.removed
    # A sandbox running a command (not just a terminal) is never stopped for room.
    mgr.active[n2] += 1
    mgr.last_used[n2] = time.time() - cfg.tty_idle_s - 60
    mgr.active[f"virelo-sbx-{p3}"] = 1
    from app.manager import Busy

    with pytest.raises(Busy):
        await mgr.ensure(p1, WID)


@pytest.mark.asyncio
async def test_a_deleted_project_is_not_recreated_by_a_late_request(cfg, docker):
    from app.spec import PolicyError

    mgr = Manager(cfg, docker)
    await mgr.ensure(PID, WID)
    await mgr.delete_project(PID)
    assert not cfg.project_dir(PID).exists()
    with pytest.raises(PolicyError):
        await mgr.ensure(PID, WID)
    with pytest.raises(PolicyError):
        await mgr.exec(PID, WID, ["ls"])
    assert not cfg.project_dir(PID).exists()


@pytest.mark.asyncio
async def test_status_reports_open_terminals(cfg, docker):
    # The API reconciles its count of a person's open terminals with this number.
    mgr = Manager(cfg, docker)
    await mgr.ensure(PID, WID)
    assert (await mgr.status(PID))["terminals"] == 0
    mgr.ttys[f"virelo-sbx-{PID}"] += 2
    assert (await mgr.status(PID))["terminals"] == 2


# ---------------------------------------------------------------- internet through the egress proxy

PID2 = "22222222-2222-4333-8444-555555555555"


@pytest.mark.asyncio
async def test_network_sandbox_gets_its_own_internal_network_with_the_proxy(cfg, docker):
    mgr = Manager(cfg, docker)
    await mgr.ensure(PID, WID, network=True)
    net = docker.networks[f"virelo-sbx-net-{PID}"]["body"]
    assert net["Internal"] is True and net["Options"]["com.docker.network.bridge.inhibit_ipv4"] == "true"
    assert net["Labels"]["virelo.project"] == PID and net["Labels"]["virelo.sandbox.owner"] == cfg.owner
    subnet = net["IPAM"]["Config"][0]["Subnet"]
    assert subnet.startswith("10.253.") and subnet.endswith("/28")
    proxy_ip = docker.networks[f"virelo-sbx-net-{PID}"]["members"]["virelo-egress-1"]
    spec = docker.containers[cfg.container_name(PID)]["spec"]
    assert spec["HostConfig"]["NetworkMode"] == f"virelo-sbx-net-{PID}"
    assert f"HTTPS_PROXY=http://{proxy_ip}:3128" in spec["Env"] and spec["Cmd"][-1] == proxy_ip
    # a second project gets a different network and subnet
    await mgr.ensure(PID2, WID, network=True)
    other = docker.networks[f"virelo-sbx-net-{PID2}"]["body"]["IPAM"]["Config"][0]["Subnet"]
    assert other != subnet
    # projects without internet access get no network at all
    docker.networks.clear()
    await mgr.ensure(PID, WID, network=False)
    assert docker.networks == {}


@pytest.mark.asyncio
async def test_subnets_in_use_elsewhere_are_skipped(cfg, docker):
    mgr = Manager(cfg, docker)
    docker.foreign_subnets = ["10.253.64.0/18"]  # the whole pool is taken by something else
    with pytest.raises(Exception, match="exhausted"):
        await mgr.ensure(PID, WID, network=True)
    docker.foreign_subnets = ["10.253.64.0/19"]
    await mgr.ensure(PID, WID, network=True)
    subnet = docker.networks[f"virelo-sbx-net-{PID}"]["body"]["IPAM"]["Config"][0]["Subnet"]
    assert subnet.startswith("10.253.") and int(subnet.split(".")[2]) >= 96


@pytest.mark.asyncio
async def test_proxy_is_reconnected_after_it_was_recreated(cfg, docker):
    mgr = Manager(cfg, docker)
    await mgr.ensure(PID, WID, network=True)
    name = f"virelo-sbx-net-{PID}"
    ip = docker.networks[name]["members"].pop("virelo-egress-1")  # `docker compose up` recreated the proxy
    created = len(docker.created)
    await mgr.ensure(PID, WID, network=True)
    assert docker.networks[name]["members"]["virelo-egress-1"] == ip and len(docker.created) == created


@pytest.mark.asyncio
async def test_git_uses_the_project_network(cfg, docker):
    mgr = Manager(cfg, docker)
    await mgr.git("clone", PID, WID, url="https://github.com/a/b.git", depth=1)
    ((_, spec),) = docker.created
    assert spec["HostConfig"]["NetworkMode"] == f"virelo-sbx-net-{PID}"
    assert any(e.startswith("HTTPS_PROXY=") for e in spec["Env"])


@pytest.mark.asyncio
async def test_unused_networks_are_swept_and_deleted_with_the_project(cfg, docker):
    mgr = Manager(cfg, docker)
    await mgr.ensure(PID, WID, network=True)
    await mgr.ensure(PID2, WID, network=True)
    docker.networks["virelo_backend"] = {
        "body": {
            "Name": "virelo_backend",
            "Labels": {},
            "Internal": True,
            "Options": {},
            "IPAM": {},
        },
        "members": {},
    }
    assert await mgr.sweep_networks() == []  # both in use
    await mgr.stop(PID2)
    assert await mgr.sweep_networks() == [f"virelo-sbx-net-{PID2}"]
    assert "virelo_backend" in docker.networks  # never touches networks it does not own
    await mgr.delete_project(PID)
    assert set(docker.networks) == {"virelo_backend"}


@pytest.mark.asyncio
async def test_foreign_network_with_the_project_name_is_refused(cfg, docker):
    mgr = Manager(cfg, docker)
    docker.networks[f"virelo-sbx-net-{PID}"] = {
        "body": {"Name": "x", "Labels": {"virelo.sandbox.owner": "someone-else"}, "Internal": False,
                 "Options": {}, "IPAM": {"Config": [{"Subnet": "10.253.64.0/28"}]}},
        "members": {},
    }  # fmt: skip
    with pytest.raises(PolicyError):
        await mgr.ensure(PID, WID, network=True)
