# SPDX-License-Identifier: AGPL-3.0-or-later
"""A chat run survives the worker being killed mid-run.

Driven by infrastructure/tests/durability.sh, which kills the worker container while this test waits.
Skipped unless VIRELO_DURABILITY_TEST=1.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import pyotp
import pytest

from .test_m1_flow import client, make_admin, owner_db, reset_rate_limits, signup_and_activate  # noqa: F401

pytestmark = pytest.mark.skipif(
    os.environ.get("VIRELO_DURABILITY_TEST") != "1", reason="driven by durability.sh"
)
SIGNAL = Path(os.environ.get("VIRELO_DURABILITY_SIGNAL", "/app/tests/.run-started"))


def test_run_survives_worker_kill(owner_db):  # noqa: F811
    from .test_m1_flow import PW

    a_email, secret = make_admin(owner_db)
    admin = client()
    admin.post("/api/auth/login", json={"email": a_email, "password": PW})
    assert admin.post("/api/auth/login/mfa", json={"code": pyotp.TOTP(secret).now()}).status_code == 200
    _, u = signup_and_activate(owner_db, admin, "durable")
    ws = u.get("/api/auth/me").json()["workspaces"][0]["id"]
    conv = u.post(f"/api/workspaces/{ws}/conversations", json={}).json()
    r = u.post(
        f"/api/conversations/{conv['id']}/messages",
        json={
            "content": "Use the calculate tool three separate times: 17*23, then 2**20, then 99999/7. "
            "Then write a 300-word explanation of how you got each answer."
        },
    )
    run_id = r.json()["run"]["id"]
    # Wait until the worker has picked it up, then tell the harness to kill the worker.
    for _ in range(120):
        if u.get(f"/api/runs/{run_id}").json()["status"] == "running":
            break
        time.sleep(0.5)
    SIGNAL.write_text(run_id)
    deadline = time.time() + 600
    status = None
    while time.time() < deadline:
        status = u.get(f"/api/runs/{run_id}").json()["status"]
        if status in ("succeeded", "failed", "cancelled"):
            break
        time.sleep(2)
    assert status == "succeeded", status
    msgs = u.get(f"/api/conversations/{conv['id']}").json()["messages"]
    assistant = [m for m in msgs if m["role"] == "assistant"]
    assert len(assistant) == 1, "exactly one answer saved (no duplicate after replay)"
    assert "391" in assistant[0]["content"]
