# SPDX-License-Identifier: AGPL-3.0-or-later
"""Hands a throwaway account to `infrastructure/tests/sdk-live.sh`, which runs the Python SDK's live tests in a
throwaway container.

Skipped unless VIRELO_E2E_HANDOFF is set; sdk-live.sh sets it and mounts the hand-off directory at /handoff.
One user with an API key, a models-only key and a ready coding project (from the python template). Writes /handoff/live.json and
waits for /handoff/done; the user and everything it owns are removed afterwards like every other e2e account.
"""

from __future__ import annotations

import os
import time

import pytest

from tests.e2e.test_client_keys import HANDOFF, _write
from tests.e2e.test_coding import wait_job
from tests.e2e.test_gateway import new_key, wait_key_cache
from tests.e2e.test_m1_flow import owner_db, reset_rate_limits, signup_and_activate  # noqa: F401  (fixtures)
from tests.e2e.test_m2_flow import admin_client

pytestmark = pytest.mark.skipif(not os.environ.get("VIRELO_E2E_HANDOFF"), reason="run by sdk-live.sh")


def test_sdk_handoff(owner_db):  # noqa: F811
    owner = HANDOFF.stat()
    admin = admin_client(owner_db)
    _, user = signup_and_activate(owner_db, admin, "sdk")
    ws = user.get("/api/auth/me").json()["workspaces"][0]["id"]
    r = user.post(
        f"/api/workspaces/{ws}/code/projects",
        json={"name": "sdk-live", "source": {"type": "template", "template": "python"}},
    )
    assert r.status_code == 201, r.text
    proj = r.json()
    assert wait_job(user, proj["job"]["id"])["status"] == "succeeded"
    key = new_key(user, name="sdk-live")
    models_key = new_key(user, name="sdk-live-models", kind="inference")
    wait_key_cache()
    _write("live.json", {"key": key, "models_key": models_key, "project": proj["id"], "workspace": ws}, owner)
    deadline = time.time() + int(os.environ.get("VIRELO_E2E_HANDOFF_TIMEOUT", "14400"))
    while not (HANDOFF / "done").exists():
        assert time.time() < deadline, "sdk-live.sh did not finish in time"
        time.sleep(2)
    (HANDOFF / "live.json").unlink(missing_ok=True)
