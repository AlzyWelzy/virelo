# SPDX-License-Identifier: AGPL-3.0-or-later
"""End-to-end test of the admin console APIs (jobs, usage, quotas, models, benchmarks) and the AI evaluation lab,
against a running stack through Traefik, with the real local model.

Run with:  infrastructure/tests/e2e.sh tests/e2e/test_admin.py
"""

from __future__ import annotations

import json
import time

from tests.e2e.test_m1_flow import (  # noqa: F401  (fixtures)
    PW,
    client,
    make_admin,
    owner_db,
    reset_rate_limits,
    signup_and_activate,
)
from tests.e2e.test_m2_flow import admin_client

TERMINAL = ("succeeded", "failed", "cancelled")


def wait_admin_job(c, job_id: str, timeout: float = 600) -> dict:
    deadline = time.time() + timeout
    j: dict = {}
    while time.time() < deadline:
        j = c.get(f"/api/admin/jobs/{job_id}").json()
        if j["status"] in TERMINAL:
            return j
        time.sleep(2)
    raise AssertionError(f"job {job_id} did not finish: {j}")


def wait_run(c, run_id: str, timeout: float = 900) -> dict:
    deadline = time.time() + timeout
    r: dict = {}
    while time.time() < deadline:
        r = c.get(f"/api/evals/runs/{run_id}").json()
        if r["status"] in TERMINAL:
            return r
        time.sleep(3)
    raise AssertionError(f"evaluation run {run_id} did not finish: {r}")


CASES = [
    {
        "input": "What is 17 multiplied by 23? Reply with just the number.",
        "expected": "391",
        "checks": [{"type": "contains", "values": ["391"]}],
        "tags": ["math"],
    },
    {
        "input": 'Return a JSON object with keys "city" (string) and "country" (string) for the capital of France. '
        "Reply with only the JSON.",
        "checks": [
            {
                "type": "json_schema",
                "schema": {
                    "type": "object",
                    "properties": {"city": {"type": "string"}, "country": {"type": "string"}},
                    "required": ["city", "country"],
                },
            },
            {"type": "regex", "pattern": "(?i)paris"},
        ],
        "rubric": "The city must be Paris and the country France.",
        "tags": ["json"],
    },
]


def test_admin_and_evaluation_lab(owner_db):  # noqa: F811  (fixture imported above)
    admin = admin_client(owner_db)
    # Administrative jobs (benchmarks, installs) are recorded in the administrator's first workspace.
    assert admin.post("/api/workspaces", json={"name": "E2E admin"}).status_code == 201
    _, alice = signup_and_activate(owner_db, admin, "alice")
    bob_email, bob = signup_and_activate(owner_db, admin, "bob")
    ws = alice.get("/api/auth/me").json()["workspaces"][0]["id"]
    bob_ws = bob.get("/api/auth/me").json()["workspaces"][0]["id"]

    # ---------------------------------------------------------------- evaluation lab: datasets
    targets = alice.get("/api/evals/targets").json()
    assert {"chat", "specialist", "knowledge"} <= {t["type"] for t in targets}
    ds = alice.post(f"/api/workspaces/{ws}/evals/datasets", json={"name": "Smoke"}).json()
    r = alice.post(f"/api/evals/datasets/{ds['id']}/cases", json=CASES[0])
    assert r.status_code == 201, r.text
    r = alice.post(f"/api/evals/datasets/{ds['id']}/import", json={"jsonl": json.dumps(CASES[1]) + "\n"})
    assert r.status_code == 200 and r.json()["imported"] == 1, r.text
    bad = alice.post(f"/api/evals/datasets/{ds['id']}/import", json={"jsonl": '{"expected": "x"}\n'})
    assert bad.status_code == 422 and bad.json()["detail"]["errors"][0]["line"] == 1
    exported = alice.get(f"/api/evals/datasets/{ds['id']}/export")
    assert exported.status_code == 200 and len(exported.text.strip().splitlines()) == 2
    assert alice.get(f"/api/workspaces/{ws}/evals/datasets").json()[0]["case_count"] == 2

    # ---------------------------------------------------------------- cross-workspace isolation
    assert bob.get(f"/api/evals/datasets/{ds['id']}").status_code == 404
    assert bob.get(f"/api/evals/datasets/{ds['id']}/cases").status_code == 404
    assert bob.get(f"/api/evals/datasets/{ds['id']}/export").status_code == 404
    assert bob.get(f"/api/workspaces/{ws}/evals/datasets").status_code == 404
    assert bob.post(f"/api/evals/datasets/{ds['id']}/cases", json={"input": "x"}).status_code == 404
    assert bob.delete(f"/api/evals/datasets/{ds['id']}").status_code == 404
    r = bob.post(
        f"/api/workspaces/{bob_ws}/evals/runs", json={"dataset_id": ds["id"], "target": {"type": "chat"}}
    )
    assert r.status_code == 404, r.text

    # ---------------------------------------------------------------- run 1: analyst specialist with the judge
    r = alice.post(
        f"/api/workspaces/{ws}/evals/runs",
        json={
            "dataset_id": ds["id"],
            "target": {"type": "specialist", "specialist": "analyst"},
            "judge": True,
        },
    )
    assert r.status_code == 201, r.text
    run1 = wait_run(alice, r.json()["id"])
    assert run1["status"] == "succeeded", run1
    m = run1["metrics"]
    assert m["cases"] == 2 and m["judge"]["cases"] == 2 and m["latency_s"]["max"] > 0, m
    assert run1["config"]["prompt_version"] and run1["config"]["served_model"], run1["config"]
    results = alice.get(f"/api/evals/runs/{run1['id']}/results").json()
    assert len(results) == 2 and all(x["output"] for x in results), results
    math = next(x for x in results if "math" in x["tags"])
    assert math["passed"], math  # the local model multiplies 17 x 23 correctly
    assert bob.get(f"/api/evals/runs/{run1['id']}").status_code == 404
    assert bob.get(f"/api/evals/runs/{run1['id']}/results").status_code == 404

    # Evaluation and admin job kinds can't be started through the generic jobs endpoint.
    for kind, inp in (
        ("eval.run", {"run_id": run1["id"]}),
        ("models.benchmark", {"model_id": "bge-m3"}),
        ("models.install", {"model_id": "bge-m3"}),
    ):
        r = alice.post(f"/api/workspaces/{ws}/jobs", json={"kind": kind, "input": inp})
        assert r.status_code == 403, (kind, r.text)
    kinds = {k["kind"]: k for k in alice.get("/api/jobs/kinds").json()}
    assert kinds["eval.run"]["direct"] is False and kinds["knowledge.ingest"]["direct"] is True

    # ---------------------------------------------------------------- custom agent target (and isolation)
    r = alice.post(
        f"/api/workspaces/{ws}/agents",
        json={
            "name": "Eval arithmetic",
            "slug": "eval-arith",
            "config": {
                "description": "Exact arithmetic.",
                "instructions": "Use the calculate tool for arithmetic. Reply with the number only.",
                "tools": ["calculate"],
                "temperature": 0.1,
            },
        },
    )
    assert r.status_code == 201, r.text
    agent = r.json()
    wt = alice.get(f"/api/workspaces/{ws}/evals/targets").json()
    assert any(t["type"] == "agent" and t["agent"] == "eval-arith" for t in wt), wt
    assert bob.get(f"/api/workspaces/{ws}/evals/targets").status_code == 404
    # Bob can't evaluate Alice's agent from his own workspace (it does not exist for him).
    bob_ds = bob.post(f"/api/workspaces/{bob_ws}/evals/datasets", json={"name": "Bob's"}).json()
    assert bob.post(f"/api/evals/datasets/{bob_ds['id']}/cases", json=CASES[0]).status_code == 201
    r = bob.post(
        f"/api/workspaces/{bob_ws}/evals/runs",
        json={"dataset_id": bob_ds["id"], "target": {"type": "agent", "agent": "eval-arith"}},
    )
    assert r.status_code == 404, r.text
    r = alice.post(
        f"/api/workspaces/{ws}/evals/runs",
        json={"dataset_id": ds["id"], "target": {"type": "agent", "agent": "eval-arith"}},
    )
    assert r.status_code == 201, r.text
    run_agent = wait_run(alice, r.json()["id"])
    assert run_agent["status"] == "succeeded", run_agent
    assert run_agent["config"]["agent_id"] == agent["id"] and run_agent["config"]["agent_version"] >= 1
    assert run_agent["target_label"] == "Agent: eval-arith"
    agent_math = next(
        x for x in alice.get(f"/api/evals/runs/{run_agent['id']}/results").json() if "math" in x["tags"]
    )
    assert agent_math["passed"] and run_agent["config"]["tools"] == ["calculate"], (agent_math, run_agent)

    # ---------------------------------------------------------------- run 2: chat agent, compared with run 1
    r = alice.post(
        f"/api/workspaces/{ws}/evals/runs",
        json={"dataset_id": ds["id"], "target": {"type": "chat"}, "baseline_run_id": run1["id"]},
    )
    assert r.status_code == 201, r.text
    run2 = wait_run(alice, r.json()["id"])
    assert run2["status"] == "succeeded", run2
    assert run2["baseline_run_id"] == run1["id"] and run2["regression"] in (True, False)
    cmp = alice.get(f"/api/evals/runs/{run2['id']}/compare", params={"other": run1["id"]}).json()
    assert len(cmp["rows"]) == 2 and cmp["a"]["id"] == run1["id"] and cmp["b"]["id"] == run2["id"]

    # ---------------------------------------------------------------- viewer is read-only
    r = alice.post(f"/api/workspaces/{ws}/members", json={"email": bob_email, "role": "viewer"})
    assert r.status_code == 201, r.text
    assert bob.get(f"/api/evals/runs/{run1['id']}/results").status_code == 200
    assert bob.post(f"/api/evals/datasets/{ds['id']}/cases", json={"input": "x"}).status_code == 403
    r = bob.post(
        f"/api/workspaces/{ws}/evals/runs", json={"dataset_id": ds["id"], "target": {"type": "chat"}}
    )
    assert r.status_code == 403
    assert bob.delete(f"/api/evals/runs/{run1['id']}").status_code == 403

    # ---------------------------------------------------------------- admin console: jobs
    assert alice.get("/api/admin/jobs").status_code == 403
    jobs = admin.get("/api/admin/jobs", params={"kind": "eval.", "workspace_id": ws}).json()
    assert jobs["total"] == 3 and jobs["counts"].get("succeeded") == 3, jobs
    info = {k["kind"]: k for k in jobs["kind_info"]}
    assert info["image.generate"]["queue"] == "gpu1-media" and info["speech.tts"]["queue"] == "gpu1-speech"
    j = admin.get(f"/api/admin/jobs/{jobs['items'][0]['id']}").json()
    assert j["workspace_name"] and j["user_email"] and j["run_s"] is not None
    assert admin.post(f"/api/admin/jobs/{j['id']}/cancel").status_code == 409

    # ---------------------------------------------------------------- usage (local quotas, not billing)
    u = admin.get("/api/admin/usage", params={"days": 2, "group": "workspace", "id": ws}).json()
    assert "billing" in u["note"].lower()
    assert u["entities"] and u["entities"][0]["usage"]["llm_tokens"]["quantity"] > 0, u
    assert any(m["kind"] == "llm_tokens" for m in u["models"]), u["models"]
    csv = admin.get("/api/admin/usage.csv", params={"days": 2, "group": "user"})
    assert csv.status_code == 200 and csv.text.startswith("day,user,user_id,kind")
    assert admin.get("/api/admin/storage").status_code == 200

    # ---------------------------------------------------------------- quotas: installation defaults + per user
    before = admin.get("/api/admin/quotas/defaults").json()["installation"]
    try:
        r = admin.put("/api/admin/quotas/defaults", json={**before, "max_concurrent_jobs": 0})
        assert r.status_code == 200 and r.json()["effective"]["max_concurrent_jobs"] == 0
        r = alice.post(
            f"/api/workspaces/{ws}/evals/runs", json={"dataset_id": ds["id"], "target": {"type": "knowledge"}}
        )
        assert r.status_code == 429, r.text
    finally:
        assert admin.put("/api/admin/quotas/defaults", json=before).status_code == 200
    users = admin.get("/api/admin/users", params={"q": "e2e-alice"}).json()
    alice_id = users[0]["id"]
    r = admin.put(f"/api/admin/users/{alice_id}/quotas", json={"max_storage_gb": 1, "max_concurrent_jobs": 1})
    assert r.status_code == 200, r.text
    row = next(
        x
        for x in admin.get("/api/admin/quotas/users", params={"q": "e2e-alice"}).json()
        if x["id"] == alice_id
    )
    assert row["effective"]["max_storage_gb"] == 1 and row["effective"]["max_concurrent_jobs"] == 1
    assert row["used"]["tokens_24h"] > 0

    # ---------------------------------------------------------------- models: default, benchmark, capacity
    cap = admin.get("/api/admin/capacity").json()
    assert "queues" in cap and "cpu-default" in cap["queues"]
    for q in ("gpu1-media", "gpu1-speech"):
        assert q in cap["queues"] and cap["queues"][q]["available"] == cap["gpu_mode"], cap["queues"][q]
    assert "image.generate" in cap["queues"]["gpu1-media"]["kinds"]
    assert "speech.transcribe" in cap["queues"]["gpu1-speech"]["kinds"]
    svc = {x["service"]: x for x in admin.get("/api/admin/capacity/services").json()["services"]}
    assert svc["llm"]["ok"] and svc["llm"]["expected"], svc["llm"]
    assert svc["comfyui"]["expected"] == cap["gpu_mode"] and svc["speech"]["expected"] == cap["gpu_mode"]
    rt = admin.get("/api/admin/models/runtime", params={"days": 30}).json()["models"]
    assert rt["flux.1-schnell"]["queues"] == ["gpu1-media"] and rt["flux.1-schnell"]["service"] == "comfyui"
    assert rt["kokoro-82m"]["queues"] == ["gpu1-speech"] and rt["gpt-oss-20b"]["service"] == "llm"
    assert alice.get("/api/admin/models/runtime").status_code == 403
    assert alice.get("/api/admin/capacity/services").status_code == 403
    models = {m["id"]: m for m in admin.get("/api/admin/models").json()}
    assert alice.post("/api/admin/models/bge-m3/benchmark").status_code == 403
    assert admin.post("/api/admin/models/flux.1-schnell/benchmark").status_code in (409,)
    if models.get("bge-m3", {}).get("status") == "installed":
        r = admin.post("/api/admin/models/bge-m3/benchmark")
        assert r.status_code == 202, r.text
        job = wait_admin_job(admin, r.json()["id"])
        assert job["status"] == "succeeded", job
        bge = next(m for m in admin.get("/api/admin/models").json() if m["id"] == "bge-m3")
        assert bge["benchmark"]["latest"]["results"]["texts_per_s"] > 0
        r = admin.put("/api/admin/models/bge-m3/default")
        assert r.status_code == 200 and r.json()["default_for_task"] is True
    else:
        print("bge-m3 is not installed on this server; the benchmark was not exercised")

    # ---------------------------------------------------------------- daily token allowance applies to evaluations
    r = admin.put(f"/api/admin/users/{alice_id}/quotas", json={"daily_tokens": 1})
    assert r.status_code == 200, r.text
    r = alice.post(
        f"/api/workspaces/{ws}/evals/runs", json={"dataset_id": ds["id"], "target": {"type": "chat"}}
    )
    assert r.status_code == 429, r.text
    assert admin.put(f"/api/admin/users/{alice_id}/quotas", json={}).status_code == 200

    # ---------------------------------------------------------------- audit trail
    actions = {a["action"] for a in admin.get("/api/admin/audit", params={"limit": 500}).json()}
    assert {"eval.run_start", "eval.dataset_import", "admin.quota_defaults", "admin.usage_export"} <= actions

    # ---------------------------------------------------------------- cleanup by the owner
    assert alice.delete(f"/api/evals/runs/{run_agent['id']}").status_code == 204
    assert alice.delete(f"/api/evals/runs/{run2['id']}").status_code == 204
    assert alice.delete(f"/api/evals/datasets/{ds['id']}").status_code == 204
    assert alice.get(f"/api/evals/runs/{run1['id']}").status_code == 404
