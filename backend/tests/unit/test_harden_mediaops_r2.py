# SPDX-License-Identifier: AGPL-3.0-or-later
"""Regression tests from the second hardening pass over social publishing, media preparation, generated
images, brand fonts, coding terminals and operations alerts."""

from __future__ import annotations

import asyncio
import contextlib
import shutil
import subprocess
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from virelo.db.models_social import SocialAccount, SocialPost, SocialPostTarget
from virelo.jobs import handlers  # noqa: F401  (registers kinds)
from virelo.jobs.base import JobContext, JobFailed
from virelo.social import activities as act
from virelo.social import service, text
from virelo.social.platforms import PLATFORMS

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)


def _ctx(kind: str = "x") -> JobContext:
    ctx = JobContext(
        job_id=uuid.uuid4(), workspace_id=uuid.uuid4(), user_id=uuid.uuid4(), kind=kind, input={}
    )

    async def no_progress(fraction, note=""):
        pass

    ctx.progress = no_progress  # type: ignore[method-assign]  (outside an activity)
    ctx.heartbeat = lambda note="": None  # type: ignore[method-assign]
    return ctx


# ---------------------------------------------------------------------------- a tiny in-memory database


class _Scalars(list):
    def all(self):
        return list(self)


class FakeDB:
    """Rows by id, shared by every session (so two "workers" see each other's commits)."""

    def __init__(self, *rows) -> None:
        self.rows = {r.id: r for r in rows}
        self.scalars_result: list = []
        self.locks: list = []

    def session(self):
        db = self

        class S:
            async def get(self, model, key, **kw):
                if kw.get("with_for_update"):
                    db.locks.append((model.__name__, key))
                return db.rows.get(key)

            async def scalars(self, _q):
                return _Scalars(db.scalars_result)

            async def scalar(self, _q):
                return None

            async def refresh(self, *_a, **_kw):
                return None

            def add(self, _row):
                pass

        @contextlib.asynccontextmanager
        async def cm(*_a, **_kw):
            yield S()

        return cm


def _social(platform: str = "x", **target_kw):
    ws = uuid.uuid4()
    acc = SocialAccount(id=uuid.uuid4(), workspace_id=ws, platform=platform, handle="@a", status="active",
                        policy={}, meta={})  # fmt: skip
    post = SocialPost(id=uuid.uuid4(), workspace_id=ws, body="hello", hashtags=[], media=[], link_url="",
                      status="publishing", dry_run=False, scheduled_at=None, created_by=None, submitted_by=None)  # fmt: skip
    t = SocialPostTarget(id=uuid.uuid4(), workspace_id=ws, post_id=post.id, account_id=acc.id, text="",
                         status=target_kw.pop("status", "pending"), attempts=0, result=target_kw.pop("result", {}),
                         error="", url="", external_id="")  # fmt: skip
    return acc, post, t


@pytest.fixture
def social_db(monkeypatch):
    acc, post, t = _social()
    db = FakeDB(acc, post, t)
    monkeypatch.setattr(act, "db_session", db.session())
    recorded: list = []
    monkeypatch.setattr(act, "_record", lambda s, post, t, acc, ok: recorded.append((t.id, ok, t.error)))

    async def settings_of(s, ws):
        return SimpleNamespace(paused=False)

    async def platform_state(s, key):
        return SimpleNamespace(usable=True)

    monkeypatch.setattr(service, "settings_of", settings_of)
    monkeypatch.setattr(act.config, "platform_state", platform_state)
    return SimpleNamespace(db=db, acc=acc, post=post, t=t, recorded=recorded)


# ---------------------------------------------------------------------------- 1. claims and concurrency


def test_claim_decision():
    fresh = {"token": "a", "at": (NOW - timedelta(minutes=5)).isoformat(), "run": "r1"}
    old = {"token": "a", "at": (NOW - timedelta(hours=2)).isoformat(), "run": "r1"}
    d = act.claim_decision
    assert d("pending", {}, now=NOW, run_id="r2", idempotent=False) == ("go", 0.0)
    # Another scheduler run is (or may be) sending it right now: wait for the rest of its lease.
    kind, wait = d("publishing", fresh, now=NOW, run_id="r2", idempotent=True)
    assert kind == "wait" and wait == pytest.approx((act.CLAIM_LEASE - timedelta(minutes=5)).total_seconds())
    # Our own earlier attempt came back (Temporal gave up on it): it may have reached the platform.
    assert d("publishing", fresh, now=NOW, run_id="r1", idempotent=False) == ("fail", 0.0)
    assert d("publishing", fresh, now=NOW, run_id="r1", idempotent=True) == ("go", 0.0)
    # Too long ago for the platform to still remember the idempotency key; or nothing known at all.
    assert d("publishing", old, now=NOW, run_id="r2", idempotent=True) == ("fail", 0.0)
    assert d("publishing", {}, now=NOW, run_id="r2", idempotent=True) == ("fail", 0.0)
    assert d("publishing", {"at": "garbage"}, now=NOW, run_id="", idempotent=True) == ("fail", 0.0)


async def test_two_workers_never_publish_the_same_target_at_once(social_db, monkeypatch):
    async def no_wait(s, acc, at=None, inflight=None):
        return 0.0

    monkeypatch.setattr(service, "rate_wait", no_wait)
    monkeypatch.setattr(act, "_run_id", lambda: "run-1")
    first = await act._claim(act.TargetIn(str(social_db.t.id), 1))
    assert isinstance(first, act._Job) and social_db.t.status == "publishing"
    assert act.claim_of(social_db.t)["token"] == first.token
    # The account row is locked before the target: claims on one account are serialised.
    assert [m for m, _ in social_db.db.locks[:2]] == ["SocialAccount", "SocialPostTarget"]
    # A second scheduler run (a duplicate tick, a restarted workflow) finds the live claim and waits.
    monkeypatch.setattr(act, "_run_id", lambda: "run-2")
    second = await act._claim(act.TargetIn(str(social_db.t.id), 1))
    assert isinstance(second, act.TargetOut) and second.status == "busy" and second.wait_s > 60
    assert social_db.t.attempts == 1 and social_db.recorded == []


async def test_an_interrupted_attempt_on_a_platform_without_idempotency_fails_clearly(social_db, monkeypatch):
    monkeypatch.setattr(act, "_run_id", lambda: "run-1")
    social_db.t.status = "publishing"
    social_db.t.result = {"claim": {"token": "old", "at": datetime.now(UTC).isoformat(), "run": "run-1"}}
    out = await act._claim(act.TargetIn(str(social_db.t.id), 1))
    assert out.status == "failed" and "may or may not have been published" in out.error
    assert social_db.t.status == "failed" and social_db.t.result["interrupted"]["token"] == "old"
    assert social_db.recorded == [(social_db.t.id, False, social_db.t.error)]


def _job(t, acc, post, token: str) -> act._Job:
    return act._Job(target_id=t.id, post_id=post.id, workspace_id=post.workspace_id, account_id=acc.id,
                    platform=acc.platform, dry_run=False, text="x", media=[], link_url="", meta={},
                    stable_time=None, actor=None, token=token)  # fmt: skip


async def test_a_superseded_attempt_records_only_a_success(social_db, monkeypatch):
    t, acc, post = social_db.t, social_db.acc, social_db.post
    t.status, t.result = "publishing", {"claim": {"token": "new", "at": NOW.isoformat(), "run": "r"}}
    # The old attempt's failure must not overwrite the attempt that took over.
    await act._finish_target(_job(t, acc, post, "old"), ok=False, error="boom")
    assert t.status == "publishing" and social_db.recorded == []
    await act._finish_target(_job(t, acc, post, "old"), ok=False, error="later", back_to_pending=True)
    assert t.status == "publishing"
    # Its success is a fact nobody else knows: it is recorded, and a post settled as failed is corrected.
    t.status, post.status = "failed", "failed"

    async def targets_of(s, pid):
        return [t]

    monkeypatch.setattr(service, "targets_of", targets_of)
    await act._finish_target(_job(t, acc, post, "old"), ok=True, url="https://x/1", external_id="1")
    assert t.status == "published" and t.url == "https://x/1" and post.status == "published"
    # Once published, nothing changes it back.
    await act._finish_target(_job(t, acc, post, "new"), ok=False, error="late failure")
    assert t.status == "published"


async def test_rate_policy_counts_posts_being_published_right_now():
    acc = SocialAccount(
        id=uuid.uuid4(), platform="mastodon", policy={"min_gap_minutes": 10, "max_per_day": 3}
    )

    class S:
        async def scalar(self, _q):
            return None

        async def scalars(self, _q):
            return _Scalars([NOW - timedelta(hours=3)])

    assert await service.rate_wait(S(), acc, NOW) == 0
    # Another post to this account started 1 minute ago: the 10-minute gap counts from then.
    wait = await service.rate_wait(S(), acc, NOW, inflight=[NOW - timedelta(minutes=1)])
    assert wait == pytest.approx(9 * 60)
    # Two in flight + one published today = the daily limit of 3.
    acc.policy = {"max_per_day": 3}
    wait = await service.rate_wait(S(), acc, NOW, inflight=[NOW, NOW - timedelta(minutes=1)])
    assert wait == pytest.approx(21 * 3600)


async def test_an_abandoned_post_is_settled_without_republishing(monkeypatch):
    acc, post, pending = _social("mastodon")
    sending = SocialPostTarget(id=uuid.uuid4(), workspace_id=post.workspace_id, post_id=post.id,
                               account_id=acc.id, status="publishing", attempts=1, error="", result={
                                   "claim": {"token": "t", "at": NOW.isoformat(), "run": "r"}})  # fmt: skip
    db = FakeDB(acc, post, pending, sending)
    monkeypatch.setattr(act, "db_session", db.session())
    recorded = []
    monkeypatch.setattr(act, "_record", lambda s, post, t, acc, ok: recorded.append(t.id))

    async def targets_of(s, pid):
        return [pending, sending]

    async def accounts_by_id(s, ids):
        return {acc.id: acc}

    finished = []

    async def finish(pid):
        finished.append(pid)
        return "failed"

    monkeypatch.setattr(service, "targets_of", targets_of)
    monkeypatch.setattr(service, "accounts_by_id", accounts_by_id)
    monkeypatch.setattr(act, "social_finish", finish)
    assert await act.settle_abandoned(post.id) == "failed"
    assert pending.status == sending.status == "failed"
    assert "nothing was sent" in pending.error and pending.result["interrupted"]["sent"] is False
    assert "may or may not have been published" in sending.error and "Mastodon" in sending.error
    assert sending.result["interrupted"]["token"] == "t"
    assert set(recorded) == {pending.id, sending.id} and finished == [str(post.id)]


async def test_scheduler_liveness_from_temporal():
    from temporalio.client import WorkflowExecutionStatus
    from temporalio.service import RPCError, RPCStatusCode

    class Handle:
        def __init__(self, result):
            self.result = result

        async def describe(self):
            if isinstance(self.result, Exception):
                raise self.result
            return SimpleNamespace(status=self.result)

    def client(result):
        return SimpleNamespace(get_workflow_handle=lambda wid: Handle(result))

    pid = uuid.uuid4()
    assert await act._scheduler_running(client(WorkflowExecutionStatus.RUNNING), pid) is True
    assert await act._scheduler_running(client(WorkflowExecutionStatus.TERMINATED), pid) is False
    assert await act._scheduler_running(client(RPCError("gone", RPCStatusCode.NOT_FOUND, b"")), pid) is False
    assert await act._scheduler_running(client(RPCError("down", RPCStatusCode.UNAVAILABLE, b"")), pid) is None


# ---------------------------------------------------------------------------- 2. counting like the platforms


def test_tiktok_counts_utf16_code_units_at_the_limit():
    tk = PLATFORMS["tiktok"]
    assert tk.count("😀") == 2 and tk.count("é") == 2 and tk.count("é") == 1
    at_limit = "😀" * 1100
    assert tk.count(at_limit) == 2200
    assert not [p for p in tk.problems(at_limit, []) if p.startswith("Text")]
    assert [p for p in tk.problems(at_limit + "a", []) if p.startswith("Text is 2201")]
    # A combining accent is its own code unit: 2199 letters + "é" written as e + U+0301 is 2201.
    assert [p for p in tk.problems("a" * 2199 + "é", []) if p.startswith("Text is 2201")]


def test_platforms_without_their_own_rule_use_utf16():
    for key in ("instagram", "facebook", "linkedin", "youtube"):
        assert PLATFORMS[key].count("👨‍👩‍👧") == 8, key
    assert PLATFORMS["mastodon"].count("👨‍👩‍👧") == 1  # Mastodon and Bluesky count grapheme clusters
    assert PLATFORMS["bluesky"].count("é") == 1


def test_x_counts_normalised_text_and_whole_emoji_sequences():
    assert text.count_x("é") == 1  # NFC: é
    assert text.count_x("1️⃣") == 2  # keycap
    assert text.count_x("🇩🇪") == 2 and text.count_x("👍🏽") == 2 and text.count_x("👨‍👩‍👧") == 2
    assert text.count_x("❤️") == 2
    x = PLATFORMS["x"]
    assert not [p for p in x.problems("a" * 278 + "👍🏽", []) if p.startswith("Text")]
    assert [p for p in x.problems("a" * 279 + "👍🏽", []) if p.startswith("Text")]


def test_titles_are_cut_between_grapheme_clusters():
    title, _ = text.split_title("a" * 98 + "👨‍👩‍👧" + "b")
    assert title == "a" * 98 + "…" and len(title) <= 100
    title, _ = text.split_title("a" * 98 + "éxyz")
    assert not title.endswith("e…")  # never an accent separated from its letter
    assert len(title) <= 100 and "́" not in title[-2:] or title.endswith("é…")
    assert text.truncate_graphemes("short", 100) == "short"


# ---------------------------------------------------------------------------- 3. media preparation


def test_conversion_reads_only_local_files_of_known_formats():
    from virelo.social.media import convert_argv

    argv = convert_argv("ffmpeg", "in.bin", "out.mp4", aspect="9:16", max_px=1920)
    i = argv.index("-i")
    assert argv[i - 4 : i] == ["-protocol_whitelist", "file", "-format_whitelist", argv[i - 1]]
    assert "hls" not in argv[i - 1] and "concat" not in argv[i - 1] and argv[i + 1] == "in.bin"
    with pytest.raises(ValueError):
        convert_argv("ffmpeg", "../etc/passwd", "out.mp4", aspect=None, max_px=1920)


needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg not installed")


def _testsrc(path: Path, size: str, *fmt: str) -> None:
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc=size={size}:rate=5:duration=1",
                    "-pix_fmt", "yuv420p", *fmt, str(path)], check=True)  # fmt: skip


@needs_ffmpeg
async def test_a_playlist_disguised_as_a_video_is_refused(tmp_path):
    from virelo.social.media import MediaError, convert_video_file

    secret = tmp_path / "secret.mp4"
    _testsrc(secret, "64x64")
    # A concat script reading another file of the scratch directory (FFmpeg converts it when unrestricted), and
    # an HLS playlist pointing at a local file.
    for script in (
        "ffconcat version 1.0\nfile 'secret.mp4'\n",
        f"#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\nfile://{secret}\n#EXT-X-ENDLIST\n",
    ):
        (tmp_path / "in.bin").write_text(script)
        with pytest.raises(MediaError, match="FFmpeg could not convert"):
            await convert_video_file(tmp_path, "in.bin", "out.mp4")
        assert not (tmp_path / "out.mp4").exists()


@needs_ffmpeg
async def test_a_real_video_converts_on_disk(tmp_path):
    from virelo.social.media import convert_video_file

    _testsrc(tmp_path / "in.bin", "96x64", "-f", "matroska")
    out = await convert_video_file(tmp_path, "in.bin", "out.mp4", aspect="1:1", max_px=64)
    assert out.stat().st_size > 0 and out.read_bytes()[4:8] == b"ftyp"


async def test_video_preparation_streams_and_never_reads_the_whole_file(monkeypatch, tmp_path):
    from virelo.jobs.handlers import social as h
    from virelo.services import storage

    ctx = _ctx("social.media.prepare")
    src = SimpleNamespace(id=uuid.uuid4(), workspace_id=ctx.workspace_id, kind="video", name="clip.mov",
                          mime="video/quicktime", size_bytes=3 * 1024**2, storage_key="k")  # fmt: skip
    chunks = [b"x" * 1024**2] * 3

    async def stream(key, chunk=1024 * 1024, byte_range=None):
        for c in chunks:
            yield c

    async def no_get_bytes(*a, **kw):
        raise AssertionError("the video must not be read into memory")

    seen = {}

    async def fake_convert(work, inp, out, **kw):
        seen["input_size"] = (work / inp).stat().st_size
        (work / out).write_bytes(b"\x00\x00\x00\x18ftypmp42")
        return work / out

    async def put_file(key, path, mime):
        seen["uploaded"] = Path(path).read_bytes()
        return "digest", len(seen["uploaded"])

    async def source(ctx_, aid):
        return src

    class S:
        def add(self, row):
            seen["row"] = row

        async def flush(self):
            pass

    @contextlib.asynccontextmanager
    async def db(*a, **kw):
        yield S()

    monkeypatch.setattr(storage, "stream", stream)
    monkeypatch.setattr(storage, "get_bytes", no_get_bytes)
    monkeypatch.setattr(storage, "put_file", put_file)
    monkeypatch.setattr(h, "convert_video_file", fake_convert)
    monkeypatch.setattr(h, "_source", source)
    monkeypatch.setattr(h, "db_session", db)
    monkeypatch.setattr("virelo.services.assets.emit_asset_created", lambda s, a: None)
    out = await h.prepare(ctx, h.PrepareIn(asset_id=src.id, platform="tiktok", aspect="9:16"))
    assert seen["input_size"] == 3 * 1024**2 and out["mime"] == "video/mp4"
    assert out["name"] == "clip-tiktok-9x16.mp4" and seen["row"].parent_id == src.id
    # A file larger than its recorded size is cut off at the limit, not read to the end.
    chunks[:] = [b"x" * 1024**2] * 5
    monkeypatch.setattr(h, "VIDEO_MAX_BYTES", 4 * 1024**2)
    with pytest.raises(JobFailed, match="too large"):
        await h.prepare(ctx, h.PrepareIn(asset_id=src.id, platform="tiktok"))


# ---------------------------------------------------------------------------- 4. generated images on retry


async def test_image_generate_retry_reuses_what_an_earlier_attempt_stored(monkeypatch):
    from virelo.jobs.handlers import media
    from virelo.media.comfy import ComfyOutput, ComfyResult

    earlier = str(uuid.uuid4())
    generated, stored_slots = [], []

    async def stored(ctx, slot):
        return {"asset_ids": [earlier], "seed": 11} if slot == 0 else None

    async def comfy(ctx, template, params):
        generated.append(params)
        return ComfyResult("p", template, 12, params, ["m"], [ComfyOutput("9", "a.png", "", "output",
                                                                            "image/png", b"x")], {})  # fmt: skip

    async def store(ctx, result, **kw):
        stored_slots.append(kw["slot"])
        return {"asset_ids": ["new"], "seed": result.seed}

    monkeypatch.setattr(media, "_stored", stored)
    monkeypatch.setattr(media, "_comfy", comfy)
    monkeypatch.setattr(media, "_store_comfy", store)
    out = await media.image_generate(
        _ctx("image.generate"), media.ImageGenerateIn(prompt="cat", count=2, seed=10)
    )
    assert out["asset_ids"] == [earlier, "new"] and out["seeds"] == [11, 12]
    assert len(generated) == 1 and generated[0]["seed"] == 11 and stored_slots == [1]


async def test_stored_outputs_are_found_by_job_and_slot(monkeypatch):
    from virelo.jobs.handlers import media

    ctx = _ctx("image.generate")
    rows = [SimpleNamespace(id=uuid.uuid4(), provenance={"seed": 5, "models": ["m"], "job_slot": 1})]
    queries = []

    class S:
        async def scalars(self, q):
            queries.append(str(q.compile(compile_kwargs={"literal_binds": True})))
            return _Scalars(rows)

    @contextlib.asynccontextmanager
    async def db(*a, **kw):
        yield S()

    monkeypatch.setattr(media, "db_session", db)
    out = await media._stored(ctx, 1)
    assert out == {"asset_ids": [str(rows[0].id)], "seed": 5, "models": ["m"], "timings": {}}
    assert str(ctx.job_id).replace("-", "") in queries[0].replace("-", "") and "job_slot" in queries[0]
    rows.clear()
    assert await media._stored(ctx, 1) is None


# ---------------------------------------------------------------------------- 5. brand kit font files


class _FontSession:
    def __init__(self, kits, assets) -> None:
        self.kits, self.assets, self.deleted = kits, assets, []
        self.calls = 0

    async def scalars(self, _q):
        self.calls += 1
        return _Scalars(self.kits if self.calls % 2 == 1 else self.assets)

    async def delete(self, row):
        self.deleted.append(row)


def _font(mime: str = "font/ttf"):
    return SimpleNamespace(id=uuid.uuid4(), mime=mime, storage_key=f"ws/x/{uuid.uuid4()}/f.ttf")


async def test_fonts_no_kit_uses_any_more_are_deleted():
    from virelo.creative.service import drop_unused_fonts, font_ids

    ws = uuid.uuid4()
    mine, shared, logo = _font(), _font(), _font("image/png")
    gone = SimpleNamespace(id=uuid.uuid4(), fonts=[{"asset_id": str(mine.id)}, {"asset_id": str(shared.id)}])
    other = SimpleNamespace(id=uuid.uuid4(), fonts=[{"asset_id": str(shared.id)}])
    s = _FontSession([gone, other], [mine, shared, logo])
    keys = await drop_unused_fonts(
        s, ws, font_ids(gone.fonts) | {str(logo.id), "not-a-uuid"}, ignore_kit=gone.id
    )
    # Only the font no other kit lists; never a file that is not a font.
    assert keys == [mine.storage_key] and s.deleted == [mine]
    assert await drop_unused_fonts(s, ws, set()) == []
    assert font_ids([{"asset_id": "a"}, {"family": "x"}, "junk"]) == {"a"}


async def test_font_objects_are_deleted_only_after_the_commit(monkeypatch):
    from sqlalchemy.orm import Session

    from virelo.creative import service as cs

    deleted = []

    async def delete(key):
        deleted.append(key)

    monkeypatch.setattr(cs.storage, "delete", delete)
    sess = Session()
    cs.delete_objects_on_commit(sess, ["a", "b"])
    await asyncio.sleep(0)
    assert deleted == []
    sess.dispatch.after_commit(sess)
    await asyncio.gather(*cs._pending)
    assert deleted == ["a", "b"]


async def test_a_deleted_font_file_leaves_the_kits_that_listed_it():
    from virelo.api.routers.assets import _forget_font

    font = SimpleNamespace(id=uuid.uuid4(), workspace_id=uuid.uuid4(), mime="font/otf")
    k1 = SimpleNamespace(fonts=[{"asset_id": str(font.id)}, {"asset_id": "other"}])
    k2 = SimpleNamespace(fonts=[{"asset_id": "other"}])

    class S:
        async def scalars(self, _q):
            return _Scalars([k1, k2])

    await _forget_font(S(), font)
    assert k1.fonts == [{"asset_id": "other"}] and k2.fonts == [{"asset_id": "other"}]


# ---------------------------------------------------------------------------- 6. open terminals


class HashValkey:
    def __init__(self) -> None:
        self.h: dict[str, dict[str, str]] = {}

    async def hset(self, key, field, value):
        self.h.setdefault(key, {})[field] = value

    async def hgetall(self, key):
        return dict(self.h.get(key, {}))

    async def hdel(self, key, *fields):
        for f in fields:
            self.h.get(key, {}).pop(f, None)

    async def expire(self, key, s):
        return True


class FakeSandboxes:
    def __init__(self, status: dict) -> None:
        self.by_project = status

    async def status(self, project_id):
        v = self.by_project.get(str(project_id))
        if isinstance(v, Exception):
            raise v
        return v


async def test_terminals_of_a_dead_api_process_stop_counting(monkeypatch):
    import json
    import time

    from virelo.api.routers import coding

    r, user, proj = HashValkey(), uuid.uuid4(), uuid.uuid4()
    reg = coding.TerminalRegistry(r, user)
    sb = FakeSandboxes({str(proj): {"running": True, "terminals": 9}})
    for i in range(coding.MAX_TERMINALS_PER_USER):
        assert await reg.open(f"s{i}", proj, sb)
    assert not await reg.open("one-too-many", proj, sb)
    assert "one-too-many" not in r.h[reg.key]
    # The API process restarted: its sessions stop refreshing their entries and stop counting.
    stale = time.time() - coding.TerminalRegistry.LEASE_S - 1
    for sid in list(r.h[reg.key]):
        r.h[reg.key][sid] = json.dumps({"project": str(proj), "seen": stale})
    assert await reg.open("after-restart", proj, sb)
    assert list(r.h[reg.key]) == ["after-restart"]
    await reg.close("after-restart")
    assert r.h[reg.key] == {}


async def test_terminal_count_is_reconciled_with_the_sandboxes():
    from virelo.api.routers import coding
    from virelo.services.sandbox import SandboxError

    r, user = HashValkey(), uuid.uuid4()
    reg = coding.TerminalRegistry(r, user)
    gone, fewer, unknown = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    sb = FakeSandboxes({str(gone): {"running": True, "terminals": 9}, str(fewer): {"running": True, "terminals": 9},
                        str(unknown): SandboxError("down")})  # fmt: skip
    for sid, proj in (("a", gone), ("b", fewer), ("c", fewer), ("d", unknown)):
        assert await reg.open(sid, proj, sb)
    # The first project's sandbox was removed; the second has only one terminal open (old sandboxd: no
    # "terminals", its active sessions are the bound); the third can't be asked, so its terminal still counts.
    sb.by_project[str(gone)] = None
    sb.by_project[str(fewer)] = {"running": True, "active_sessions": 1}
    assert await reg.open("e", gone, sb)
    assert sorted(r.h[reg.key]) == ["c", "d", "e"]


async def test_terminals_are_not_limited_when_valkey_is_down():
    from virelo.api.routers import coding

    class Down:
        async def hset(self, *a):
            raise ConnectionError("valkey down")

        async def hdel(self, *a):
            raise ConnectionError("valkey down")

    reg = coding.TerminalRegistry(Down(), uuid.uuid4())
    assert await reg.open("x", uuid.uuid4(), FakeSandboxes({}))
    await reg.close("x")


# ---------------------------------------------------------------------------- 8. the recovery call and proxies


async def test_recovery_call_never_goes_through_a_proxy(monkeypatch):
    import httpx

    from virelo.ops import remediation
    from virelo.ops.settings import OpsSettings

    # A proxy configured for the worker's outbound traffic (nothing listens there).
    for var in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(var, "http://127.0.0.1:9")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    clients = []

    class Spy(httpx.AsyncClient):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            clients.append(self)

        async def post(self, url, **kw):
            return httpx.Response(200, json={"result": "restarted", "message": "ok"})

    monkeypatch.setattr(remediation.httpx, "AsyncClient", Spy)
    s = OpsSettings(recovery_token="k" * 40, recovery_url="http://recovery:8000")
    out = await remediation.call_recovery("api", reason="r", requested_by="auto", s=s)
    # The client built for the real call (no test transport) has no proxy routes.
    assert out["result"] == "restarted" and clients and not clients[0]._mounts


# ---------------------------------------------------------------------------- 9. https for public hosts


@pytest.mark.parametrize("url", ["http://93.184.215.14/hooks/abc", "HTTP://93.184.215.14/x"])
async def test_alert_webhook_to_a_public_host_must_use_https(url):
    from virelo.ops import webhook

    with pytest.raises(ValueError, match="must start with https://"):
        await webhook.check_url(url)
    assert await webhook.check_url("https://93.184.215.14/hooks/abc") == "https://93.184.215.14/hooks/abc"


async def test_social_servers_use_http_only_on_the_local_network():
    from virelo.social.http import check_instance_url

    with pytest.raises(ValueError, match="must start with https://"):
        await check_instance_url("http://93.184.215.14", frozenset())
    assert await check_instance_url("http://masto.lan:8080", frozenset({"masto.lan:8080"})) == (
        "http://masto.lan:8080"
    )
