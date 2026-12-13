# SPDX-License-Identifier: AGPL-3.0-or-later
"""Seed for infrastructure/tests/browser/run.sh, the browser checks of the coding IDE and the video editor: a user with a code project, three media
files and an empty video project. Accounts are left for the browser run (the e2e stale cleanup removes them)."""

import json
import subprocess
import tempfile
import time
from pathlib import Path

import pytest
from sqlalchemy import create_engine

from tests.e2e.test_m1_flow import reset_rate_limits, signup_and_activate  # noqa: F401
from tests.e2e.test_m2_flow import admin_client
from virelo.config import get_settings

OUT = Path("/app/tests/.pwui")


@pytest.fixture(scope="module")
def db():
    eng = create_engine(get_settings().database_owner_url)
    yield eng  # no cleanup: the browser run needs the account
    eng.dispose()


def ffmpeg(out: Path, *args: str) -> bytes:
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args, str(out)], check=True)
    return out.read_bytes()


def test_seed(db, reset_rate_limits):  # noqa: F811
    admin = admin_client(db)
    _, u = signup_and_activate(db, admin, "pwui")
    ws = u.get("/api/auth/me").json()["workspaces"][0]["id"]
    r = u.post(
        f"/api/workspaces/{ws}/code/projects",
        json={"name": "browser-ide", "source": {"type": "template", "template": "python"}},
    )
    assert r.status_code == 201, r.text
    pid, job = r.json()["id"], r.json()["job"]["id"]
    for _ in range(300):
        if u.get(f"/api/jobs/{job}").json()["status"] in ("succeeded", "failed"):
            break
        time.sleep(1)
    assert u.get(f"/api/code/projects/{pid}").json()["status"] == "ready"
    tmp = Path(tempfile.mkdtemp())
    media = {
        "red-clip.mp4": ffmpeg(
            tmp / "a.mp4",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=640x360:rate=25:duration=4",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=330:duration=4",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
        ),
        "blue-clip.mp4": ffmpeg(
            tmp / "b.mp4",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=640x360:rate=25:duration=4",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=4",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
        ),
        "music.wav": ffmpeg(tmp / "m.wav", "-f", "lavfi", "-i", "sine=frequency=220:duration=8"),
    }
    assets = {}
    for name, data in media.items():
        mime = "video/mp4" if name.endswith(".mp4") else "audio/wav"
        r = u.post(f"/api/workspaces/{ws}/assets", files={"file": (name, data, mime)})
        assert r.status_code in (200, 201), r.text
        assets[name] = r.json()["id"]
    r = u.post(f"/api/workspaces/{ws}/video-projects", json={"name": "Browser video", "brand_kit_id": None})
    assert r.status_code == 201, r.text
    OUT.mkdir(exist_ok=True)
    (OUT / "seed.json").write_text(
        json.dumps(
            {
                "cookie": u.cookies.get("virelo_session"),
                "ws": ws,
                "pid": pid,
                "vid": r.json()["id"],
                "assets": assets,
            }
        )
    )
