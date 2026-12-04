# SPDX-License-Identifier: AGPL-3.0-or-later
"""End-to-end test of the creative pipeline against a running stack: brand kit (logo, font), a 3-clip timeline
with a crossfade, a voice-over, text and burned-in subtitles rendered to two platform presets, a template
project, platform limits, image branding, viewer and cross-workspace isolation.

Test media is generated with FFmpeg (lavfi testsrc/sine), not with GPU models, so it runs in CPU mode too.

Run with:  infrastructure/tests/e2e.sh tests/e2e/test_creative.py
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from tests.e2e.test_m1_flow import (  # noqa: F401  (fixtures)
    client,
    owner_db,
    reset_rate_limits,
    signup_and_activate,
)
from tests.e2e.test_m2_flow import admin_client, wait_job

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg in the test image")

SRT = """1
00:00:00,300 --> 00:00:02,000
Welcome to the {\\b1}Virelo{\\b0} demo

2
00:00:02,200 --> 00:00:04,500
Three clips, one voice-over
"""
FONT = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")


def ffmpeg(out: Path, *args: str) -> bytes:
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args, str(out)], check=True)
    return out.read_bytes()


def ffprobe(data: bytes) -> dict:
    with tempfile.NamedTemporaryFile(suffix=".mp4") as f:
        f.write(data)
        f.flush()
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type,codec_name,width,height",
             "-of", "json", f.name], capture_output=True, text=True, check=True,
        ).stdout  # fmt: skip
    return json.loads(out)


def upload(c, ws: str, name: str, data: bytes, mime: str = "application/octet-stream") -> dict:
    r = c.post(f"/api/workspaces/{ws}/assets", files={"file": (name, data, mime)})
    assert r.status_code == 201, r.text
    return r.json()


def make_media(tmp: Path) -> dict[str, bytes]:
    return {
        "clip1.mp4": ffmpeg(tmp / "clip1.mp4", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=25:duration=3",
                            "-f", "lavfi", "-i", "sine=frequency=330:duration=3", "-c:v", "libx264",
                            "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest"),
        "clip2.mp4": ffmpeg(tmp / "clip2.mp4", "-f", "lavfi", "-i", "testsrc2=size=360x640:rate=30:duration=3",
                            "-c:v", "libx264", "-pix_fmt", "yuv420p"),
        "slide.png": ffmpeg(tmp / "slide.png", "-f", "lavfi", "-i", "smptebars=size=800x800", "-frames:v", "1"),
        "voice.wav": ffmpeg(tmp / "voice.wav", "-f", "lavfi", "-i", "sine=frequency=880:duration=5"),
        "logo.png": ffmpeg(tmp / "logo.png", "-f", "lavfi", "-i", "color=c=white:size=240x80", "-frames:v", "1"),
    }  # fmt: skip


def test_creative_flow(owner_db):  # noqa: F811  (fixture imported above)
    admin = admin_client(owner_db)
    _, alice = signup_and_activate(owner_db, admin, "alice")
    bob_email, bob = signup_and_activate(owner_db, admin, "bob")
    ws = alice.get("/api/auth/me").json()["workspaces"][0]["id"]
    bob_ws = bob.get("/api/auth/me").json()["workspaces"][0]["id"]

    kinds = {k["kind"]: k for k in alice.get("/api/jobs/kinds").json()}
    assert kinds["video.render"]["queue"] == "cpu-media" and kinds["video.render"]["available"]
    presets = {p["key"]: p for p in alice.get("/api/creative/presets").json()["presets"]}
    assert presets["vertical"]["width"] == 1080 and presets["instagram_feed"]["max_seconds"] == 60

    with tempfile.TemporaryDirectory() as d:
        media = make_media(Path(d))
    a = {name: upload(alice, ws, name, data) for name, data in media.items()}
    a["subs.srt"] = upload(alice, ws, "subs.srt", SRT.encode(), "text/plain")
    assert a["clip1.mp4"]["kind"] == "video" and a["voice.wav"]["kind"] == "audio"
    assert a["subs.srt"]["kind"] == "document"

    # --- brand kit: logo, palette, caption style, watermark; a font upload is validated
    r = alice.post(
        f"/api/workspaces/{ws}/brand-kits",
        json={
            "name": "Acme",
            "style": {
                "palette": [{"name": "Acme orange", "hex": "#FF6A00", "role": "primary"}],
                "tone_of_voice": "Friendly and direct.",
                "visual_style": "bold flat colours",
                "caption_style": {"text_color": "#FFFF00", "background": True, "size": "l"},
                "watermark": {"position": "top-right", "opacity": 0.7},
            },
            "logo_light_asset_id": a["logo.png"]["id"],
        },
    )
    assert r.status_code == 201, r.text
    kit = r.json()
    assert kit["is_default"] is True  # the first kit of a workspace becomes its default
    r = alice.post(
        f"/api/brand-kits/{kit['id']}/fonts", files={"file": ("evil.ttf", b"<script>", "font/ttf")}
    )
    assert r.status_code == 400
    if FONT.is_file():
        r = alice.post(
            f"/api/brand-kits/{kit['id']}/fonts",
            files={"file": ("DejaVuSans-Bold.ttf", FONT.read_bytes(), "font/ttf")},
            data={"role": "caption"},
        )
        assert r.status_code == 201, r.text
        assert r.json()["kit"]["fonts"][0]["family"] == "DejaVu Sans"
    # a kit cannot point at a file of the wrong kind
    r = alice.patch(f"/api/brand-kits/{kit['id']}", json={"logo_dark_asset_id": a["voice.wav"]["id"]})
    assert r.status_code == 400

    # --- a 3-clip timeline with a crossfade, voice-over, text and burned-in subtitles
    timeline = {
        "clips": [
            {"id": "c1", "asset_id": a["clip1.mp4"]["id"], "in_s": 0.5},
            {
                "id": "c2",
                "asset_id": a["clip2.mp4"]["id"],
                "transition": {"type": "crossfade", "duration_s": 0.5},
            },
            {"id": "c3", "asset_id": a["slide.png"]["id"], "duration_s": 2},
        ],
        "audio": [{"id": "vo", "asset_id": a["voice.wav"]["id"], "role": "voiceover", "start_s": 0.2}],
        "overlays": [{"id": "t1", "text": "Virelo 'demo'; [x]", "start_s": 0, "end_s": 2, "position": "top"}],
        "captions": {"asset_id": a["subs.srt"]["id"], "mode": "burn"},
    }
    r = alice.post(f"/api/workspaces/{ws}/video-projects", json={"name": "Demo", "timeline": timeline})
    assert r.status_code == 201, r.text
    proj = r.json()
    assert proj["brand_kit_id"] == kit["id"] and proj["problems"] == [] and proj["revision"] == 1
    r = alice.patch(f"/api/video-projects/{proj['id']}", json={"name": "Demo video", "revision": 1})
    assert r.status_code == 200 and r.json()["revision"] == 2
    r = alice.patch(f"/api/video-projects/{proj['id']}", json={"name": "stale", "revision": 1})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "revision_conflict"

    r = alice.post(f"/api/video-projects/{proj['id']}/render", json={"presets": ["vertical", "square"]})
    assert r.status_code == 201, r.text
    jobs = r.json()["jobs"]
    assert [j["input"]["preset"] for j in jobs] == ["vertical", "square"] and all(
        j["queue"] == "cpu-media" for j in jobs
    )
    expected = 2.5 + 3 - 0.5 + 2  # clip 1 from 0.5 s, clip 2 with a 0.5 s crossfade, the still for 2 s
    sizes = {"vertical": (1080, 1920), "square": (1080, 1080)}
    for j in jobs:
        j = wait_job(alice, j["id"], timeout=900)
        assert j["status"] == "succeeded", j
        out = alice.get(f"/api/assets/{j['output']['asset_ids'][0]}").json()
        assert out["kind"] == "video" and out["mime"] == "video/mp4" and out["source"] == "generated"
        assert out["parent_id"] == a["clip1.mp4"]["id"] and out["job_id"] == j["id"]
        prov = out["provenance"]
        assert (
            prov["generator"] == "ffmpeg"
            and prov["brand_kit_id"] == kit["id"]
            and prov["project_id"] == proj["id"]
        )
        used = {(x["asset_id"], x["role"]) for x in prov["inputs"]}
        for name, role in (("clip1.mp4", "clip"), ("clip2.mp4", "clip"), ("slide.png", "clip"),
                           ("voice.wav", "voiceover"), ("subs.srt", "captions:burn"), ("logo.png", "watermark")):  # fmt: skip
            assert (a[name]["id"], role) in used, (name, prov["inputs"])
        info = ffprobe(alice.get(out["url"]).content)
        streams = {s["codec_type"]: s for s in info["streams"]}
        assert set(streams) == {"video", "audio"}  # burned in: no subtitle track
        assert streams["video"]["codec_name"] == "h264" and streams["audio"]["codec_name"] == "aac"
        assert (streams["video"]["width"], streams["video"]["height"]) == sizes[j["input"]["preset"]]
        assert abs(float(info["format"]["duration"]) - expected) < 0.3, info
    renders = alice.get(f"/api/video-projects/{proj['id']}/renders").json()
    assert {r["id"] for r in renders} >= {j["id"] for j in jobs}

    # --- a project from a built-in template, soft subtitles, draft size
    r = alice.post(
        f"/api/workspaces/{ws}/video-projects",
        json={"name": "Talk", "template_id": "builtin:talking-head-captions", "preset": "draft",
              "fills": {"camera": a["clip1.mp4"]["id"], "subtitles": a["subs.srt"]["id"]},
              "texts": {"speaker_name": "Ada"}, "brand_kit_id": None},
    )  # fmt: skip
    assert r.status_code == 201, r.text
    talk = r.json()
    assert talk["problems"] == [] and talk["template_ref"] == "builtin:talking-head-captions"
    assert talk["timeline"]["overlays"][0]["text"] == "Ada" and talk["brand_kit_id"] is None
    tl = talk["timeline"]
    tl["captions"]["mode"] = "soft"
    assert alice.patch(f"/api/video-projects/{talk['id']}", json={"timeline": tl}).status_code == 200
    j = alice.post(f"/api/video-projects/{talk['id']}/render", json={"quality": "draft"}).json()["jobs"][0]
    j = wait_job(alice, j["id"], timeout=600)
    assert j["status"] == "succeeded", j
    info = ffprobe(alice.get(f"/api/assets/{j['output']['asset_ids'][0]}/content").content)
    assert [s["codec_name"] for s in info["streams"]] == ["h264", "aac", "mov_text"]
    # an unfilled template cannot be rendered
    r = alice.post(
        f"/api/workspaces/{ws}/video-projects", json={"name": "Empty", "template_id": "builtin:slideshow"}
    )
    assert r.status_code == 201 and r.json()["problems"]
    assert alice.post(f"/api/video-projects/{r.json()['id']}/render", json={}).status_code == 400

    # --- platform limits: 70 s is too long for the Instagram feed (60 s) unless trimming is allowed
    long_tl = {"clips": [{"asset_id": a["slide.png"]["id"], "duration_s": 70}]}
    p = alice.post(f"/api/workspaces/{ws}/video-projects", json={"name": "Long", "timeline": long_tl}).json()
    j = alice.post(f"/api/video-projects/{p['id']}/render", json={"presets": ["instagram_feed"]}).json()[
        "jobs"
    ][0]
    j = wait_job(alice, j["id"])
    assert j["status"] == "failed" and "at most 60 s" in j["error"], j

    # --- the brand logo on an image (CPU job), with lineage
    j = alice.post(
        f"/api/workspaces/{ws}/jobs",
        json={
            "kind": "image.brand",
            "input": {"image_asset_id": a["slide.png"]["id"], "brand_kit_id": kit["id"]},
        },
    ).json()
    j = wait_job(alice, j["id"])
    assert j["status"] == "succeeded", j
    branded = alice.get(f"/api/assets/{j['output']['asset_ids'][0]}").json()
    assert branded["parent_id"] == a["slide.png"]["id"] and branded["provenance"]["brand_kit_id"] == kit["id"]

    # --- image.generate with the brand kit (GPU installs only)
    if kinds["image.generate"]["available"]:
        j = alice.post(
            f"/api/workspaces/{ws}/jobs",
            json={"kind": "image.generate", "input": {"prompt": "a coffee cup on a desk", "width": 512, "height": 512,
                                                       "brand_kit_id": kit["id"]}},
        ).json()  # fmt: skip
        j = wait_job(alice, j["id"], timeout=900)
        assert j["status"] == "succeeded", j
        img = alice.get(f"/api/assets/{j['output']['asset_ids'][0]}").json()
        params = img["provenance"]["params"]
        assert params["brand_kit_id"] == kit["id"] and params["brand_logo"] is True
        assert "Acme orange #FF6A00" in params["prompt"] and img["mime"] == "image/png"

    # --- isolation: bob cannot see, change, render or borrow anything of alice's
    for path in (f"/api/video-projects/{proj['id']}", f"/api/brand-kits/{kit['id']}",
                 f"/api/workspaces/{ws}/brand-kits", f"/api/workspaces/{ws}/video-projects",
                 f"/api/video-projects/{proj['id']}/renders"):  # fmt: skip
        assert bob.get(path).status_code == 404, path
    assert bob.patch(f"/api/video-projects/{proj['id']}", json={"name": "x"}).status_code == 404
    assert bob.delete(f"/api/brand-kits/{kit['id']}").status_code == 404
    assert bob.post(f"/api/video-projects/{proj['id']}/render", json={}).status_code == 404
    assert bob.post(f"/api/workspaces/{ws}/video-projects", json={"name": "x"}).status_code == 404
    r = bob.post(f"/api/workspaces/{bob_ws}/video-projects", json={"name": "Steal", "timeline": timeline})
    assert r.status_code == 400 and "not found in this workspace" in r.json()["detail"]
    r = bob.post(
        f"/api/workspaces/{bob_ws}/video-projects", json={"name": "Steal", "brand_kit_id": kit["id"]}
    )
    assert r.status_code == 400
    r = bob.post(
        f"/api/workspaces/{bob_ws}/brand-kits",
        json={"name": "Steal", "logo_light_asset_id": a["logo.png"]["id"]},
    )
    assert r.status_code == 400
    # submitting the render job directly with alice's files fails inside the job
    j = bob.post(
        f"/api/workspaces/{bob_ws}/jobs", json={"kind": "video.render", "input": {"timeline": timeline}}
    ).json()
    j = wait_job(bob, j["id"])
    assert j["status"] == "failed" and "does not exist in this workspace" in j["error"], j
    own = upload(bob, bob_ws, "slide.png", media["slide.png"])
    j = bob.post(
        f"/api/workspaces/{bob_ws}/jobs",
        json={"kind": "video.render",
              "input": {"timeline": {"clips": [{"asset_id": own["id"]}]}, "brand_kit_id": kit["id"]}},
    ).json()  # fmt: skip
    j = wait_job(bob, j["id"])
    assert j["status"] == "failed" and "brand kit does not exist" in j["error"], j

    # --- viewers read but do not change
    assert (
        alice.post(f"/api/workspaces/{ws}/members", json={"email": bob_email, "role": "viewer"}).status_code
        == 201
    )
    assert bob.get(f"/api/video-projects/{proj['id']}").status_code == 200
    assert bob.get(f"/api/workspaces/{ws}/brand-kits").status_code == 200
    assert bob.patch(f"/api/video-projects/{proj['id']}", json={"name": "x"}).status_code == 403
    assert bob.post(f"/api/video-projects/{proj['id']}/render", json={}).status_code == 403
    assert bob.patch(f"/api/brand-kits/{kit['id']}", json={"name": "x"}).status_code == 403
    assert (
        bob.post(f"/api/workspaces/{ws}/video-templates", json={"name": "x", "timeline": {}}).status_code
        == 403
    )

    # --- templates: save one, list it with the built-ins, delete it; audit trail exists
    r = alice.post(f"/api/workspaces/{ws}/video-templates",
                   json={"name": "Mine", "timeline": {"clips": [{"placeholder": "hero"}]}})  # fmt: skip
    assert r.status_code == 201 and r.json()["placeholders"] == {"hero": "video or image"}
    ids = {t["id"] for t in alice.get(f"/api/workspaces/{ws}/video-templates").json()}
    assert r.json()["id"] in ids and "builtin:product-promo-15s" in ids
    assert alice.delete(f"/api/video-templates/{r.json()['id']}").status_code == 204
    assert alice.delete(f"/api/video-projects/{p['id']}").status_code == 204
    assert alice.get(f"/api/video-projects/{p['id']}").status_code == 404
    from sqlalchemy import text

    with owner_db.begin() as c:
        actions = {
            row[0]
            for row in c.execute(text("select action from audit_log where workspace_id = :w"), {"w": ws})
        }
    required = {"brand_kit.create", "video_template.create", "video_template.delete", "video_project.delete"}
    if FONT.is_file():
        required.add("brand_kit.font_add")
    assert required <= actions, actions
