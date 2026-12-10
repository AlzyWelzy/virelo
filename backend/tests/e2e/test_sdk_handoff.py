# SPDX-License-Identifier: AGPL-3.0-or-later
"""Hands a throwaway account to `infrastructure/tests/sdk-live.sh`, which runs the Python SDK's live tests in a
throwaway container.

Skipped unless VIRELO_E2E_HANDOFF is set; sdk-live.sh sets it and mounts the hand-off directory at /handoff.
One user with an API key, a models-only key and a ready coding project (from the python template), and with
VIRELO_E2E_HANDOFF_USERS=N, N-1 more users with a models-only key each (gateway-load.sh). Writes /handoff/live.json and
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
from virelo.config import get_settings

pytestmark = pytest.mark.skipif(not os.environ.get("VIRELO_E2E_HANDOFF"), reason="run by sdk-live.sh")


def _clear_limits() -> None:
    """What the reset_rate_limits fixture does, between sign-ups."""
    import redis

    r = redis.from_url(get_settings().valkey_url)
    for k in r.scan_iter("rl:*"):
        r.delete(k)
    r.close()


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
    # gateway-load.sh asks for more users, each with a models-only key, to load the gateway as several people.
    load_keys = [models_key]
    for i in range(int(os.environ.get("VIRELO_E2E_HANDOFF_USERS", "1")) - 1):
        _clear_limits()  # sign-ups are limited per address, and every test sign-up comes from one
        _, other = signup_and_activate(owner_db, admin, f"load{i}")
        load_keys.append(new_key(other, name="gateway-load", kind="inference"))
    wait_key_cache()
    live = {
        "key": key,
        "models_key": models_key,
        "project": proj["id"],
        "workspace": ws,
        "load_keys": load_keys,
    }
    _write("live.json", live, owner)
    deadline = time.time() + int(os.environ.get("VIRELO_E2E_HANDOFF_TIMEOUT", "14400"))
    while not (HANDOFF / "done").exists():
        assert time.time() < deadline, "sdk-live.sh did not finish in time"
        time.sleep(2)
    (HANDOFF / "live.json").unlink(missing_ok=True)
