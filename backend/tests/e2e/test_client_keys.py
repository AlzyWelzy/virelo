# SPDX-License-Identifier: AGPL-3.0-or-later
"""Hands throwaway models keys to `infrastructure/tests/clients/clients.sh`, which runs third-party coding tools
against the gateway, and reports what the gateway recorded for each of them.

Skipped unless VIRELO_E2E_HANDOFF is set; clients.sh sets it and mounts the hand-off directory at /handoff.
One user, one models key per tool (named after it). Writes /handoff/keys.json, waits for /handoff/done, then
writes /handoff/requests.json (per tool: protocol, status, client name, requests, tool calls, tokens, errors).
The user and its keys and request log are removed afterwards like every other e2e account.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest
from sqlalchemy import text

from tests.e2e.test_gateway import new_key, wait_key_cache
from tests.e2e.test_m1_flow import owner_db, reset_rate_limits, signup_and_activate  # noqa: F401  (fixtures)
from tests.e2e.test_m2_flow import admin_client

HANDOFF = Path("/handoff")
pytestmark = pytest.mark.skipif(not os.environ.get("VIRELO_E2E_HANDOFF"), reason="run by clients.sh")


def _write(name: str, data: object, owner: os.stat_result) -> None:
    """Write atomically, owned by whoever owns the hand-off directory (the host user), readable only by them."""
    tmp = HANDOFF / f".{name}"
    tmp.write_text(json.dumps(data, indent=2))
    os.chown(tmp, owner.st_uid, owner.st_gid)
    os.chmod(tmp, 0o600)
    tmp.rename(HANDOFF / name)


def test_client_keys(owner_db):  # noqa: F811
    names = [n for n in os.environ.get("VIRELO_E2E_CLIENTS", "").split(",") if n]
    assert names, "VIRELO_E2E_CLIENTS lists no clients"
    owner = HANDOFF.stat()
    admin = admin_client(owner_db)
    email, user = signup_and_activate(owner_db, admin, "clients")
    keys = {n: new_key(user, name=f"client-{n}", kind="inference") for n in names}
    wait_key_cache()
    _write("keys.json", keys, owner)
    deadline = time.time() + int(os.environ.get("VIRELO_E2E_HANDOFF_TIMEOUT", "14400"))
    while not (HANDOFF / "done").exists():
        assert time.time() < deadline, "clients.sh did not finish in time"
        time.sleep(2)
    (HANDOFF / "keys.json").unlink()
    time.sleep(5)  # the request log is written after each response ends
    with owner_db.begin() as c:
        rows = c.execute(
            text("""select k.name, r.protocol, r.alias, r.status_code, r.client, count(*) as requests,
                           coalesce(sum(r.tool_calls), 0) as tool_calls,
                           coalesce(sum(r.prompt_tokens), 0) as prompt_tokens,
                           coalesce(sum(r.completion_tokens), 0) as completion_tokens,
                           string_agg(distinct nullif(r.error, ''), ' | ') as errors
                      from gateway_requests r join api_keys k on k.id = r.key_id
                      join users u on u.id = r.user_id
                     where u.email = :e
                     group by 1, 2, 3, 4, 5 order by 1, 2, 3, 4"""),
            {"e": email},
        ).mappings()
        report: dict[str, list[dict]] = {n: [] for n in names}
        for r in rows:
            report[r["name"].removeprefix("client-")].append({k: v for k, v in r.items() if k != "name"})
    _write("requests.json", report, owner)
