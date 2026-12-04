# SPDX-License-Identifier: AGPL-3.0-or-later
"""The video.render job: registration, refusals, workspace checks, and real renders with FFmpeg when it is
installed (storage and the database are replaced by fakes)."""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from virelo.creative import render as render_mod
from virelo.creative import service
from virelo.creative.render import RenderIn
from virelo.creative.service import InputAsset
from virelo.creative.settings import get_creative_settings
from virelo.creative.tools import VideoEditSpec, spec_to_timeline
from virelo.jobs import handlers  # noqa: F401  (registers kinds)
from virelo.jobs.base import KINDS, JobContext, JobFailed

FFMPEG = shutil.which("ffmpeg") and shutil.which("ffprobe")
needs_ffmpeg = pytest.mark.skipif(not FFMPEG, reason="FFmpeg is not installed")


def _has_filter(name: str) -> bool:
    if not FFMPEG:
        return False
    out = subprocess.run(
        ["ffmpeg", "-hide_banner", "-filters"], capture_output=True, text=True, check=False
    ).stdout
    return any(ln.split()[1:2] == [name] for ln in out.splitlines() if ln.strip())


def _ctx(ws: uuid.UUID | None = None) -> JobContext:
    ctx = JobContext(
        job_id=uuid.uuid4(),
        workspace_id=ws or uuid.uuid4(),
        user_id=uuid.uuid4(),
        kind="video.render",
        input={},
    )
    ctx.notes = []  # type: ignore[attr-defined]

    async def progress(fraction, note=""):
        ctx.notes.append((round(fraction, 3), note))  # type: ignore[attr-defined]

    ctx.progress = progress  # type: ignore[method-assign]
    ctx.heartbeat = lambda note="": None  # type: ignore[method-assign]
    return ctx


def test_creative_kinds_are_on_the_cpu_media_queue():
    assert KINDS["video.render"].queue == "cpu-media" and KINDS["video.render"].input_model is RenderIn
    assert KINDS["image.brand"].queue == "cpu-media"
    assert KINDS["video.render"].timeout_s > get_creative_settings().render_timeout_s


async def test_render_refuses_unfilled_templates():
    t = {"clips": [{"placeholder": "hero"}]}
    with pytest.raises(JobFailed, match="Fill in: hero"):
        await render_mod.render(_ctx(), RenderIn.model_validate({"timeline": t}))


async def test_render_needs_ffmpeg(monkeypatch):
    monkeypatch.setattr(get_creative_settings(), "ffmpeg", "/nonexistent/ffmpeg")
    with pytest.raises(JobFailed, match="not installed"):
        await render_mod.render(
            _ctx(), RenderIn.model_validate({"timeline": {"clips": [{"asset_id": str(uuid.uuid4())}]}})
        )


class _FakeAsset:
    def __init__(self, ws, kind="video"):
        self.id, self.workspace_id, self.kind, self.name = uuid.uuid4(), ws, kind, "a.mp4"
        self.mime, self.size_bytes, self.sha256, self.storage_key = "video/mp4", 10, "0" * 64, "k"


def _fake_db(rows):
    class S:
        async def get(self, model, key):
            return rows.get(key)

    @asynccontextmanager
    async def db_session(*a, **k):
        yield S()

    return db_session


async def test_inputs_from_another_workspace_are_refused(monkeypatch):
    mine, other = uuid.uuid4(), uuid.uuid4()
    a_mine, a_other = _FakeAsset(mine), _FakeAsset(other)
    monkeypatch.setattr(service, "db_session", _fake_db({a_mine.id: a_mine, a_other.id: a_other}))
    got = await service.load_assets(mine, [a_mine.id])
    assert got[a_mine.id].storage_key == "k"
    with pytest.raises(JobFailed, match="does not exist in this workspace"):
        await service.load_assets(mine, [a_mine.id, a_other.id])
    with pytest.raises(JobFailed, match="does not exist in this workspace"):
        await service.load_assets(mine, [uuid.uuid4()])


async def test_brand_kits_from_another_workspace_are_refused(monkeypatch):
    from virelo.db.models_creative import BrandKit

    kit = BrandKit(id=uuid.uuid4(), workspace_id=uuid.uuid4(), name="X", style={}, fonts=[])
    monkeypatch.setattr(service, "db_session", _fake_db({kit.id: kit}))
    assert (await service.load_brand(kit.workspace_id, kit.id)).name == "X"
    with pytest.raises(JobFailed, match="brand kit does not exist"):
        await service.load_brand(uuid.uuid4(), kit.id)


async def test_download_enforces_size(tmp_path, monkeypatch):
    async def stream(key):
        for _ in range(5):
            yield b"x" * 1000

    monkeypatch.setattr(service.storage, "stream", stream)
    a = InputAsset(uuid.uuid4(), "a.mp4", "video", "video/mp4", 100, "0", "k")  # the row understates the size
    with pytest.raises(JobFailed, match="larger than"):
        await service.download(a, tmp_path / "x", max_bytes=2500)


def test_agent_spec_becomes_a_timeline():
    ids = [str(uuid.uuid4()) for _ in range(5)]
    spec = VideoEditSpec(
        title="Launch",
        clips=[{"asset_id": ids[0], "start_s": 1, "end_s": 3}, {"asset_id": ids[1], "seconds": 2, "crossfade": True}],
        voiceover_asset_id=ids[2], music_asset_id=ids[3], subtitles_asset_id=ids[4], burn_subtitles=False,
        texts=[{"text": "Now available", "position": "top"}], presets=["vertical", "square"],
    )  # fmt: skip
    t = spec_to_timeline(spec)
    assert [c.transition.type for c in t.clips] == ["cut", "crossfade"] and t.clips[0].out_s == 3
    assert [(a.role, a.loop) for a in t.audio] == [("voiceover", False), ("music", True)]
    assert t.captions.mode == "soft" and t.overlays[0].position == "top"


# ---------------------------------------------------------------------------- real renders


def _ff(work: Path, name: str, *args: str) -> None:
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args, str(work / name)], check=True
    )


@pytest.fixture
def media_dir(tmp_path: Path) -> Path:
    src = tmp_path / "src"
    src.mkdir()
    if not FFMPEG:
        return src
    _ff(src, "c1.mp4", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=2", "-f", "lavfi", "-i",
        "sine=frequency=330:duration=2", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest")  # fmt: skip
    _ff(src, "c2.mp4", "-f", "lavfi", "-i", "testsrc2=size=240x320:rate=30:duration=2", "-c:v", "libx264",
        "-pix_fmt", "yuv420p")  # fmt: skip
    _ff(src, "c3.png", "-f", "lavfi", "-i", "smptebars=size=320x320", "-frames:v", "1")
    _ff(src, "vo.wav", "-f", "lavfi", "-i", "sine=frequency=880:duration=3")
    (src / "subs.srt").write_text(
        "1\n00:00:00,200 --> 00:00:01,800\nFirst caption\n\n2\n00:00:02,000 --> 00:00:04,000\nSecond\n"
    )
    return src


def _assets(src: Path, ws: uuid.UUID) -> dict[str, InputAsset]:
    kinds = {"c1.mp4": ("video", "video/mp4"), "c2.mp4": ("video", "video/mp4"), "c3.png": ("image", "image/png"),
             "vo.wav": ("audio", "audio/wav"), "subs.srt": ("document", "text/plain")}  # fmt: skip
    return {
        n: InputAsset(uuid.uuid4(), n, k, m, (src / n).stat().st_size, "0" * 64, f"ws/{ws}/{n}")
        for n, (k, m) in kinds.items()
    }


async def _render(monkeypatch, src: Path, mode: str, preset: str = "draft") -> tuple[dict, dict]:
    ws = uuid.uuid4()
    assets = _assets(src, ws)
    by_id = {a.id: a for a in assets.values()}
    stored: dict = {}

    async def fake_load(ws_id, ids):
        assert ws_id == ws
        return {i: by_id[i] for i in ids}

    async def fake_download(a, path, max_bytes):
        shutil.copyfile(src / a.name, path)

    async def fake_store(ctx, inp, preset, built, out, version, render_s):
        argv = ["ffprobe", "-v", "error", "-show_entries",
                "format=duration:stream=codec_type,codec_name,width,height", "-of", "json", str(out)]  # fmt: skip
        done = await asyncio.to_thread(subprocess.run, argv, capture_output=True, text=True, check=True)
        probe = done.stdout
        stored.update(probe=json.loads(probe), roles=built.roles, version=version, notes=built.notes)
        return uuid.uuid4()

    monkeypatch.setattr(render_mod, "load_assets", fake_load)
    monkeypatch.setattr(render_mod, "download", fake_download)
    monkeypatch.setattr(render_mod, "store_output", fake_store)
    t = {
        "clips": [
            {"asset_id": str(assets["c1.mp4"].id), "in_s": 0.2},
            {"asset_id": str(assets["c2.mp4"].id), "transition": {"type": "crossfade", "duration_s": 0.4}},
            {"asset_id": str(assets["c3.png"].id), "duration_s": 1.5},
        ],
        "audio": [{"asset_id": str(assets["vo.wav"].id), "role": "voiceover", "start_s": 0.3}],
        "overlays": [{"text": "Hello 'world'; [x]", "start_s": 0, "end_s": 2, "background": True}],
        "captions": {"asset_id": str(assets["subs.srt"].id), "mode": mode},
    }
    ctx = _ctx(ws)
    out = await asyncio.wait_for(
        render_mod.render(
            ctx, RenderIn.model_validate({"timeline": t, "preset": preset, "quality": "draft"})
        ),
        180,
    )
    assert ctx.notes[-1][1] == "saving" and any(n.startswith("rendering") for _, n in ctx.notes)  # type: ignore[attr-defined]
    return out, stored


@needs_ffmpeg
async def test_real_render_with_soft_subtitles(monkeypatch, media_dir):
    out, stored = await _render(monkeypatch, media_dir, "soft", "square")
    streams = stored["probe"]["streams"]
    assert [s["codec_name"] for s in streams] == ["h264", "aac", "mov_text"]
    assert (streams[0]["width"], streams[0]["height"]) == (1080, 1080)
    # 1.8 s + 2 s - 0.4 s crossfade + 1.5 s
    assert (
        out["duration_s"] == pytest.approx(4.9)
        and abs(float(stored["probe"]["format"]["duration"]) - 4.9) < 0.15
    )
    roles = {r["role"] for r in stored["roles"]}
    assert roles == {"clip", "voiceover", "captions:soft"} and len(stored["roles"]) == 5
    assert stored["version"].startswith("ffmpeg version")


@pytest.mark.skipif(not _has_filter("subtitles"), reason="FFmpeg without libass (cannot burn subtitles)")
async def test_real_render_with_burned_subtitles(monkeypatch, media_dir):
    out, stored = await _render(monkeypatch, media_dir, "burn")
    assert [s["codec_type"] for s in stored["probe"]["streams"]] == ["video", "audio"]
    assert out["width"] == 640 and out["duration_s"] == pytest.approx(4.9)


@needs_ffmpeg
async def test_a_file_that_is_not_media_fails_cleanly(monkeypatch, media_dir):
    (media_dir / "c1.mp4").write_bytes(b"#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:0\n#EXTINF:1,\n/etc/passwd\n")
    with pytest.raises(JobFailed, match="could not be read"):
        await _render(monkeypatch, media_dir, "soft")
