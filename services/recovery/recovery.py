# SPDX-License-Identifier: AGPL-3.0-or-later
"""Virelo recovery controller: the only component allowed to restart containers.

It is deliberately tiny (Python standard library only) and has exactly two powers, both granted by its own
filtering Docker socket proxy (`recovery-proxy`, see haproxy.cfg): list containers and restart a container.
It cannot create, exec into, stop, remove or inspect containers, pull images or touch volumes and networks.

Policy enforced here, whoever asks:
  * only containers of the compose project (label com.docker.compose.project) are considered;
  * only services on the restart allowlist may be restarted automatically;
  * protected services (databases, object storage) need an explicit administrator request;
  * services that must never be restarted (the socket proxies, this service, one-shot jobs) are refused;
  * at most MAX_PER_HOUR automatic restarts per service in a rolling hour, then the request is refused
    with `rate_limited` and the caller escalates to a human; a minimum gap between any two restarts of a
    service prevents loops even for manual requests;
  * a global circuit breaker: after MAX_TOTAL_PER_HOUR automatic restarts across all services in a rolling
    hour, every further automatic restart is refused (a problem that wide is not fixed by restarting);
  * every request, allowed or not, is recorded (state file + one JSON log line on stdout -> Loki).

Callers authenticate with a shared bearer token (RECOVERY_TOKEN). With no token configured, every
authenticated endpoint refuses (fail closed).
"""

from __future__ import annotations

import hmac
import http.client
import json
import os
import sys
import threading
import time
import urllib.parse
from dataclasses import asdict, dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

# ---------------------------------------------------------------------------- policy

DEFAULT_RESTARTABLE = frozenset(
    {
        "api",
        "worker",
        "web",
        "admin",
        "traefik",
        "temporal-ui",
        "llm",
        "llm-cpu",
        "embed",
        "rerank",
        "embed-cpu",
        "rerank-cpu",
        "comfyui",
        "speech",
        "searxng",
        "browser",
        "prometheus",
        "grafana",
        "loki",
        "alloy",
        "tempo",
        "node-exporter",
        "dcgm-exporter",
    }
)
# Stateful core services: restarted only when an administrator explicitly asks for it.
DEFAULT_PROTECTED = frozenset({"postgres", "seaweedfs", "valkey", "temporal"})
# Never restarted through this service, whatever the request says.
# (cloudflared normally runs on the host; listed so it can never be added to the allowlist by mistake.)
NEVER = frozenset(
    {
        "socket-proxy",
        "recovery",
        "recovery-proxy",
        "migrate",
        "temporal-schema",
        "temporal-namespace",
        "cloudflared",
    }
)

WINDOW_S = 3600
KEEP_S = 7 * 24 * 3600
MAX_ACTIONS_KEPT = 2000


def _csv(name: str, default: frozenset[str]) -> frozenset[str]:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    return frozenset(s.strip() for s in raw.split(",") if s.strip())


@dataclass(frozen=True)
class Policy:
    restartable: frozenset[str] = DEFAULT_RESTARTABLE
    protected: frozenset[str] = DEFAULT_PROTECTED
    max_per_hour: int = 3
    # Circuit breaker over all services (automatic restarts only).
    max_total_per_hour: int = 10
    # Minimum seconds between two restarts of the same service (automatic / manual).
    min_gap_auto_s: int = 120
    min_gap_manual_s: int = 30

    @classmethod
    def from_env(cls) -> Policy:
        return cls(
            restartable=_csv("RECOVERY_RESTARTABLE", DEFAULT_RESTARTABLE) - NEVER,
            protected=_csv("RECOVERY_PROTECTED", DEFAULT_PROTECTED) - NEVER,
            max_per_hour=int(os.environ.get("RECOVERY_MAX_PER_HOUR", "3")),
            max_total_per_hour=int(os.environ.get("RECOVERY_MAX_TOTAL_PER_HOUR", "10")),
            min_gap_auto_s=int(os.environ.get("RECOVERY_MIN_GAP_S", "120")),
            min_gap_manual_s=int(os.environ.get("RECOVERY_MIN_GAP_MANUAL_S", "30")),
        )


@dataclass
class Action:
    at: float
    service: str
    requested_by: str  # "auto" or "admin:<user id>"
    reason: str
    result: str  # restarted | rate_limited | refused | not_found | error
    message: str
    incident_id: str = ""
    containers: list[str] = field(default_factory=list)

    @property
    def manual(self) -> bool:
        return self.requested_by != "auto"


@dataclass(frozen=True)
class Decision:
    allowed: bool
    code: str  # ok | refused | rate_limited
    message: str
    restarts_last_hour: int = 0


class Ledger:
    """Restart history, persisted to a small JSON file so limits survive a restart of this service."""

    def __init__(self, path: str | None = None) -> None:
        self.path = path
        self.lock = threading.Lock()
        self.actions: list[Action] = []
        if path and os.path.exists(path):
            try:
                with open(path) as f:
                    self.actions = [Action(**a) for a in json.load(f)]
            except (OSError, ValueError, TypeError):
                self.actions = []

    def record(self, action: Action) -> None:
        with self.lock:
            self.actions.append(action)
            cutoff = action.at - KEEP_S
            self.actions = [a for a in self.actions if a.at >= cutoff][-MAX_ACTIONS_KEPT:]
            self._save()

    def _save(self) -> None:
        if not self.path:
            return
        tmp = f"{self.path}.tmp"
        try:
            with open(tmp, "w") as f:
                json.dump([asdict(a) for a in self.actions], f)
            os.replace(tmp, self.path)
        except OSError as e:
            log("state_write_failed", error=str(e))

    def restarts(self, service: str, since: float) -> list[Action]:
        with self.lock:
            return [a for a in self.actions if a.service == service and a.result == "restarted" and a.at >= since]

    def auto_restarts(self, since: float) -> int:
        with self.lock:
            return sum(1 for a in self.actions if a.result == "restarted" and not a.manual and a.at >= since)

    def recent(self, limit: int = 200) -> list[Action]:
        with self.lock:
            return list(reversed(self.actions[-limit:]))


def decide(
    policy: Policy, ledger: Ledger, service: str, *, now: float, manual: bool, allow_protected: bool
) -> Decision:
    """Pure policy decision for one restart request (no side effects)."""
    if service in NEVER:
        return Decision(False, "refused", f"'{service}' is never restarted automatically or remotely.")
    if service in policy.protected:
        if not (manual and allow_protected):
            return Decision(
                False,
                "refused",
                f"'{service}' holds data; restart it only through an explicit administrator action.",
            )
    elif service not in policy.restartable:
        return Decision(False, "refused", f"'{service}' is not on the restart allowlist.")
    recent = ledger.restarts(service, now - WINDOW_S)
    n = len(recent)
    gap = policy.min_gap_manual_s if manual else policy.min_gap_auto_s
    if recent and now - max(a.at for a in recent) < gap:
        wait = int(gap - (now - max(a.at for a in recent)))
        return Decision(False, "rate_limited", f"'{service}' was restarted moments ago; wait {wait}s.", n)
    if not manual and ledger.auto_restarts(now - WINDOW_S) >= policy.max_total_per_hour:
        return Decision(
            False,
            "rate_limited",
            f"Circuit breaker open: {policy.max_total_per_hour} automatic restarts across all services in the "
            "last hour. Automatic recovery is paused until an administrator looks at the installation.",
            n,
        )
    if not manual and n >= policy.max_per_hour:
        return Decision(
            False,
            "rate_limited",
            f"'{service}' was already restarted {n} times in the last hour; automatic restarts stop here "
            "so a crash loop is not hidden. An administrator must look at it.",
            n,
        )
    return Decision(True, "ok", "allowed", n)


# ---------------------------------------------------------------------------- docker (via the proxy)


class DockerError(Exception):
    pass


class Docker:
    """Minimal Docker Engine API client speaking plain HTTP to the filtering proxy."""

    def __init__(self, host: str, port: int, project: str, timeout: float = 60) -> None:
        self.host, self.port, self.project, self.timeout = host, port, project, timeout

    def _request(self, method: str, path: str) -> tuple[int, bytes]:
        conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        try:
            conn.request(method, path, headers={"Host": "docker"})
            r = conn.getresponse()
            return r.status, r.read(4_000_000)
        except OSError as e:
            raise DockerError(f"docker proxy unreachable: {e}") from e
        finally:
            conn.close()

    def containers(self, service: str | None = None) -> list[dict[str, Any]]:
        labels = [f"com.docker.compose.project={self.project}"]
        if service:
            labels.append(f"com.docker.compose.service={service}")
        q = urllib.parse.urlencode({"all": "1", "filters": json.dumps({"label": labels})})
        status, body = self._request("GET", f"/containers/json?{q}")
        if status != 200:
            raise DockerError(f"listing containers failed: HTTP {status}")
        return json.loads(body)

    def restart(self, container_id: str, timeout_s: int = 30) -> None:
        if not container_id.isalnum():
            raise DockerError("bad container id")
        status, body = self._request("POST", f"/containers/{container_id}/restart?t={int(timeout_s)}")
        if status != 204:
            raise DockerError(f"restart failed: HTTP {status} {body[:200]!r}")


def summarize(c: dict[str, Any]) -> dict[str, Any]:
    """Only what monitoring needs. Never environment, mounts or full labels."""
    labels = c.get("Labels") or {}
    status = str(c.get("Status") or "")
    health = ""
    for h in ("healthy", "unhealthy", "health: starting"):
        if f"({h})" in status:
            health = "starting" if h == "health: starting" else h
    return {
        "service": labels.get("com.docker.compose.service", ""),
        "name": (c.get("Names") or ["?"])[0].lstrip("/"),
        "id": str(c.get("Id", ""))[:12],
        "state": c.get("State", ""),
        "health": health,
        "status": status[:120],
        "image": str(c.get("Image", ""))[:200],
        "created": c.get("Created", 0),
        # `docker compose run` containers (tests, CLI) are never restarted.
        "oneshot": labels.get("com.docker.compose.oneoff") == "True",
    }


# ---------------------------------------------------------------------------- host facts


def disk_usage(path: str) -> dict[str, Any] | None:
    try:
        st = os.statvfs(path)
    except OSError:
        return None
    total = st.f_blocks * st.f_frsize
    free = st.f_bavail * st.f_frsize
    used = total - st.f_bfree * st.f_frsize
    return {"path": path, "total_bytes": total, "used_bytes": used, "free_bytes": free}


def backup_info(stamp: str) -> dict[str, Any]:
    try:
        return {"last_success": os.path.getmtime(stamp)}
    except OSError:
        return {"last_success": None}


# ---------------------------------------------------------------------------- service


def log(event: str, **kw: Any) -> None:
    print(json.dumps({"ts": time.time(), "event": event, **kw}, default=str), flush=True)


class Recovery:
    def __init__(self, docker: Docker, policy: Policy, ledger: Ledger, token: str, disk_path: str, stamp: str):
        self.docker, self.policy, self.ledger = docker, policy, ledger
        # Deciding, restarting and recording happen under one lock: two requests at once (a double-click, a
        # burst of automatic ones) would otherwise both pass the gap, hourly limit and circuit breaker.
        self.restart_lock = threading.Lock()
        self.token = token
        self.disk_path, self.stamp = disk_path, stamp

    def authorized(self, header: str | None) -> bool:
        if len(self.token) < 32 or not header or not header.startswith("Bearer "):
            return False
        return hmac.compare_digest(header.removeprefix("Bearer ").strip().encode(), self.token.encode())

    def status(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "project": self.docker.project,
            "disk": disk_usage(self.disk_path),
            "backup": backup_info(self.stamp),
            "policy": {
                "restartable": sorted(self.policy.restartable),
                "protected": sorted(self.policy.protected),
                "max_per_hour": self.policy.max_per_hour,
                "max_total_per_hour": self.policy.max_total_per_hour,
            },
        }
        try:
            out["containers"] = [summarize(c) for c in self.docker.containers()]
            out["docker_error"] = ""
        except DockerError as e:
            out["containers"], out["docker_error"] = [], str(e)
        return out

    def restart(self, req: dict[str, Any], now: float | None = None) -> tuple[int, dict[str, Any]]:
        fixed_now = now  # the time is taken once the lock is held (tests pass a fixed one)
        service = str(req.get("service", "")).strip()
        requested_by = str(req.get("requested_by", "auto"))[:80] or "auto"
        manual = requested_by != "auto"
        reason = str(req.get("reason", ""))[:500]
        incident_id = str(req.get("incident_id", ""))[:64]
        allow_protected = bool(req.get("allow_protected", False))
        if not service or len(service) > 64 or not all(ch.isalnum() or ch in "-_." for ch in service):
            return 400, {"result": "refused", "message": "invalid service name"}
        with self.restart_lock:
            when = time.time() if fixed_now is None else fixed_now
            return self._restart_locked(service, requested_by, manual, reason, incident_id, allow_protected, when)

    def _restart_locked(
        self,
        service: str,
        requested_by: str,
        manual: bool,
        reason: str,
        incident_id: str,
        allow_protected: bool,
        now: float,
    ) -> tuple[int, dict[str, Any]]:
        def done(result: str, message: str, code: int, containers: list[str] | None = None, n: int = 0):
            action = Action(now, service, requested_by, reason, result, message, incident_id, containers or [])
            self.ledger.record(action)
            log("restart_request", **asdict(action))
            return code, {"result": result, "message": message, "service": service, "restarts_last_hour": n}

        d = decide(self.policy, self.ledger, service, now=now, manual=manual, allow_protected=allow_protected)
        if not d.allowed:
            return done(d.code, d.message, 409 if d.code == "rate_limited" else 403, n=d.restarts_last_hour)
        try:
            found = [c for c in self.docker.containers(service) if not summarize(c)["oneshot"]]
        except DockerError as e:
            return done("error", str(e), 502)
        if not found:
            return done("not_found", f"no container for service '{service}'", 404)
        names = []
        try:
            for c in found:
                self.docker.restart(str(c["Id"]))
                names.append(summarize(c)["name"])
        except DockerError as e:
            return done("error", str(e), 502, names)
        return done("restarted", f"restarted {', '.join(names)}", 200, names, d.restarts_last_hour + 1)


def make_handler(rec: Recovery) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "virelo-recovery"
        sys_version = ""

        def log_message(self, fmt: str, *args: Any) -> None:  # access log off; actions are logged
            pass

        def _send(self, code: int, body: dict[str, Any] | list[Any]) -> None:
            data = json.dumps(body, default=str).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _auth(self) -> bool:
            if rec.authorized(self.headers.get("Authorization")):
                return True
            self._send(401, {"detail": "unauthorized"})
            return False

        def do_GET(self) -> None:
            path = urllib.parse.urlsplit(self.path).path
            if path == "/health":
                return self._send(200, {"status": "ok"})
            if not self._auth():
                return None
            if path == "/v1/status":
                return self._send(200, rec.status())
            if path == "/v1/actions":
                return self._send(200, [asdict(a) for a in rec.ledger.recent()])
            return self._send(404, {"detail": "not found"})

        def do_POST(self) -> None:
            path = urllib.parse.urlsplit(self.path).path
            if not self._auth():
                return None
            if path != "/v1/restart":
                return self._send(404, {"detail": "not found"})
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0 or n > 4096:
                return self._send(400, {"detail": "body required (max 4 KB)"})
            try:
                req = json.loads(self.rfile.read(n))
                assert isinstance(req, dict)
            except (ValueError, AssertionError):
                return self._send(400, {"detail": "invalid JSON"})
            code, body = rec.restart(req)
            return self._send(code, body)

    return Handler


def main() -> None:
    token = os.environ.get("RECOVERY_TOKEN", "")
    if len(token) < 32:
        log("token_missing", message="RECOVERY_TOKEN is unset or short; all requests will be refused")
    rec = Recovery(
        Docker(
            os.environ.get("RECOVERY_DOCKER_HOST", "recovery-proxy"),
            int(os.environ.get("RECOVERY_DOCKER_PORT", "2375")),
            os.environ.get("RECOVERY_PROJECT", "virelo"),
        ),
        Policy.from_env(),
        Ledger(os.environ.get("RECOVERY_STATE", "/state/actions.json")),
        token,
        os.environ.get("RECOVERY_DISK_PATH", "/srv-data/backups"),
        os.environ.get("RECOVERY_BACKUP_STAMP", "/srv-data/backups/last-success"),
    )
    port = int(os.environ.get("RECOVERY_PORT", "8000"))
    server = ThreadingHTTPServer(("0.0.0.0", port), make_handler(rec))
    server.daemon_threads = True
    log("started", port=port, project=rec.docker.project, restartable=sorted(rec.policy.restartable))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    main()
