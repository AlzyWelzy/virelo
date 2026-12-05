# SPDX-License-Identifier: AGPL-3.0-or-later
"""Regression tests from the pre-launch hardening pass over media, creative, coding, hub, jobs and operations."""

from __future__ import annotations

import asyncio
import contextlib
import io
import uuid
from types import SimpleNamespace

import pytest
from PIL import Image
from pydantic import ValidationError

from virelo.jobs import handlers  # noqa: F401  (registers kinds)
from virelo.jobs.base import KINDS, JobContext, JobFailed
from virelo.jobs.handlers import media


def _ctx(kind: str = "x", ws: uuid.UUID | None = None) -> JobContext:
    ctx = JobContext(
        job_id=uuid.uuid4(), workspace_id=ws or uuid.uuid4(), user_id=uuid.uuid4(), kind=kind, input={}
    )

    async def no_progress(fraction, note=""):
        pass

    ctx.progress = no_progress  # type: ignore[method-assign]  (outside an activity)
    ctx.heartbeat = lambda note="": None  # type: ignore[method-assign]
    return ctx


def _png(w: int, h: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (10, 20, 30)).save(buf, "PNG")
    return buf.getvalue()


class _FakeSession:
    def __init__(self, rows: dict):
        self.rows = rows

    async def get(self, _model, key, **_kw):
        return self.rows.get(key)


def _fake_db(rows: dict):
    @contextlib.asynccontextmanager
    async def db_session(*_a, **_kw):
        yield _FakeSession(rows)

    return db_session


# ---------------------------------------------------------------------------- jobs: inputs


def test_image_sizes_are_rounded_to_the_models_16_pixel_blocks():
    m = media.ImageGenerateIn(prompt="x", width=1000, height=1023)
    assert (m.width, m.height) == (992, 1008)
    assert media.ImageGenerateIn(prompt="x", width=256, height=2048).width == 256


@pytest.mark.parametrize("text", ["   ", "\n\t", "　"])
@pytest.mark.parametrize("engine", ["kokoro", "qwen3"])
def test_blank_speech_text_is_refused(text, engine):
    with pytest.raises(ValidationError):
        media.TTSIn(text=text, engine=engine)


@pytest.mark.parametrize("lang,want", [("de-DE", "de"), ("EN_us", "en"), ("pt-BR", "pt"), ("auto", "auto")])
def test_qwen_regional_language_codes_become_base_codes(lang, want):
    assert media.TTSIn(text="Hallo", engine="qwen3", lang=lang).lang == want


def test_qwen_unknown_language_and_speaker_with_description_are_refused():
    with pytest.raises(ValidationError):
        media.TTSIn(text="x", engine="qwen3", lang="xx-YY")
    with pytest.raises(ValidationError):
        media.TTSIn(text="x", engine="qwen3", speaker="aiden", voice_description="a calm voice")


def test_image_size_reads_headers_and_refuses_non_images():
    assert media._image_size(_png(40, 30)) == (40, 30)
    with pytest.raises(JobFailed, match="could not be read as an image"):
        media._image_size(b"not an image at all")


async def test_upscale_refuses_images_larger_than_4_megapixels(monkeypatch):
    called = []

    async def fake_input(ctx, asset_id, kinds, limit):
        return SimpleNamespace(id=asset_id, name="big.png"), _png(2049, 2048)

    async def fake_comfy(*a, **kw):
        called.append(1)

    monkeypatch.setattr(media, "_input_asset", fake_input)
    monkeypatch.setattr(media, "_comfy", fake_comfy)
    with pytest.raises(JobFailed, match="too large to upscale"):
        await media.image_upscale(_ctx(), media.ImageUpscaleIn(image_asset_id=uuid.uuid4()))
    assert not called


async def test_edit_and_image_to_video_refuse_unreadable_images(monkeypatch):
    async def fake_input(ctx, asset_id, kinds, limit):
        return SimpleNamespace(id=asset_id, name="x.heic"), b"\x00\x00\x00 ftypheic garbage"

    async def fake_comfy(*a, **kw):
        raise AssertionError("ComfyUI must not be called")

    monkeypatch.setattr(media, "_input_asset", fake_input)
    monkeypatch.setattr(media, "_comfy", fake_comfy)
    with pytest.raises(JobFailed):
        await media.image_edit(_ctx(), media.ImageEditIn(image_asset_id=uuid.uuid4(), prompt="x"))
    with pytest.raises(JobFailed):
        await media.video_generate(_ctx(), media.VideoGenerateIn(prompt="x", image_asset_id=uuid.uuid4()))


# ---------------------------------------------------------------------------- creative


def test_branding_an_unreadable_or_huge_image_fails_the_job_cleanly(monkeypatch):
    from virelo.creative import brand as brand_mod
    from virelo.creative.brand import BrandStyle, BrandView
    from virelo.creative.service import ImageBranding

    view = BrandView(
        id="k",
        name="k",
        style=BrandStyle(),
        fonts=[],
        logo_light_asset_id=None,
        logo_dark_asset_id=None,
        intro_asset_id=None,
        outro_asset_id=None,
    )
    b = ImageBranding(view, _png(64, 64), None)
    with pytest.raises(JobFailed, match="could not be read"):
        b.stamp(b"definitely not an image")
    monkeypatch.setattr(brand_mod, "MAX_BRAND_PIXELS", 100 * 100)
    with pytest.raises(JobFailed, match="too large"):
        b.stamp(_png(101, 100))
    assert b.stamp(_png(100, 100)).startswith(b"\x89PNG")


async def test_brand_fonts_whose_files_were_deleted_are_dropped(monkeypatch):
    from virelo.creative import service

    ws = uuid.uuid4()
    kept, gone = uuid.uuid4(), uuid.uuid4()
    kit = SimpleNamespace(
        id=uuid.uuid4(),
        workspace_id=ws,
        name="Kit",
        style={},
        fonts=[
            {"asset_id": str(kept), "family": "Inter", "role": "heading", "format": "ttf"},
            {"asset_id": str(gone), "family": "Lora", "role": "body", "format": "ttf"},
        ],
        logo_light_asset_id=None,
        logo_dark_asset_id=None,
        intro_asset_id=None,
        outro_asset_id=None,
    )

    class S(_FakeSession):
        async def scalars(self, _stmt):
            return [kept]

    @contextlib.asynccontextmanager
    async def db_session(*_a, **_kw):
        yield S({kit.id: kit})

    monkeypatch.setattr(service, "db_session", db_session)
    view = await service.load_brand(ws, kit.id)
    assert [f.asset_id for f in view.fonts] == [str(kept)]


# ---------------------------------------------------------------------------- coding and hub jobs


def test_jobs_that_need_their_own_endpoint_are_not_direct():
    for name in ("coding.init", "coding.push", "hub.import", "voice.prepare"):
        assert KINDS[name].direct is False, name


@pytest.mark.parametrize(
    "project",
    [
        lambda ws: SimpleNamespace(id=uuid.uuid4(), workspace_id=uuid.uuid4(), status="creating", source={}),
        lambda ws: SimpleNamespace(id=uuid.uuid4(), workspace_id=ws, status="ready", source={}),
    ],
    ids=["another-workspace", "already-ready"],
)
async def test_coding_init_only_sets_up_a_new_project_of_its_own_workspace(monkeypatch, project):
    from virelo.jobs.handlers import coding

    ws = uuid.uuid4()
    p = project(ws)
    monkeypatch.setattr(coding, "db_session", _fake_db({p.id: p}))

    class NoSandbox:
        def __getattr__(self, name):
            raise AssertionError("the sandbox must not be touched")

    monkeypatch.setattr(coding, "SandboxClient", NoSandbox)
    with pytest.raises(JobFailed):
        await coding.init_project(_ctx("coding.init", ws), coding.InitIn(project_id=p.id))


async def test_hub_import_job_refuses_an_import_of_another_workspace(monkeypatch):
    from virelo.hub.content import ApplyIn
    from virelo.jobs.handlers import hub

    imp = SimpleNamespace(id=uuid.uuid4(), workspace_id=uuid.uuid4(), status="applying", storage_key="k")
    monkeypatch.setattr(hub, "db_session", _fake_db({imp.id: imp}))
    with pytest.raises(JobFailed, match="not waiting"):
        await hub.import_package(_ctx("hub.import"), hub.ImportJobIn(import_id=imp.id, decisions=ApplyIn()))


# ---------------------------------------------------------------------------- job runtime


async def test_keep_alive_heartbeats_until_cancelled(monkeypatch):
    from virelo.jobs import runtime

    beats = []
    monkeypatch.setattr(runtime.activity, "heartbeat", lambda *a: beats.append(a))
    task = asyncio.create_task(runtime._keep_alive(0.01))
    await asyncio.sleep(0.08)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    n = len(beats)
    assert n >= 3
    await asyncio.sleep(0.03)
    assert len(beats) == n


async def test_execute_job_heartbeats_while_a_long_handler_runs(monkeypatch):
    """A single long step (a speech generation) must not outlive the heartbeat timeout."""
    from virelo.jobs import runtime
    from virelo.jobs.base import JobKind

    beats = []
    monkeypatch.setattr(runtime.activity, "heartbeat", lambda *a: beats.append(a))
    monkeypatch.setattr(runtime, "HEARTBEAT_EVERY_S", 0.01)

    class In(media.BaseModel):
        pass

    async def slow(ctx, inp):
        await asyncio.sleep(0.1)
        return {"ok": True}

    job = SimpleNamespace(workspace_id=uuid.uuid4(), created_by=None, kind="t.slow", input={})
    jid = uuid.uuid4()
    monkeypatch.setitem(
        KINDS, "t.slow", JobKind(name="t.slow", queue="cpu-default", input_model=In, handler=slow)
    )
    monkeypatch.setattr(runtime, "db_session", _fake_db({jid: job}))
    out = await runtime.execute_job(str(jid))
    assert out["ok"] and len(beats) >= 3
