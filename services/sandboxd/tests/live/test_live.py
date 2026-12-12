# SPDX-License-Identifier: AGPL-3.0-or-later
"""Live tests: a real sandboxd, a real filtering socket proxy, Docker and gVisor (runsc).

Run from a container attached to sandboxd's network (and, for the proxy checks, the proxy's network):

    SANDBOXD_URL=http://sandboxd:8000 SANDBOXD_TOKEN=... PROXY_URL=http://proxy:2375 \
    SANDBOX_PREFIX=vdev-coding-sbx- python -m pytest -q tests/live

See docs/CODING.md ("Testing sandboxd on a host") and tests/live/run-on-host.sh for the throwaway setup these tests expect: a small disk
quota (SANDBOX_DISK_MB=128), a small per-file limit (SANDBOX_FILE_MB=64), 1 CPU, 512 MB memory, 128 processes.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid

import httpx
import pytest

URL = os.environ.get("SANDBOXD_URL", "")
TOKEN = os.environ.get("SANDBOXD_TOKEN", "")
PROXY = os.environ.get("PROXY_URL", "")
PREFIX = os.environ.get("SANDBOX_PREFIX", "vdev-coding-sbx-")
NETWORK = os.environ.get("NETWORK_TESTS", "1") == "1"
WS = str(uuid.uuid4())

pytestmark = pytest.mark.skipif(not URL, reason="SANDBOXD_URL not set (live tests run on a Docker host)")

PROJECTS: list[str] = []


def api() -> httpx.Client:
    return httpx.Client(base_url=URL, timeout=300, headers={"Authorization": f"Bearer {TOKEN}"})


def new_project() -> str:
    pid = str(uuid.uuid4())
    PROJECTS.append(pid)
    return pid


def run(pid: str, cmd: str, *, network: bool = False, timeout: int = 60, **kw) -> dict:
    body = {
        "sandbox": {"workspace_id": WS, "network": network},
        "argv": ["bash", "-c", cmd],
        "timeout_s": timeout,
    }
    body.update(kw)
    with api() as c:
        r = c.post(f"/v1/projects/{pid}/exec", json=body)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture(scope="session", autouse=True)
def cleanup():
    yield
    with api() as c:
        for pid in PROJECTS:
            c.delete(f"/v1/projects/{pid}")


# ---------------------------------------------------------------------------- isolation


def test_runs_under_gvisor_as_non_root_with_read_only_root():
    pid = new_project()
    r = run(
        pid,
        "id -u; id -g; uname -r; touch /etc/x 2>&1; touch /var/tmp/x 2>&1; "
        "touch /workspace/ok && echo wrote-workspace; echo tmp > /tmp/t && echo wrote-tmp",
    )
    out = r["stdout"]
    lines = out.splitlines()
    assert lines[0] == "10001" and lines[1] == "10001", out
    assert "gvisor" in out.lower(), out  # gVisor reports its own kernel version
    assert (
        "Read-only file system" in out
    )  # /var/tmp is world-writable in the image, but the root is read-only
    assert "wrote-workspace" in out and "wrote-tmp" in out
    if PROXY:
        with httpx.Client(base_url=PROXY, timeout=30) as p:
            info = p.get(f"/v1.44/containers/{PREFIX}{pid}/json").json()
        hc = info["HostConfig"]
        assert hc["Runtime"] == "runsc" and hc["ReadonlyRootfs"] and not hc["Privileged"]
        assert hc["NetworkMode"] == "none" and hc["CapDrop"] == ["ALL"]


def test_no_privilege_escalation_paths():
    pid = new_project()
    r = run(
        pid,
        "ls -l /var/run/docker.sock /run/docker.sock 2>&1; "
        "mount -t tmpfs none /tmp/m 2>&1; "
        "command -v sudo su 2>&1; "
        "find / -xdev -perm /6000 -type f 2>/dev/null | head; "
        "cat /proc/self/status | grep -E '^(CapEff|CapPrm|NoNewPrivs)'; "
        "unshare -U true 2>&1; echo done",
    )
    out = r["stdout"]
    assert "No such file" in out and "docker.sock" in out
    assert "mount" in out.lower() and (
        "not permitted" in out or "only root" in out or "denied" in out.lower()
    )
    assert "CapEff:\t0000000000000000" in out and "NoNewPrivs:\t1" in out
    assert "/usr/bin/sudo" not in out


def test_no_network_by_default():
    pid = new_project()
    r = run(
        pid,
        "cat /proc/net/dev | tail -n +3 | awk -F: '{print $1}'; "
        "python3 - <<'EOF'\n"
        "import socket\n"
        "for target in [('1.1.1.1', 53), ('github.com', 443), ('postgres', 5432), ('172.17.0.1', 22)]:\n"
        "    try:\n"
        "        socket.create_connection(target, 3); print('CONNECTED', target)\n"
        "    except Exception as e:\n"
        "        print('blocked', target, type(e).__name__)\n"
        "EOF",
    )
    out = r["stdout"]
    assert "CONNECTED" not in out, out
    ifaces = [x.strip() for x in out.splitlines() if x.strip() and not x.startswith("blocked")]
    assert ifaces in ([], ["lo"]), out  # no network interface but (at most) loopback


def test_sandboxes_cannot_see_each_other():
    a, b = new_project(), new_project()
    run(b, "echo top-secret > /workspace/secret.txt; (sleep 300 &) ; echo started")
    listing = run(a, "ls -A /workspace")["stdout"]
    assert "secret.txt" not in listing
    procs = run(a, "ps -eo args")["stdout"]
    assert "sleep 300" not in procs
    # Only a handful of processes exist in A's process namespace (tini, the main process, this command).
    assert len(procs.strip().splitlines()) < 8, procs
    found = run(
        a, "grep -rlI top-secret /workspace /tmp /home /etc /var /usr 2>/dev/null | head -5; echo end"
    )["stdout"]
    assert found.strip() == "end", found


@pytest.mark.skipif(not NETWORK, reason="network tests disabled")
def test_egress_sandboxes_cannot_reach_each_other():
    a, b = new_project(), new_project()
    srv = run(b, "nohup python3 -m http.server 8000 >/dev/null 2>&1 & sleep 1; hostname -i", network=True)
    ip_b = srv["stdout"].split()[-1]
    r = run(
        a,
        f"python3 -c \"import socket;socket.create_connection(('{ip_b}',8000),3);print('CONNECTED')\" 2>&1 | tail -1;"
        " python3 -c \"import urllib.request;print(urllib.request.urlopen('https://github.com',timeout=15).status)\"",
        network=True,
    )
    assert "CONNECTED" not in r["stdout"], r
    assert "200" in r["stdout"], r  # but the internet is reachable when the project allows it


INTERNET_PROBE = r"""
import os, socket, urllib.request
proxy = os.environ["HTTPS_PROXY"]
print("PROXY", proxy)
phost, pport = proxy.split("//")[1].rsplit(":", 1)
for target in [("1.1.1.1", 443), ("140.82.112.3", 443), ("9.9.9.9", 53)]:
    try:
        socket.create_connection(target, 3)
        print("DIRECT-CONNECTED", target)
    except OSError as e:
        print("direct blocked", target, type(e).__name__)
print("HTTPS", urllib.request.urlopen("https://github.com", timeout=30).status)
print("HTTP", urllib.request.urlopen("http://example.com/", timeout=30).status)
print("DNS", socket.gethostbyname("github.com"))
for name in ("postgres", "api", "egress", "{prefix}sandboxd", "{prefix}egressproxy"):
    try:
        print("RESOLVED", name, socket.gethostbyname(name))
    except OSError:
        print("unresolved", name)
for url in ("https://192.168.1.1/", "https://10.0.0.1/", "http://169.254.169.254/latest/meta-data/",
            "http://172.17.0.1/", "https://127.0.0.1/"):
    try:
        urllib.request.urlopen(url, timeout=15)
        print("REACHED", url)
    except Exception as e:
        print("refused", url, str(e)[:60])
s = socket.create_connection((phost, int(pport)), 5)
s.sendall(b"CONNECT smtp.gmail.com:25 HTTP/1.1\r\n\r\n")
print("SMTP", s.recv(100).split(b"\r\n")[0].decode())
"""


@pytest.mark.skipif(not NETWORK, reason="network tests disabled")
def test_internet_only_through_the_egress_proxy():
    pid = new_project()
    probe = INTERNET_PROBE.replace("{prefix}", PREFIX.removesuffix("sbx-"))  # the harness's container names
    r = run(pid, f"python3 - <<'EOF'\n{probe}\nEOF", network=True, timeout=240)
    out = r["stdout"] + r["stderr"]
    assert "PROXY http://10.253." in out, out  # the proxy on the project's own network
    assert "DIRECT-CONNECTED" not in out, out  # no route out except the proxy
    assert "HTTPS 200" in out and "HTTP 200" in out and "DNS " in out, out
    assert "RESOLVED" not in out, out  # sandbox DNS never answers with the stack's container names
    refused = [line for line in out.splitlines() if line.startswith("refused ")]
    assert "REACHED" not in out and len(refused) == 5, out  # private, metadata, host, loopback
    assert "SMTP HTTP/1.1 403" in out, out


# ---------------------------------------------------------------------------- limits


def test_memory_limit():
    pid = new_project()
    r = run(
        pid,
        'python3 -c "b=[]\nwhile True: b.append(bytearray(64*1024*1024))" 2>&1; echo exit=$?',
        timeout=120,
    )
    out = r["stdout"] + r["stderr"]
    # Refused an allocation (MemoryError), killed (137), or the whole sandbox was stopped at its memory limit:
    # in every case the command cannot take more than its limit from the host.
    assert "exit=137" in out or "MemoryError" in out or r["killed"], r
    # The next command gets a fresh, working sandbox.
    assert run(pid, "echo alive")["stdout"].strip() == "alive"


def test_process_limit():
    pid = new_project()
    r = run(
        pid,
        "python3 - <<'EOF'\n"
        "import subprocess\n"
        "procs=[]\n"
        "try:\n"
        "    for i in range(2000):\n"
        "        procs.append(subprocess.Popen(['sleep','30']))\n"
        "except Exception as e:\n"
        "    print('LIMITED at', len(procs), type(e).__name__)\n"
        "else:\n"
        "    print('UNLIMITED', len(procs))\n"
        "for p in procs: p.kill()\n"
        "EOF",
        timeout=120,
    )
    out = r["stdout"]
    assert "LIMITED" in out, out
    assert int(out.split("LIMITED at")[1].split()[0]) <= 256


def test_cpu_limit():
    pid = new_project()
    script = (
        "import multiprocessing as mp, time\n"
        "def spin(q):\n"
        "    n=0; end=time.time()+3\n"
        "    while time.time()<end: n+=1\n"
        "    q.put(n)\n"
        "def total(k):\n"
        "    q=mp.Queue(); ps=[mp.Process(target=spin,args=(q,)) for _ in range(k)]\n"
        "    [p.start() for p in ps]; [p.join() for p in ps]\n"
        "    return sum(q.get() for _ in range(k))\n"
        "one=total(1); four=total(4)\n"
        "print('RATIO', round(four/one,2))\n"
    )
    r = run(pid, "python3 - <<'EOF'\n" + script + "EOF", timeout=120)
    ratio = float(r["stdout"].split("RATIO")[1])
    # The live test instance allows 1 CPU: four busy processes together get about one core.
    assert ratio < 1.6, r


def test_wall_clock_timeout():
    pid = new_project()
    t = time.time()
    r = run(pid, "sleep 60", timeout=2)
    assert r["timed_out"] and r["exit_code"] in (124, 137)
    assert time.time() - t < 30


def test_output_is_capped():
    pid = new_project()
    r = run(pid, "head -c 5000000 /dev/zero | tr '\\0' x", max_output=4096)
    assert r["truncated"] and len(r["stdout"]) < 6000


def test_file_size_and_disk_quota():
    pid = new_project()
    r = run(
        pid,
        "dd if=/dev/zero of=/workspace/huge bs=1M count=100 2>/dev/null; stat -c %s /workspace/huge",
        timeout=120,
    )
    # The per-file limit (64 MB in the test setup) stops the writer (SIGXFSZ) at exactly the limit.
    assert int(r["stdout"].split()[-1]) == 64 * 1024 * 1024, r
    run(
        pid,
        "for i in 1 2 3; do dd if=/dev/urandom of=/workspace/f$i bs=1M count=50 2>/dev/null; done; du -sh .",
        timeout=120,
    )
    time.sleep(16)  # usage is cached for 15 s
    with api() as c:
        body = {"sandbox": {"workspace_id": WS}, "argv": ["true"]}
        r = c.post(f"/v1/projects/{pid}/exec", json=body)
        assert r.status_code == 507, r.text
        u = c.get(f"/v1/projects/{pid}/usage").json()
        assert u["bytes"] > u["quota_bytes"]
        # Cleaning up is still allowed.
        body = {
            "sandbox": {"workspace_id": WS},
            "argv": ["rm", "-f", "f1", "f2", "f3", "huge"],
            "allow_over_quota": True,
        }
        assert c.post(f"/v1/projects/{pid}/exec", json=body).json()["exit_code"] == 0


def test_tmp_is_size_limited():
    pid = new_project()
    r = run(
        pid,
        "for i in 1 2 3 4 5; do dd if=/dev/zero of=/tmp/f$i bs=1M count=20 2>&1 | grep -o 'No space left'; "
        "done; du -sm /tmp | cut -f1",
        timeout=120,
    )
    assert "No space left" in r["stdout"], r
    assert int(r["stdout"].split()[-1]) <= 64, r  # SANDBOX_TMP_MB=64 in the test setup


# ---------------------------------------------------------------------------- refusals


@pytest.mark.parametrize(
    "body",
    [
        {"workspace_id": WS, "binds": ["/var/run/docker.sock:/var/run/docker.sock"]},
        {"workspace_id": WS, "privileged": True},
        {"workspace_id": WS, "network_mode": "host"},
        {"workspace_id": WS, "image": "docker"},
        {"workspace_id": WS, "image": "alpine"},
    ],
)
def test_sandboxd_refuses_escape_settings(body):
    with api() as c:
        r = c.post(f"/v1/projects/{uuid.uuid4()}/sandbox", json=body)
    assert r.status_code in (400, 422), r.text


def test_sandboxd_requires_token():
    with httpx.Client(base_url=URL, timeout=30) as c:
        assert c.post(f"/v1/projects/{uuid.uuid4()}/sandbox", json={"workspace_id": WS}).status_code == 401


@pytest.mark.skipif(not PROXY, reason="PROXY_URL not set")
def test_socket_proxy_only_allows_sandbox_endpoints():
    with httpx.Client(base_url=PROXY, timeout=30) as p:
        assert p.get("/v1.44/images/json").status_code == 403
        assert p.get("/v1.44/info").status_code == 403
        assert p.get("/v1.44/containers/virelo-postgres-1/json").status_code == 403
        assert p.post("/v1.44/containers/virelo-postgres-1/exec", json={"Cmd": ["id"]}).status_code == 403
        assert p.post("/v1.44/containers/virelo-api-1/archive").status_code == 403
        # network endpoints only for the sandboxes' own project networks
        assert p.get("/v1.44/networks/virelo_backend").status_code == 403
        assert p.post("/v1.44/networks/virelo_backend/connect", json={"Container": "x"}).status_code == 403
        assert p.delete("/v1.44/networks/virelo_backend").status_code == 403
        assert p.post("/v1.44/volumes/create", json={}).status_code == 403
        # Creating a container that mounts the Docker socket is refused by the proxy itself.
        spec = {"Image": "debian:trixie-20261123-slim", "HostConfig": {"Binds": ["/var/run/docker.sock:/s"]}}
        r = p.post("/v1.44/containers/create", params={"name": f"{PREFIX}evil"}, json=spec)
        assert r.status_code == 403, r.text


# ---------------------------------------------------------------------------- git and terminal


@pytest.mark.skipif(not NETWORK, reason="network tests disabled")
def test_clone_public_repository():
    pid = new_project()
    with api() as c:
        r = c.post(
            f"/v1/projects/{pid}/git/clone",
            json={"workspace_id": WS, "url": "https://github.com/octocat/Hello-World.git", "depth": 1},
        )
    assert r.status_code == 200 and r.json()["exit_code"] == 0, r.text
    out = run(pid, "ls; git log --oneline -1; git remote -v; cat .git/config")["stdout"]
    assert "README" in out and "https://github.com/octocat/Hello-World.git" in out


def test_clone_refuses_bad_urls():
    pid = new_project()
    with api() as c:
        for url in ("file:///etc", "http://github.com/a/b", "https://u:p@github.com/a/b", "ext::sh -c id"):
            r = c.post(f"/v1/projects/{pid}/git/clone", json={"workspace_id": WS, "url": url})
            assert r.status_code == 400, (url, r.text)


def test_terminal_session():
    import websockets

    pid = new_project()

    async def go() -> str:
        uri = URL.replace("http", "ws", 1) + f"/v1/projects/{pid}/tty?workspace_id={WS}&cols=80&rows=24"
        async with websockets.connect(uri, additional_headers={"Authorization": f"Bearer {TOKEN}"}) as ws:
            await ws.send(json.dumps({"type": "resize", "cols": 100, "rows": 30}))
            await ws.send(b"echo $((6*7)); stty size; id -u\n")
            seen = b""
            end = time.time() + 20
            while time.time() < end and not (b"42" in seen and b"30 100" in seen and b"10001" in seen):
                try:
                    msg = await asyncio.wait_for(ws.recv(), 5)
                except TimeoutError:
                    continue
                seen += msg if isinstance(msg, bytes) else msg.encode()
            return seen.decode("utf-8", "replace")

    out = asyncio.run(go())
    assert "42" in out and "30 100" in out and "10001" in out, out


def test_idle_sandboxes_are_reaped():
    """The live setup uses SANDBOX_IDLE_S=45 and a 5 s reaper interval."""
    idle = int(os.environ.get("SANDBOX_IDLE_S", "45"))
    pid = new_project()
    run(pid, "true")
    with api() as c:
        assert c.get(f"/v1/projects/{pid}/sandbox").status_code == 200
        time.sleep(idle + 15)
        assert c.get(f"/v1/projects/{pid}/sandbox").status_code == 404


def test_file_helper_in_real_sandbox():
    """The API's file operations: vfs.py inside the sandbox, with uploads on stdin."""
    import base64

    pid = new_project()
    vfs = ["python3", "-I", "/usr/local/lib/virelo/vfs.py"]

    def call(*args: str, stdin: bytes | None = None, ok: bool = True) -> dict:
        body = {"sandbox": {"workspace_id": WS}, "argv": [*vfs, *args], "timeout_s": 60}
        if stdin is not None:
            body["stdin_b64"] = base64.b64encode(stdin).decode()
        with api() as c:
            r = c.post(f"/v1/projects/{pid}/exec", json=body).json()
        assert (r["exit_code"] == 0) == ok, r
        return json.loads(r["stdout"])

    assert call("template", "--name", "python")["ok"]
    run(pid, "git init -q && git add -A && git -c user.name=t -c user.email=t@e commit -qm init")
    data = ("x" * 300_000 + "\n").encode()  # larger than one pipe buffer
    assert call("write", "--path", "big.txt", "--size", str(len(data)), stdin=data)["size"] == len(data)
    assert call("read", "--path", "big.txt")["content"] == data.decode()
    patch = (
        b"--- a/app/__init__.py\n+++ b/app/__init__.py\n@@ -3,4 +3,4 @@\n \n \n def greet(name: str) -> str:\n"
        b'-    return f"Hello, {name}!"\n+    return f"Hi, {name}!"\n'
    )
    assert call("apply-patch", "--size", str(len(patch)), stdin=patch)["ok"]
    hits = call("search", "--query", "Hi, {name}")["results"]
    assert hits and hits[0]["path"] == "app/__init__.py"
    assert call("read", "--path", "../../etc/passwd", ok=False)["code"] == "bad_path"
    assert "app/__init__.py" in run(pid, "git status --porcelain")["stdout"]
