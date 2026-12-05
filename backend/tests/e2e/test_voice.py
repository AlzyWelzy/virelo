# SPDX-License-Identifier: AGPL-3.0-or-later
"""End-to-end test of voices: Qwen3-TTS voice design, voice profiles with consent (typed and spoken), cloning,
refusals without consent, cross-workspace isolation, deletion, and transcription round trips of the generated
audio. Needs the speech service with the Qwen3-TTS models (VoiceDesign and Base) installed.

Run with:  infrastructure/tests/e2e.sh tests/e2e/test_voice.py
"""

from __future__ import annotations

from sqlalchemy import text

from tests.e2e.test_m1_flow import (  # noqa: F401  (fixtures)
    client,
    owner_db,
    reset_rate_limits,
    signup_and_activate,
)
from tests.e2e.test_m2_flow import admin_client, wait_job

TIMEOUT = 1200  # Qwen3-TTS loads on first use; on a CPU-only test stack a sentence takes minutes


def submit(c, ws, inp):
    r = c.post(f"/api/workspaces/{ws}/jobs", json={"kind": "speech.tts", "input": inp})
    assert r.status_code == 201, r.text
    return r.json()


def transcribe(c, ws, asset_id) -> str:
    j = wait_job(
        c,
        c.post(
            f"/api/workspaces/{ws}/jobs",
            json={"kind": "speech.transcribe", "input": {"audio_asset_id": asset_id, "subtitles": False}},
        ).json()["id"],
        timeout=TIMEOUT,
    )
    assert j["status"] == "succeeded", j
    return j["output"]["text"].lower()


def kokoro(c, ws, sentence: str, name: str) -> bytes:
    j = wait_job(
        c, submit(c, ws, {"text": sentence, "voice": "am_michael", "name": name})["id"], timeout=TIMEOUT
    )
    assert j["status"] == "succeeded", j
    return c.get(f"/api/assets/{j['output']['asset_ids'][0]}/content").content


def create_profile(c, ws, *, reference: bytes, spoken: bytes | None = None, **form):
    data = {
        "name": "Narrator",
        "speaker_name": "Michael Example",
        "consent_basis": "self",
        "consent_affirmed": "true",
        "consent_version": "1",
        **form,
    }
    files = {"reference": ("reference.wav", reference, "audio/wav")}
    if spoken is not None:
        files["spoken_consent"] = ("consent.wav", spoken, "audio/wav")
    return c.post(f"/api/workspaces/{ws}/voice-profiles", data=data, files=files)


def wait_profile(c, profile_id: str, timeout: float = TIMEOUT) -> dict:
    import time

    deadline = time.time() + timeout
    while time.time() < deadline:
        v = c.get(f"/api/voice-profiles/{profile_id}").json()
        if v["status"] != "pending":
            return v
        time.sleep(2)
    raise AssertionError(f"voice profile {profile_id} stayed pending")


def test_voice_flow(owner_db):  # noqa: F811
    admin = admin_client(owner_db)
    _, alice = signup_and_activate(owner_db, admin, "alice")
    bob_email, bob = signup_and_activate(owner_db, admin, "bob")
    ws = alice.get("/api/auth/me").json()["workspaces"][0]["id"]
    bob_ws = bob.get("/api/auth/me").json()["workspaces"][0]["id"]

    engines = alice.get("/api/voice/engines").json()
    q = engines["qwen3"]
    assert q["available"] and q["modes"] == {"preset": True, "design": True, "clone": True}, q
    consent = alice.get("/api/voice/consent").json()
    assert consent["version"] == 1 and "{speaker}" in consent["statements"]["self"]

    # --- voice design (Qwen3-TTS 1.7B VoiceDesign), provenance, transcription round trip
    sentence = "Good morning. The library opens at nine o'clock on Saturday."
    j = wait_job(
        alice,
        submit(
            alice,
            ws,
            {
                "text": sentence,
                "engine": "qwen3",
                "voice_description": "A calm, warm female narrator with a clear voice and a gentle pace.",
                "lang": "en",
                "seed": 7,
                "name": "designed",
            },
        )["id"],
        timeout=TIMEOUT,
    )
    assert j["status"] == "succeeded", j
    designed = alice.get(f"/api/assets/{j['output']['asset_ids'][0]}").json()
    prov = designed["provenance"]
    assert prov["engine"] == "qwen3" and prov["mode"] == "design", prov
    assert prov["model"] == "Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign", prov
    assert prov["model_revision"] == "5ecdb67327fd37bb2e042aab12ff7391903235d3", prov
    assert prov["voice_profile_id"] is None and prov["voice_description"].startswith("A calm")
    assert alice.get(designed["url"]).content[:4] == b"RIFF"
    heard = transcribe(alice, ws, designed["id"])
    assert "library" in heard and "saturday" in heard, heard

    # --- engine options are validated before anything runs
    bad = alice.post(
        f"/api/workspaces/{ws}/jobs",
        json={"kind": "speech.tts", "input": {"text": "x", "engine": "qwen3", "speed": 1.5}},
    )
    assert bad.status_code == 422, bad.text
    bad = alice.post(
        f"/api/workspaces/{ws}/jobs", json={"kind": "speech.tts", "input": {"text": "x", "speaker": "ryan"}}
    )
    assert bad.status_code == 422, bad.text

    # --- recordings for the voice profile (Kokoro stands in for a real speaker)
    reference = kokoro(
        alice, ws, "Hello, my name is Michael. I am recording this sample so my voice can be cloned.", "ref"
    )
    phrase = consent["spoken_phrase"].replace("{speaker}", "Michael Example")
    spoken = kokoro(alice, ws, phrase, "consent")
    wrong = kokoro(alice, ws, "The weather is lovely today and the birds are singing.", "wrong")

    # --- refusals: no consent, stale statement, viewer
    r = create_profile(alice, ws, reference=reference, consent_affirmed="false")
    assert r.status_code == 422 and "consent" in r.json()["detail"].lower(), r.text
    r = create_profile(alice, ws, reference=reference, consent_version="99")
    assert r.status_code == 409, r.text
    r = create_profile(alice, ws, reference=b"not audio at all")
    assert r.status_code == 422, r.text

    # --- a profile with typed and spoken consent: checked by Whisper, then usable
    r = create_profile(alice, ws, reference=reference, spoken=spoken)
    assert r.status_code == 201, r.text
    created = r.json()
    assert created["status"] == "pending" and created["prepare_job_id"]
    assert "Michael Example" in created["consent"]["statement"] and created["consent"]["by"]
    profile = wait_profile(alice, created["id"])
    assert profile["status"] == "ready" and profile["usable"], profile
    assert profile["verification"]["spoken_consent"]["passed"], profile
    assert "michael" in profile["reference"]["text"].lower()  # transcribed because none was typed

    # --- a profile whose spoken consent does not say the phrase is refused for cloning
    r = create_profile(alice, ws, reference=reference, spoken=wrong, name="Wrong consent")
    assert r.status_code == 201, r.text
    failed = wait_profile(alice, r.json()["id"])
    assert failed["status"] == "failed" and "consent phrase" in failed["verification"]["reason"], failed
    j = wait_job(
        alice,
        submit(alice, ws, {"text": "Hi.", "engine": "qwen3", "voice_profile_id": failed["id"]})["id"],
        timeout=TIMEOUT,
    )
    assert j["status"] == "failed" and "consent check is failed" in j["error"], j

    # --- cloning with the verified profile; provenance names the engine, revision and profile
    clone_text = "This sentence was spoken by a cloned voice with recorded consent."
    j = wait_job(
        alice,
        submit(
            alice,
            ws,
            {"text": clone_text, "engine": "qwen3", "voice_profile_id": profile["id"], "name": "clone"},
        )["id"],
        timeout=TIMEOUT,
    )
    assert j["status"] == "succeeded", j
    cloned = alice.get(f"/api/assets/{j['output']['asset_ids'][0]}").json()
    prov = cloned["provenance"]
    assert prov["engine"] == "qwen3" and prov["mode"] == "clone" and prov["voice_profile_id"] == profile["id"]
    assert prov["model"].startswith("Qwen/Qwen3-TTS-12Hz-") and prov["model"].endswith("-Base"), prov
    assert prov["model_revision"] in (
        "5d83992436eae1d760afd27aff78a71d676296fc",
        "fd4b254389122332181a7c3db7f27e918eec64e3",
    ), prov
    assert prov["synthetic_voice_of"] == "Michael Example" and cloned["meta"]["synthetic_voice"] is True
    heard = transcribe(alice, ws, cloned["id"])
    assert "cloned voice" in heard and "consent" in heard, heard

    # --- cross-workspace isolation
    assert bob.get(f"/api/voice-profiles/{profile['id']}").status_code == 404
    assert bob.get(f"/api/workspaces/{ws}/voice-profiles").status_code == 404
    assert bob.delete(f"/api/voice-profiles/{profile['id']}").status_code == 404
    assert bob.patch(f"/api/voice-profiles/{profile['id']}", json={"name": "x"}).status_code == 404
    assert bob.get(f"/api/workspaces/{bob_ws}/voice-profiles").json() == []
    j = wait_job(
        bob,
        submit(bob, bob_ws, {"text": "Hi.", "engine": "qwen3", "voice_profile_id": profile["id"]})["id"],
        timeout=TIMEOUT,
    )
    assert j["status"] == "failed" and "does not exist in this workspace" in j["error"], j
    assert bob.get(f"/api/assets/{profile['reference']['asset_id']}").status_code == 404
    # Database layer: as bob, the row is invisible even without the API's checks.
    bob_id = bob.get("/api/auth/me").json()["user"]["id"]
    with owner_db.begin() as c:
        c.execute(text("set local role virelo_app"))
        c.execute(text("select set_config('virelo.user_id', :u, true)"), {"u": bob_id})
        assert (
            c.execute(
                text("select count(*) from voice_profiles where id = :i"), {"i": profile["id"]}
            ).scalar()
            == 0
        )

    # --- a viewer can see profiles but not create, change or delete them
    r = alice.post(f"/api/workspaces/{ws}/members", json={"email": bob_email, "role": "viewer"})
    assert r.status_code in (200, 201), r.text
    assert [v["id"] for v in bob.get(f"/api/workspaces/{ws}/voice-profiles").json()].count(profile["id"]) == 1
    assert create_profile(bob, ws, reference=reference).status_code == 403
    assert bob.delete(f"/api/voice-profiles/{profile['id']}").status_code == 403
    assert bob.patch(f"/api/voice-profiles/{profile['id']}", json={"name": "x"}).status_code == 403

    # --- renaming is allowed; the consent cannot be changed through the API
    r = alice.patch(
        f"/api/voice-profiles/{profile['id']}", json={"name": "Host", "speaker_name": "Someone else"}
    )
    assert (
        r.status_code == 200 and r.json()["name"] == "Host" and r.json()["speaker_name"] == "Michael Example"
    )

    # --- deleting the profile deletes its recordings and stops all use
    assert alice.delete(f"/api/voice-profiles/{profile['id']}").status_code == 204
    assert alice.get(f"/api/voice-profiles/{profile['id']}").status_code == 404
    assert alice.get(f"/api/assets/{profile['reference']['asset_id']}").status_code == 404
    j = wait_job(
        alice,
        submit(alice, ws, {"text": "Hi.", "engine": "qwen3", "voice_profile_id": profile["id"]})["id"],
        timeout=TIMEOUT,
    )
    assert j["status"] == "failed" and "does not exist" in j["error"], j
    assert alice.get(f"/api/assets/{cloned['id']}").status_code == 200  # audio already made stays

    # --- audit trail
    with owner_db.begin() as c:
        actions = [
            r[0]
            for r in c.execute(
                text("select action from audit_log where target_id = :t order by at, id"),
                {"t": profile["id"]},
            )
        ]
    assert actions[0] == "voice_profile.create" and actions[-1] == "voice_profile.delete", actions
    assert "voice_profile.verify" in actions and "voice_profile.use" in actions, actions
