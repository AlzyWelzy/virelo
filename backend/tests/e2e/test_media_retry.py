# SPDX-License-Identifier: AGPL-3.0-or-later
"""A 4-image job survives the worker being killed after its first image was stored: Temporal retries the job,
the retry reuses the stored image instead of generating, storing and counting it again, and the job ends with
exactly four images and four images of usage.

Driven by `infrastructure/tests/durability.sh tests/e2e/test_media_retry.py`, which kills the worker while
this test waits. Skipped unless VIRELO_DURABILITY_TEST=1. Needs the GPU profile (ComfyUI).
"""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path

import pytest
from sqlalchemy import text

from tests.e2e.test_m1_flow import owner_db, reset_rate_limits, signup_and_activate  # noqa: F401
from tests.e2e.test_m2_flow import admin_client, wait_job

pytestmark = pytest.mark.skipif(
    os.environ.get("VIRELO_DURABILITY_TEST") != "1", reason="driven by durability.sh"
)
SIGNAL = Path(os.environ.get("VIRELO_DURABILITY_SIGNAL", "/app/tests/.run-started"))


def stored(db, job_id: str) -> list[tuple[str, str]]:
    """(slot, asset id) of every image stored for the job."""
    with db.begin() as c:
        rows = c.execute(
            text("select provenance->>'job_slot', id::text from assets where job_id = :j order by 1, 2"),
            {"j": job_id},
        ).all()
    return [(r[0], r[1]) for r in rows]


def activity_attempts(workflow_id: str) -> list[int]:
    async def run():
        from virelo.temporal_client import get_client

        history = await (await get_client()).get_workflow_handle(workflow_id).fetch_history()
        return [
            e.activity_task_started_event_attributes.attempt
            for e in history.events
            if e.HasField("activity_task_started_event_attributes")
        ]

    return asyncio.run(run())


def test_image_job_retry_reuses_stored_images(owner_db):  # noqa: F811
    admin = admin_client(owner_db)
    _, u = signup_and_activate(owner_db, admin, "mediaretry")
    ws = u.get("/api/auth/me").json()["workspaces"][0]["id"]
    r = u.post(
        f"/api/workspaces/{ws}/jobs",
        json={
            "kind": "image.generate",
            "input": {
                "prompt": "a lighthouse in fog, watercolour",
                "width": 1024,
                "height": 1024,
                "seed": 7,
                "count": 4,
            },
        },
    )
    assert r.status_code == 201, r.text
    job_id = r.json()["id"]
    deadline = time.time() + 600
    while time.time() < deadline and not stored(owner_db, job_id):
        time.sleep(0.5)
    first = stored(owner_db, job_id)
    assert first and len(first) < 4, f"expected the first image only, got {first}"
    SIGNAL.write_text(job_id)  # the harness kills the worker now, then starts it again

    j = wait_job(u, job_id, timeout=900)
    assert j["status"] == "succeeded", j
    after = stored(owner_db, job_id)
    assert [s for s, _ in after] == ["0", "1", "2", "3"], after  # one image per slot, no duplicates
    assert set(first) <= set(after), "the images stored before the kill were reused, not made again"
    assert sorted(j["output"]["asset_ids"]) == sorted(a for _, a in after)
    with owner_db.begin() as c:
        images = c.execute(
            text("select coalesce(sum(quantity), 0) from usage_events where job_id = :j and kind = 'images'"),
            {"j": job_id},
        ).scalar_one()
        wf = c.execute(text("select workflow_id from jobs where id = :j"), {"j": job_id}).scalar_one()
    assert images == 4, f"usage counted {images} images"
    attempts = activity_attempts(wf)
    assert max(attempts) >= 2, f"the job was not retried (activity attempts {attempts})"
