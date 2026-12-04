# SPDX-License-Identifier: AGPL-3.0-or-later
"""End-to-end test of the heavier media jobs: instruction-based image editing (FLUX.2 klein), text to video and
image to video (Wan 2.2 TI2V-5B). Kept small (a 0.25 MP edit, nine frames at 960x960, eight steps) so it runs in a
few minutes on one L4. Needs the GPU profile.

Run with:  infrastructure/tests/e2e.sh tests/e2e/test_media_heavy.py
"""

from __future__ import annotations

import csv
import io

from tests.e2e.test_m1_flow import (  # noqa: F401  (fixtures)
    client,
    owner_db,
    reset_rate_limits,
    signup_and_activate,
)
from tests.e2e.test_m2_flow import admin_client, wait_job
from tests.e2e.test_media import png_size, submit


def is_mp4(data: bytes) -> bool:
    return len(data) > 1024 and data[4:8] == b"ftyp"


def test_edit_and_video(owner_db):  # noqa: F811
    admin = admin_client(owner_db)
    _, alice = signup_and_activate(owner_db, admin, "alice")
    _, bob = signup_and_activate(owner_db, admin, "bob")
    ws = alice.get("/api/auth/me").json()["workspaces"][0]["id"]
    bob_ws = bob.get("/api/auth/me").json()["workspaces"][0]["id"]

    # A source image to work from.
    j = wait_job(
        alice,
        submit(
            alice,
            ws,
            "image.generate",
            {
                "prompt": "a white ceramic mug on a wooden table, studio photo",
                "width": 512,
                "height": 512,
                "seed": 7,
            },
        )["id"],
    )
    assert j["status"] == "succeeded", j
    src_id = j["output"]["asset_ids"][0]

    # --- image.edit: an instruction edit keeps lineage and provenance
    j = wait_job(
        alice,
        submit(
            alice,
            ws,
            "image.edit",
            {"image_asset_id": src_id, "prompt": "make the mug bright red", "megapixels": 0.25, "seed": 3},
        )["id"],
        timeout=1200,
    )
    assert j["status"] == "succeeded", j
    edit = alice.get(f"/api/assets/{j['output']['asset_ids'][0]}").json()
    assert edit["kind"] == "image" and edit["parent_id"] == src_id, edit
    assert edit["provenance"]["template"] == "flux2_klein_edit", edit["provenance"]
    assert any("flux-2-klein" in m for m in edit["provenance"]["models"]), edit["provenance"]
    w, h = png_size(alice.get(edit["url"]).content)
    assert 400 <= w <= 640 and 400 <= h <= 640, (w, h)  # about 0.25 MP, same aspect ratio
    # Another workspace cannot edit this image.
    j = wait_job(bob, submit(bob, bob_ws, "image.edit", {"image_asset_id": src_id, "prompt": "x"})["id"])
    assert j["status"] == "failed" and "does not exist in this workspace" in (j["error"] or ""), j

    # --- video.generate, text to video
    common = {"seconds": 1, "fps": 9, "steps": 8, "orientation": "square", "seed": 11}
    j = wait_job(
        alice,
        submit(alice, ws, "video.generate", {"prompt": "waves rolling onto a sandy beach", **common})["id"],
        timeout=2400,
    )
    assert j["status"] == "succeeded", j
    vid = alice.get(f"/api/assets/{j['output']['asset_ids'][0]}").json()
    assert vid["kind"] == "video" and vid["source"] == "generated" and vid["parent_id"] is None, vid
    assert vid["provenance"]["template"] == "wan22_ti2v_t2v", vid["provenance"]
    assert is_mp4(alice.get(vid["url"]).content)

    # --- video.generate, image to video: the clip's parent is the source image
    j = wait_job(
        alice,
        submit(
            alice,
            ws,
            "video.generate",
            {"prompt": "steam rises from the mug", "image_asset_id": src_id, **common},
        )["id"],
        timeout=2400,
    )
    assert j["status"] == "succeeded", j
    i2v = alice.get(f"/api/assets/{j['output']['asset_ids'][0]}").json()
    assert i2v["kind"] == "video" and i2v["parent_id"] == src_id, i2v
    assert i2v["provenance"]["template"] == "wan22_ti2v_i2v", i2v["provenance"]
    assert is_mp4(alice.get(i2v["url"]).content)

    # Video usage is metered in seconds of output (two clips of 9 frames at 9 fps), visible to the administrator.
    rows = list(
        csv.DictReader(
            io.StringIO(admin.get("/api/admin/usage.csv", params={"group": "workspace", "days": 1}).text)
        )
    )
    secs = sum(float(r["quantity"]) for r in rows if r["workspace_id"] == ws and r["kind"] == "video_seconds")
    assert abs(secs - 2.0) < 0.01, [r for r in rows if r["workspace_id"] == ws]
