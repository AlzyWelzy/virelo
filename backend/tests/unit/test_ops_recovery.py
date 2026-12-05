# SPDX-License-Identifier: AGPL-3.0-or-later
"""Recovery controller policy: allowlist, protected services, rate limits, persistence, auditing, auth.

The service lives in services/recovery (standard library only); it is loaded from the repository checkout.
"""

from __future__ import annotations

import importlib.util
import json
import pathlib
import sys
import threading
import urllib.error
import urllib.request

import pytest

SRC = pathlib.Path(__file__).resolve().parents[3] / "services" / "recovery" / "recovery.py"
if not SRC.exists():  # e.g. inside the backend image, which does not contain services/
    pytest.skip("services/recovery not present", allow_module_level=True)

_spec = importlib.util.spec_from_file_location("virelo_recovery_service", SRC)
rec = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = rec  # dataclasses look the module up while it is being executed
assert _spec.loader
_spec.loader.exec_module(rec)

T0 = 1_800_000_000.0
TOKEN = "t" * 40


class FakeDocker:
    project = "virelo"

    def __init__(self, containers=None, fail_restart=False):
        self.items = containers if containers is not None else []
        self.restarted: list[str] = []
        self.fail_restart = fail_restart

    def containers(self, service=None):
        return [
            c for c in self.items if service is None or c["Labels"]["com.docker.compose.service"] == service
        ]

    def restart(self, cid, timeout_s=30):
        if self.fail_restart:
            raise rec.DockerError("boom")
        self.restarted.append(cid)


def container(service, cid="abc123", state="running", status="Up 2 hours (healthy)", oneoff=False):
    return {
        "Id": cid,
        "Names": [f"/virelo-{service}-1"],
        "State": state,
        "Status": status,
        "Image": f"virelo/{service}:local",
        "Labels": {
            "com.docker.compose.project": "virelo",
            "com.docker.compose.service": service,
            "com.docker.compose.oneoff": "True" if oneoff else "False",
            "secret.label": "do-not-leak",
        },
        "Env": ["VIRELO_SESSION_SECRET=nope"],
    }


def make(tmp_path=None, docker=None, **policy):
    ledger = rec.Ledger(str(tmp_path / "actions.json") if tmp_path else None)
    return rec.Recovery(
        docker or FakeDocker([container("api"), container("postgres", "pg1")]),
        rec.Policy(**policy),
        ledger,
        TOKEN,
        "/",
        "/nonexistent/last-success",
    )


def decide(r, service, now, manual=False, allow_protected=False):
    return rec.decide(r.policy, r.ledger, service, now=now, manual=manual, allow_protected=allow_protected)


# ---------------------------------------------------------------------------- policy


def test_default_allowlist_and_protected_sets_are_disjoint():
    assert not (rec.DEFAULT_RESTARTABLE & rec.DEFAULT_PROTECTED)
    assert not (rec.DEFAULT_RESTARTABLE & rec.NEVER)
    assert {"postgres", "seaweedfs"} <= rec.DEFAULT_PROTECTED
    assert {"recovery", "recovery-proxy", "socket-proxy"} <= rec.NEVER


def test_never_restartable_even_when_confirmed():
    r = make()
    for svc in ("recovery", "recovery-proxy", "socket-proxy", "migrate"):
        d = decide(r, svc, T0, manual=True, allow_protected=True)
        assert not d.allowed and d.code == "refused"


def test_protected_needs_explicit_admin_action():
    r = make()
    assert decide(r, "postgres", T0).code == "refused"  # automatic
    assert decide(r, "postgres", T0, manual=True).code == "refused"  # admin, not confirmed
    assert decide(r, "seaweedfs", T0, allow_protected=True).code == "refused"  # confirmed but automatic
    assert decide(r, "postgres", T0, manual=True, allow_protected=True).allowed


def test_not_on_allowlist_is_refused():
    r = make()
    d = decide(r, "some-random-container", T0)
    assert not d.allowed and "allowlist" in d.message


def test_hourly_cap_for_automatic_restarts():
    r = make(min_gap_auto_s=0)
    for i in range(3):
        code, body = r.restart({"service": "api", "reason": f"try {i}"}, now=T0 + i)
        assert code == 200 and body["result"] == "restarted"
    code, body = r.restart({"service": "api", "reason": "loop"}, now=T0 + 10)
    assert code == 409 and body["result"] == "rate_limited" and "administrator" in body["message"]
    # Restarts older than an hour no longer count.
    assert decide(r, "api", T0 + 3601 + 2).allowed


def test_manual_restart_bypasses_hourly_cap_but_not_min_gap():
    r = make(min_gap_auto_s=0, min_gap_manual_s=30)
    for i in range(3):
        r.restart({"service": "api"}, now=T0 + i)
    assert decide(r, "api", T0 + 10).code == "rate_limited"  # automatic: capped
    assert decide(r, "api", T0 + 10, manual=True).code == "rate_limited"  # manual: too soon (gap)
    assert decide(r, "api", T0 + 40, manual=True).allowed


def test_min_gap_between_automatic_restarts():
    r = make(min_gap_auto_s=120)
    assert r.restart({"service": "api"}, now=T0)[0] == 200
    code, body = r.restart({"service": "api"}, now=T0 + 60)
    assert code == 409 and "wait" in body["message"]
    assert r.restart({"service": "api"}, now=T0 + 121)[0] == 200


def test_global_circuit_breaker_stops_all_automatic_restarts():
    services = ["api", "worker", "web", "admin", "llm"]
    r = make(
        docker=FakeDocker([container(svc, f"c{i}") for i, svc in enumerate(services)]),
        min_gap_auto_s=0,
        max_total_per_hour=4,
    )
    for i, svc in enumerate(services[:4]):
        assert r.restart({"service": svc}, now=T0 + i)[0] == 200
    code, body = r.restart({"service": "llm"}, now=T0 + 10)
    assert code == 409 and body["result"] == "rate_limited" and "Circuit breaker" in body["message"]
    # An administrator can still act; the breaker closes once the hour has passed.
    assert decide(r, "llm", T0 + 11, manual=True).allowed
    assert decide(r, "llm", T0 + 3600 + 5).allowed


def test_host_level_things_are_never_restartable(monkeypatch):
    monkeypatch.setenv("RECOVERY_RESTARTABLE", "api,cloudflared,recovery-proxy")
    p = rec.Policy.from_env()
    assert p.restartable == frozenset({"api"})
    r = make()
    for svc in ("cloudflared", "recovery", "recovery-proxy", "socket-proxy"):
        d = decide(r, svc, T0, manual=True, allow_protected=True)
        assert not d.allowed and d.code == "refused"


def test_refused_attempts_do_not_count_towards_the_limit():
    r = make(min_gap_auto_s=0)
    r.restart({"service": "postgres"}, now=T0)
    assert decide(r, "api", T0 + 1).restarts_last_hour == 0


def test_every_request_is_recorded(tmp_path):
    d = FakeDocker([container("api")])
    r = make(tmp_path, docker=d, min_gap_auto_s=0)
    r.restart({"service": "api", "reason": "unhealthy", "incident_id": "inc-1"}, now=T0)
    r.restart({"service": "postgres"}, now=T0 + 1)
    r.restart({"service": "grafana"}, now=T0 + 2)  # allowlisted, but no container
    acts = r.ledger.recent()
    assert [a.result for a in acts] == ["not_found", "refused", "restarted"]
    assert (
        acts[-1].incident_id == "inc-1" and acts[-1].reason == "unhealthy" and acts[-1].requested_by == "auto"
    )
    assert d.restarted == ["abc123"]


def test_ledger_survives_restart_of_the_service(tmp_path):
    r = make(tmp_path, min_gap_auto_s=0)
    for i in range(3):
        r.restart({"service": "api"}, now=T0 + i)
    again = make(tmp_path, min_gap_auto_s=0)  # new process, same state file
    assert decide(again, "api", T0 + 5).code == "rate_limited"
    assert json.loads((tmp_path / "actions.json").read_text())[0]["service"] == "api"


def test_corrupt_state_file_starts_empty(tmp_path):
    (tmp_path / "actions.json").write_text("{not json")
    assert make(tmp_path).ledger.recent() == []


def test_docker_failure_is_recorded_as_error():
    r = make(docker=FakeDocker([container("api")], fail_restart=True))
    code, body = r.restart({"service": "api"}, now=T0)
    assert code == 502 and body["result"] == "error"
    assert r.ledger.recent()[0].result == "error"


def test_oneoff_containers_are_never_restarted():
    d = FakeDocker([container("api", "run1", oneoff=True)])
    code, body = make(docker=d).restart({"service": "api"}, now=T0)
    assert code == 404 and body["result"] == "not_found" and d.restarted == []


@pytest.mark.parametrize("bad", ["", "../etc", "a b", "x" * 65, "api;rm"])
def test_invalid_service_names(bad):
    code, body = make().restart({"service": bad}, now=T0)
    assert code == 400 and body["result"] == "refused"


def test_policy_from_env_cannot_unlock_never(monkeypatch):
    monkeypatch.setenv("RECOVERY_RESTARTABLE", "api,recovery,socket-proxy")
    monkeypatch.setenv("RECOVERY_PROTECTED", "postgres,recovery-proxy")
    p = rec.Policy.from_env()
    assert p.restartable == frozenset({"api"}) and p.protected == frozenset({"postgres"})


# ---------------------------------------------------------------------------- status and auth


def test_status_summary_has_no_environment_or_labels():
    out = make().status()
    text = json.dumps(out)
    assert "VIRELO_SESSION_SECRET" not in text and "do-not-leak" not in text
    assert {c["service"] for c in out["containers"]} == {"api", "postgres"}
    assert out["containers"][0]["health"] == "healthy" and out["disk"]["total_bytes"] > 0
    assert out["backup"] == {"last_success": None}


def test_summarize_health_states():
    assert rec.summarize(container("x", status="Up 1 minute (unhealthy)"))["health"] == "unhealthy"
    assert rec.summarize(container("x", status="Up 5 seconds (health: starting)"))["health"] == "starting"
    assert rec.summarize(container("x", status="Up 3 hours"))["health"] == ""


def test_auth_fails_closed_without_a_proper_token():
    r = make()
    assert r.authorized(f"Bearer {TOKEN}")
    assert not r.authorized("Bearer wrong") and not r.authorized(None) and not r.authorized(TOKEN)
    r.token = "short"
    assert not r.authorized("Bearer short")
    r.token = ""
    assert not r.authorized("Bearer ")


def test_http_endpoints():
    from http.server import ThreadingHTTPServer

    r = make(min_gap_auto_s=0)
    server = ThreadingHTTPServer(("127.0.0.1", 0), rec.make_handler(r))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def call(path, body=None, token=TOKEN):
        req = urllib.request.Request(
            base + path, data=json.dumps(body).encode() if body is not None else None
        )
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    try:
        assert call("/health", token=None)[0] == 200
        assert call("/v1/status", token=None)[0] == 401
        assert call("/v1/status", token="nope")[0] == 401
        assert call("/v1/restart", {"service": "api"}, token=None)[0] == 401
        code, st = call("/v1/status")
        assert code == 200 and len(st["containers"]) == 2
        assert call("/v1/restart", {"service": "api", "reason": "test"}) == (
            200,
            {
                "result": "restarted",
                "message": "restarted virelo-api-1",
                "service": "api",
                "restarts_last_hour": 1,
            },
        )
        assert call("/v1/restart", {"service": "postgres"})[0] == 403
        code, acts = call("/v1/actions")
        assert code == 200 and [a["result"] for a in acts] == ["refused", "restarted"]
        assert call("/v1/nope")[0] == 404
    finally:
        server.shutdown()


def test_simultaneous_restart_requests_respect_the_limits():
    """A double-click (or a burst of automatic requests) must not pass the minimum gap together."""
    import time as _time

    class SlowDocker(FakeDocker):
        def restart(self, cid, timeout_s=30):
            _time.sleep(0.2)  # a real restart takes seconds
            super().restart(cid, timeout_s)

    docker = SlowDocker([container("api")])
    r = make(docker=docker)
    results: list[int] = []
    threads = [
        threading.Thread(
            target=lambda: results.append(r.restart({"service": "api", "requested_by": "admin"})[0])
        )
        for _ in range(4)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert sorted(results) == [200, 409, 409, 409], results
    assert len(docker.restarted) == 1
