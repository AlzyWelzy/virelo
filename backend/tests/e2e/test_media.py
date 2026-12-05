# SPDX-License-Identifier: AGPL-3.0-or-later
"""End-to-end test of media generation: image, upscale (lineage), speech round trip, isolation and the
chat agent's create_image tool. Needs the GPU profile (comfyui and speech services).

Run with:  infrastructure/tests/e2e.sh tests/e2e/test_media.py
"""

from __future__ import annotations

import json
import struct

from tests.e2e.test_m1_flow import (  # noqa: F401  (fixtures)
    client,
    owner_db,
    reset_rate_limits,
    signup_and_activate,
)
from tests.e2e.test_m2_flow import admin_client, wait_job


def png_size(data: bytes) -> tuple[int, int]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n", data[:16]
    return struct.unpack(">II", data[16:24])


def submit(c, ws, kind, inp):
    r = c.post(f"/api/workspaces/{ws}/jobs", json={"kind": kind, "input": inp})
    assert r.status_code == 201, r.text
    return r.json()


def test_media_flow(owner_db):  # noqa: F811
    admin = admin_client(owner_db)
    _, alice = signup_and_activate(owner_db, admin, "alice")
    _, bob = signup_and_activate(owner_db, admin, "bob")
    ws = alice.get("/api/auth/me").json()["workspaces"][0]["id"]
    bob_ws = bob.get("/api/auth/me").json()["workspaces"][0]["id"]

    kinds = {k["kind"]: k for k in alice.get("/api/jobs/kinds").json()}
    assert kinds["image.generate"]["queue"] == "gpu1-media" and kinds["speech.tts"]["queue"] == "gpu1-speech"
    assert kinds["image.generate"]["available"] and kinds["knowledge.ingest"]["available"]

    # --- text to image (fast model), fixed seed recorded in provenance
    j = wait_job(
        alice,
        submit(
            alice,
            ws,
            "image.generate",
            {
                "prompt": "a red lighthouse on a rocky coast at dusk, oil painting",
                "width": 768,
                "height": 512,
                "seed": 42,
            },
        )["id"],
    )
    assert j["status"] == "succeeded", j
    img_id = j["output"]["asset_ids"][0]
    img = alice.get(f"/api/assets/{img_id}").json()
    assert img["kind"] == "image" and img["source"] == "generated" and img["job_id"] == j["id"]
    prov = img["provenance"]
    assert prov["template"] == "flux_schnell_t2i" and prov["seed"] == 42, prov
    assert any("flux1-schnell" in m for m in prov["models"]), prov
    assert png_size(alice.get(img["url"]).content) == (768, 512)

    # --- upscale 2x: lineage points at the source
    j = wait_job(alice, submit(alice, ws, "image.upscale", {"image_asset_id": img_id, "factor": 2})["id"])
    assert j["status"] == "succeeded", j
    up = alice.get(f"/api/assets/{j['output']['asset_ids'][0]}").json()
    assert up["parent_id"] == img_id
    assert png_size(alice.get(up["url"]).content) == (1536, 1024)

    # --- isolation: bob cannot use alice's image as an input, nor see it
    j = wait_job(bob, submit(bob, bob_ws, "image.upscale", {"image_asset_id": img_id})["id"])
    assert j["status"] == "failed" and "does not exist in this workspace" in (j["error"] or ""), j
    assert bob.get(f"/api/assets/{img_id}").status_code == 404

    # --- speech round trip: TTS, then transcribe the result (with subtitles)
    sentence = "The quick brown fox jumps over the lazy dog near the old harbour."
    j = wait_job(alice, submit(alice, ws, "speech.tts", {"text": sentence, "name": "fox"})["id"])
    assert j["status"] == "succeeded", j
    wav_id = j["output"]["asset_ids"][0]
    wav = alice.get(f"/api/assets/{wav_id}").json()
    assert wav["kind"] == "audio" and wav["name"] == "fox.wav" and j["output"]["duration_s"] > 1
    assert alice.get(wav["url"]).content[:4] == b"RIFF"
    j = wait_job(alice, submit(alice, ws, "speech.transcribe", {"audio_asset_id": wav_id})["id"])
    assert j["status"] == "succeeded", j
    assert "fox" in j["output"]["text"].lower() and j["output"]["language"] == "en", j["output"]
    subs = [alice.get(f"/api/assets/{i}").json() for i in j["output"]["asset_ids"]]
    assert {s["name"] for s in subs} == {"fox.txt", "fox.srt", "fox.vtt"}
    assert all(s["parent_id"] == wav_id for s in subs)
    vtt = next(s for s in subs if s["name"] == "fox.vtt")
    assert alice.get(vtt["url"]).content.startswith(b"WEBVTT")
    # The server's default engine (VIRELO_ASR_ENGINE) made it.
    default = alice.get("/api/voice/engines").json()["asr"]["default"]
    assert (
        vtt["provenance"]["model"]
        == {"whisper": "whisper-large-v3-turbo", "qwen3": "qwen3-asr-1.7b"}[default]
    )
    # Qwen3-ASR when it is installed and has room; otherwise Whisper, and the provenance says why.
    j = wait_job(
        alice, submit(alice, ws, "speech.transcribe", {"audio_asset_id": wav_id, "engine": "qwen3"})["id"]
    )
    assert j["status"] == "succeeded", j
    assert "fox" in j["output"]["text"].lower() and j["output"]["language"] == "en", j["output"]
    srt = next(
        a
        for i in j["output"]["asset_ids"]
        if (a := alice.get(f"/api/assets/{i}").json())["name"] == "fox.srt"
    )
    assert alice.get(srt["url"]).content.startswith(b"1\n00:00:")
    prov = srt["provenance"]
    assert prov["model"] == "qwen3-asr-1.7b" or (
        prov["model"] == "whisper-large-v3-turbo" and prov["fallback"]
    ), prov

    # --- bounded inputs are refused before anything runs
    r = alice.post(
        f"/api/workspaces/{ws}/jobs", json={"kind": "image.generate", "input": {"prompt": "x", "width": 9000}}
    )
    assert r.status_code == 422, r.text

    # --- chat: the agent generates an image with its tool and links it
    conv = alice.post(f"/api/workspaces/{ws}/conversations", json={}).json()
    r = alice.post(
        f"/api/conversations/{conv['id']}/messages",
        json={
            "content": "Please create an image of a small green robot watering a plant. Use your image tool."
        },
    )
    assert r.status_code == 201, r.text
    with alice.stream("GET", f"/api/runs/{r.json()['run']['id']}/events", timeout=400) as s:
        for line in s.iter_lines():
            if line.startswith("data: ") and json.loads(line[6:])["type"] == "done":
                break
    full = alice.get(f"/api/conversations/{conv['id']}").json()
    answer = next(m for m in full["messages"] if m["role"] == "assistant")
    assert any(p["type"] == "tool_call" and p["name"] == "create_image" for p in answer["parts"]), answer
    assert "/api/assets/" in answer["content"], answer["content"]

    # --- usage recorded for the local quotas
    with owner_db.begin() as c:
        from sqlalchemy import text

        kinds = {
            r[0] for r in c.execute(text("select kind from usage_events where workspace_id = :w"), {"w": ws})
        }
    assert {"images", "speech_seconds"} <= kinds, kinds
