# SPDX-License-Identifier: AGPL-3.0-or-later
"""End-to-end test of bring-your-own-key external AI providers (docs/EXTERNAL_PROVIDERS.md) on a running stack.

Run with:  infrastructure/tests/e2e.sh tests/e2e/test_byok.py

No external provider is ever contacted and no real key is used. The "external" provider is an OpenAI-compatible
provider pointed at the stack's own model server (VIRELO_LLM_BASE_URL, normally http://llm:8000/v1, which does
not check keys), so the whole external path runs: the installation switch, the SSRF guard with the
administrator's explicit private-host allowance, the encrypted key, the background key test, the per-conversation
choice, the acknowledgement, the Temporal turn on the chosen model and the usage record. The test restores the
installation's External AI setting afterwards and removes its throwaway accounts (@example.com).
"""

from __future__ import annotations

import json
import time
import uuid
from urllib.parse import urlsplit

import pytest
from sqlalchemy import text

from tests.e2e.test_m1_flow import (  # noqa: F401  (fixtures)
    owner_db,
    reset_rate_limits,
    signup_and_activate,
)
from tests.e2e.test_m2_flow import admin_client, wait_job
from virelo.config import get_settings

# Made up for this test; the stack's model server does not check keys. Never a real provider key.
FAKE_KEY = f"e2e-not-a-real-key-{uuid.uuid4().hex}"
FAKE_KEY_2 = f"e2e-rotated-not-real-{uuid.uuid4().hex}"
LLM = get_settings().llm_base_url.rstrip("/")


def _host_port(url: str) -> str:
    u = urlsplit(url)
    return f"{u.hostname}:{u.port or (443 if u.scheme == 'https' else 80)}"


def follow(c, run_id: str, timeout: float = 600) -> list[dict]:
    events: list[dict] = []
    deadline = time.time() + timeout
    while time.time() < deadline:
        with c.stream("GET", f"/api/runs/{run_id}/events", timeout=timeout) as s:
            for line in s.iter_lines():
                if line.startswith("data: "):
                    ev = json.loads(line[6:])
                    events.append(ev)
                    if ev["type"] == "done":
                        return events
    raise AssertionError(f"run {run_id} did not finish: {events[-5:]}")


def no_key(*responses) -> None:
    for r in responses:
        body = r.text
        assert FAKE_KEY not in body and FAKE_KEY_2 not in body, f"a key was returned by {r.request.url}"


@pytest.fixture(scope="module")
def admin(owner_db):  # noqa: F811
    """The superadmin, with the installation's External AI setting restored afterwards (it starts switched off
    for this test whatever it was)."""
    a = admin_client(owner_db)
    original = a.get("/api/admin/external-ai").json()
    a.put("/api/admin/external-ai", json={"enabled": False, "allowed_kinds": original["allowed_kinds"],
                                          "private_hosts": original["private_hosts"]})  # fmt: skip
    yield a
    r = a.put(
        "/api/admin/external-ai",
        json={k: original[k] for k in ("enabled", "allowed_kinds", "private_hosts")},
    )
    assert r.status_code == 200, r.text


def test_byok_flow(owner_db, admin):  # noqa: F811
    _, alice = signup_and_activate(owner_db, admin, "byok-alice")
    _, bob = signup_and_activate(owner_db, admin, "byok-bob")
    carol_email, carol = signup_and_activate(owner_db, admin, "byok-carol")
    ws = alice.get("/api/auth/me").json()["workspaces"][0]["id"]
    bob_ws = bob.get("/api/auth/me").json()["workspaces"][0]["id"]
    r = alice.post(f"/api/workspaces/{ws}/members", json={"email": carol_email, "role": "viewer"})
    assert r.status_code in (200, 201), r.text
    conv = alice.post(f"/api/workspaces/{ws}/conversations", json={}).json()

    # ------------------------------------------------------------ off by default: nothing external is reachable
    st = alice.get("/api/external-ai/status").json()
    assert st["enabled"] is False and st["allowed_kinds"] == [] and st["acknowledged"] is False
    r = alice.post(
        f"/api/workspaces/{ws}/ai-providers",
        json={"kind": "openai_compatible", "name": "Lab", "base_url": LLM, "api_key": FAKE_KEY},
    )
    assert r.status_code == 409 and r.json()["detail"]["code"] == "external_ai_disabled", r.text
    listing = alice.get(f"/api/workspaces/{ws}/ai-providers").json()
    assert listing["enabled"] is False and listing["providers"] == []
    models = alice.get(f"/api/workspaces/{ws}/ai-models").json()
    assert models["models"] == [] and models["local"]["external"] is False

    # ------------------------------------------------------------ the administrator switches it on
    r = admin.put("/api/admin/external-ai", json={"enabled": True, "allowed_kinds": ["openai_compatible", "openai"],
                                                   "private_hosts": []})  # fmt: skip
    assert r.status_code == 200 and r.json()["enabled"] is True, r.text
    assert alice.get("/api/external-ai/status").json()["allowed_kinds"] == ["openai_compatible", "openai"]
    # a kind the administrator does not allow
    r = alice.post(
        f"/api/workspaces/{ws}/ai-providers", json={"kind": "anthropic", "name": "A", "api_key": FAKE_KEY}
    )
    assert r.status_code == 409 and r.json()["detail"]["code"] == "external_ai_kind_not_allowed", r.text
    # the stack's own model server is a private address: refused until the administrator allows that host
    r = alice.post(
        f"/api/workspaces/{ws}/ai-providers",
        json={"kind": "openai_compatible", "name": "Lab", "base_url": LLM, "api_key": FAKE_KEY},
    )
    assert r.status_code == 422 and "External AI" in r.json()["detail"], r.text
    https = LLM.replace("http://", "https://", 1)
    r = alice.post(
        f"/api/workspaces/{ws}/ai-providers",
        json={"kind": "openai_compatible", "name": "Lab", "base_url": https, "api_key": FAKE_KEY},
    )
    assert r.status_code == 422 and "private or internal" in r.json()["detail"], r.text
    r = admin.put("/api/admin/external-ai", json={"enabled": True, "allowed_kinds": ["openai_compatible", "openai"],
                                                   "private_hosts": [_host_port(LLM)]})  # fmt: skip
    assert r.status_code == 200 and r.json()["private_hosts"] == [_host_port(LLM)], r.text

    # ------------------------------------------------------------ the owner adds the provider; the key never comes back
    r = alice.post(
        f"/api/workspaces/{ws}/ai-providers",
        json={"kind": "openai_compatible", "name": "Lab", "base_url": LLM, "api_key": FAKE_KEY},
    )
    assert r.status_code == 201, r.text
    prov = r.json()
    assert prov["key_set"] is True and prov["key_hint"] == f"…{FAKE_KEY[-4:]}" and "api_key" not in prov
    pid = prov["id"]
    # a fixed provider takes no base URL (it could otherwise redirect the key)
    r = alice.post(
        f"/api/workspaces/{ws}/ai-providers",
        json={"kind": "openai", "name": "O", "base_url": "https://attacker.example/v1", "api_key": FAKE_KEY},
    )
    assert r.status_code == 422, r.text
    # test the key in the background: lists the server's models
    r = alice.post(f"/api/ai-providers/{pid}/test", json={})
    assert r.status_code == 202, r.text
    job = wait_job(alice, r.json()["job"]["id"], timeout=300)
    assert job["status"] == "succeeded", job
    prov = next(
        p for p in alice.get(f"/api/workspaces/{ws}/ai-providers").json()["providers"] if p["id"] == pid
    )
    assert prov["status"] == "ok" and prov["available_models"], prov
    model_name = (
        get_settings().llm_model
        if get_settings().llm_model in prov["available_models"]
        else (prov["available_models"][0])
    )
    r = alice.post(f"/api/ai-providers/{pid}/models", json={"model": model_name, "label": "Lab model"})
    assert r.status_code == 201, r.text
    mid = r.json()["id"]
    # a tiny request with the chosen model, as the owner's "Test" button does
    r = alice.post(f"/api/ai-providers/{pid}/test", json={"model": model_name})
    job = wait_job(alice, r.json()["job"]["id"], timeout=300)
    assert job["status"] == "succeeded", job
    # rotate the key: the hint changes, the key is still never returned
    r = alice.patch(f"/api/ai-providers/{pid}", json={"api_key": FAKE_KEY_2})
    assert r.status_code == 200 and r.json()["key_hint"] == f"…{FAKE_KEY_2[-4:]}", r.text
    no_key(
        r,
        alice.get(f"/api/workspaces/{ws}/ai-providers"),
        alice.get(f"/api/workspaces/{ws}/ai-models"),
        alice.get(f"/api/jobs/{job['id']}"),
        admin.get("/api/admin/external-ai"),
    )
    with owner_db.begin() as c:
        stored = c.execute(
            text("select key_enc from ext_ai_providers where id = :i"), {"i": pid}
        ).scalar_one()
        audits = (
            c.execute(
                text(
                    "select details::text from audit_log where workspace_id = :w and action like 'external_ai.%'"
                ),
                {"w": ws},
            )
            .scalars()
            .all()
        )
    assert stored and FAKE_KEY_2.encode() not in bytes(stored), "the key is stored in plain text"
    assert audits and not any(FAKE_KEY in a or FAKE_KEY_2 in a for a in audits)

    # ------------------------------------------------------------ a chat turn on the external model
    r = alice.put(f"/api/conversations/{conv['id']}/model", json={"model": mid})
    assert r.status_code == 200, r.text
    eff = r.json()["effective"]
    assert eff["external"] is True and eff["source"] == "conversation" and eff["provider"] == "Lab"
    # nothing leaves before the user acknowledged once
    r = alice.post(f"/api/conversations/{conv['id']}/messages", json={"content": "Reply with the word PONG."})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "external_ai_ack_required", r.text
    assert alice.post("/api/external-ai/acknowledge").json() == {"acknowledged": True}
    r = alice.post(f"/api/conversations/{conv['id']}/messages", json={"content": "Reply with the word PONG."})
    assert r.status_code == 201, r.text
    run = r.json()["run"]
    assert run["model"] == f"ext:openai_compatible:{model_name}"
    events = follow(alice, run["id"])
    assert alice.get(f"/api/runs/{run['id']}").json()["status"] == "succeeded", events[-3:]
    answer = [
        m
        for m in alice.get(f"/api/conversations/{conv['id']}").json()["messages"]
        if m["role"] == "assistant"
    ]
    assert answer and answer[-1]["content"].strip(), answer
    # usage is recorded under the external model's label
    with owner_db.begin() as c:
        used = c.execute(
            text("select coalesce(sum(quantity), 0) from usage_events where workspace_id = :w and run_id = :r "
                 "and kind = 'llm_tokens' and model = :m"),
            {"w": ws, "r": run["id"], "m": f"ext:openai_compatible:{model_name}"},
        ).scalar_one()  # fmt: skip
    assert used > 0
    stats = admin.get("/api/admin/external-ai").json()["stats"]
    assert stats["providers_by_kind"].get("openai_compatible", 0) >= 1
    assert any(t["model"] == f"ext:openai_compatible:{model_name}" for t in stats["tokens_30d"])

    # ------------------------------------------------------------ other workspaces cannot see or use it
    assert bob.get(f"/api/workspaces/{ws}/ai-providers").status_code == 404
    assert bob.get(f"/api/workspaces/{ws}/ai-models").status_code == 404
    assert bob.patch(f"/api/ai-providers/{pid}", json={"name": "mine"}).status_code == 404
    assert bob.post(f"/api/ai-providers/{pid}/test", json={}).status_code == 404
    assert bob.post(f"/api/ai-providers/{pid}/models", json={"model": "x"}).status_code == 404
    assert bob.delete(f"/api/ai-models/{mid}").status_code == 404
    assert bob.get(f"/api/conversations/{conv['id']}/model").status_code == 404
    assert bob.get(f"/api/workspaces/{bob_ws}/ai-providers").json()["providers"] == []
    bob_conv = bob.post(f"/api/workspaces/{bob_ws}/conversations", json={}).json()
    r = bob.put(f"/api/conversations/{bob_conv['id']}/model", json={"model": mid})
    assert r.status_code == 409, r.text  # not a model of bob's workspace
    r = bob.put(f"/api/workspaces/{bob_ws}/ai-settings", json={"default_model_id": mid})
    assert r.status_code == 409, r.text

    # ------------------------------------------------------------ viewers see the models but configure nothing
    listing = carol.get(f"/api/workspaces/{ws}/ai-providers")
    assert listing.status_code == 200 and listing.json()["can_manage"] is False
    no_key(listing)
    r = carol.post(f"/api/workspaces/{ws}/ai-providers",
                   json={"kind": "openai", "name": "Mine", "api_key": FAKE_KEY})  # fmt: skip
    assert r.status_code == 403, r.text
    assert carol.patch(f"/api/ai-providers/{pid}", json={"api_key": FAKE_KEY}).status_code == 403
    assert carol.delete(f"/api/ai-providers/{pid}").status_code == 403
    assert carol.post(f"/api/ai-providers/{pid}/test", json={}).status_code == 403
    assert carol.put(f"/api/workspaces/{ws}/ai-settings", json={"default_model_id": mid}).status_code == 403
    assert carol.put(f"/api/conversations/{conv['id']}/model", json={"model": "local"}).status_code == 403

    # ------------------------------------------------------------ workspace default
    r = alice.put(f"/api/workspaces/{ws}/ai-settings", json={"default_model_id": mid})
    assert r.status_code == 200, r.text
    conv2 = alice.post(f"/api/workspaces/{ws}/conversations", json={}).json()
    eff = alice.get(f"/api/conversations/{conv2['id']}/model").json()["effective"]
    assert eff["external"] is True and eff["source"] == "workspace"

    # ------------------------------------------------------------ switched off: refused clearly, keys kept but inert
    r = admin.put("/api/admin/external-ai", json={"enabled": False, "allowed_kinds": ["openai_compatible", "openai"],
                                                   "private_hosts": [_host_port(LLM)]})  # fmt: skip
    assert r.status_code == 200 and r.json()["enabled"] is False
    # the conversation's explicit choice is refused, with the reason
    r = alice.post(f"/api/conversations/{conv['id']}/messages", json={"content": "again"})
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "external_model_unavailable" and "switched off" in detail["message"], detail
    # the workspace default falls back to the local model and says why
    model2 = alice.get(f"/api/conversations/{conv2['id']}/model").json()
    assert (
        model2["effective"]["external"] is False and "switched off" in model2["effective"]["fallback_reason"]
    )
    # providers are listed as unusable; their key stays stored (not deleted) but cannot be used or tested
    prov = alice.get(f"/api/workspaces/{ws}/ai-providers").json()["providers"][0]
    assert (
        prov["usable"] is False and "switched off" in prov["unavailable_reason"] and prov["key_set"] is True
    )
    r = alice.post(f"/api/ai-providers/{pid}/test", json={})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "external_ai_disabled", r.text
    r = alice.put(f"/api/conversations/{conv['id']}/model", json={"model": mid})
    assert r.status_code == 409, r.text
    # a key cannot be changed while off, but the provider can still be disabled or removed
    assert alice.patch(f"/api/ai-providers/{pid}", json={"api_key": FAKE_KEY}).status_code == 409
    assert alice.patch(f"/api/ai-providers/{pid}", json={"enabled": False}).status_code == 200
    # switching the conversation back to the local model works
    r = alice.put(f"/api/conversations/{conv['id']}/model", json={"model": "local"})
    assert r.status_code == 200 and r.json()["effective"]["external"] is False, r.text
    with owner_db.begin() as c:
        assert c.execute(
            text("select key_enc is not null from ext_ai_providers where id = :i"), {"i": pid}
        ).scalar_one()
    assert alice.delete(f"/api/ai-providers/{pid}").status_code == 204
