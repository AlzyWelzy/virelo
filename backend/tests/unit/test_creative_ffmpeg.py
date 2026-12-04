# SPDX-License-Identifier: AGPL-3.0-or-later
"""FFmpeg command construction: argument lists only, generated names, no user text in the command, numbers
and labels in the filter graph, transitions, fitting, audio mixing and ducking, subtitles; and the runner's
limits. None of this needs FFmpeg installed."""

from __future__ import annotations

import shutil
import sys
import time
import uuid
from pathlib import Path

import pytest

from virelo.creative import ffmpeg as ff
from virelo.creative.brand import BrandStyle, BrandView, CaptionStyle, caption_force_style
from virelo.creative.presets import PRESETS
from virelo.creative.render import Media, build_plan
from virelo.creative.service import InputAsset
from virelo.creative.settings import CreativeSettings
from virelo.creative.timeline import Timeline
from virelo.jobs.base import JobFailed

EVIL = "'; rm -rf / #[x]:y=z,overlay=0:0 $(touch /tmp/pwn) `id` \\ %{pts}"


def _plan(**kw) -> ff.RenderPlan:
    p = ff.RenderPlan(width=1280, height=720, fps=30, background="#000000", **kw)
    return p


def _seg(p: ff.RenderPlan, name: str, **kw) -> ff.Segment:
    defaults = dict(still=False, src_in=0.0, duration=3.0, src_w=1280, src_h=720)
    return ff.Segment(input=p.add_input(name), **{**defaults, **kw})


def test_safe_names_only():
    for good in ("in00.mp4", "ov03.png", "subs.srt", "wm.png", "out.mp4"):
        assert ff.safe_name(good) == good
    for bad in (
        "../etc/passwd",
        "/etc/passwd",
        "a b.mp4",
        "http://x/y.mp4",
        "concat:a|b",
        "-i",
        "a;b",
        "x" * 80,
        "",
    ):
        with pytest.raises(ValueError):
            ff.safe_name(bad)


def test_numbers_are_plain_and_finite():
    assert (
        ff.num(1.0) == "1" and ff.num(0.5) == "0.5" and ff.num(2.123456) == "2.1235" and ff.num(-0.0) == "0"
    )
    assert ff.num(1e-9) == "0" and "e" not in ff.num(12345678.9)
    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError):
            ff.num(bad)


def test_every_input_is_restricted_to_local_files_and_known_demuxers():
    p = _plan()
    p.segments = [_seg(p, "in00.mp4"), _seg(p, "in01.png", still=True)]
    p.duration = 6
    argv = ff.build_argv(p, "/usr/bin/ffmpeg")
    assert argv[0] == "/usr/bin/ffmpeg" and isinstance(argv, list) and all(isinstance(a, str) for a in argv)
    idx = [i for i, a in enumerate(argv) if a == "-i"]
    assert [argv[i + 1] for i in idx] == ["in00.mp4", "in01.png"]
    for i in idx:
        assert argv[i - 4 : i] == ["-protocol_whitelist", "file", "-format_whitelist", ff.ALLOWED_DEMUXERS]
    for dangerous in ("hls", "concat", "http", "tcp", "data", "subfile", "lavfi"):
        assert dangerous not in ff.ALLOWED_DEMUXERS.split(",")
    assert argv[-1] == "out.mp4" and argv[-3:-1] == ["-f", "mp4"]
    assert "-nostdin" in argv and argv[argv.index("-t") + 1] == "6"
    assert argv[argv.index("-c:v") + 1] == "libx264" and argv[argv.index("-c:a") + 1] == "aac"
    assert argv[argv.index("-pix_fmt") + 1] == "yuv420p" and "+faststart" in argv


def test_thread_pools_are_capped():
    # FFmpeg sizes thread pools by the host CPU count; every pool must be capped explicitly.
    p = _plan()
    p.segments = [_seg(p, "in00.mp4"), _seg(p, "in01.mp4")]
    p.duration = 6
    p.threads = 3
    argv = ff.build_argv(p, "ffmpeg")
    assert argv[argv.index("-filter_complex_threads") + 1] == "3"
    for i in [i for i, a in enumerate(argv) if a == "-i"]:
        assert argv[i - 6 : i - 4] == ["-threads", "2"]
    assert argv[argv.index("-c:a") :].count("-threads") == 1
    assert argv[len(argv) - 1 - argv[::-1].index("-threads") + 1] == "3"


def test_probe_command_is_restricted_too():
    argv = ff.probe_argv("ffprobe", "in00.mp4")
    assert argv[-1] == "in00.mp4" and "-protocol_whitelist" in argv and "-format_whitelist" in argv
    with pytest.raises(ValueError):
        ff.probe_argv("ffprobe", "../x")


def test_cut_and_crossfade_offsets():
    p = _plan()
    p.segments = [
        _seg(p, "a.mp4", duration=4),
        _seg(p, "b.mp4", duration=3, transition="crossfade", xfade=1.0),
        _seg(p, "c.mp4", duration=2, transition="cut"),
        _seg(p, "d.mp4", duration=5, transition="crossfade", xfade=0.5),
    ]
    assert ff.segment_starts(p.segments) == [0, 3.0, 6.0, 7.5]
    assert ff.timeline_length(p.segments) == 12.5
    graph, v, a = ff.build_graph(p)
    assert "[v0][v1]xfade=transition=fade:duration=1:offset=3[jv1]" in graph
    assert "[a0][a1]acrossfade=d=1:c1=tri:c2=tri[ja1]" in graph
    assert "[jv1][ja1][v2][a2]concat=n=2:v=1:a=1[jv2][ja2]" in graph
    assert "[jv2][v3]xfade=transition=fade:duration=0.5:offset=7.5[jv3]" in graph
    assert (v, a) == ("[vout]", "[aout]")


def test_crossfades_are_clamped_to_the_clips():
    p = _plan()
    p.segments = [
        _seg(p, "a.mp4", duration=1.0, transition="crossfade", xfade=2.0),  # first clip: never a transition
        _seg(p, "b.mp4", duration=4.0, transition="crossfade", xfade=2.0),
    ]
    notes = ff.clamp_transitions(p.segments)
    assert p.segments[0].transition == "cut" and p.segments[0].xfade == 0
    assert p.segments[1].xfade == 0.45 and notes


@pytest.mark.parametrize(
    "fit,src,expect",
    [
        ("crop", (1920, 1080), "force_original_aspect_ratio=increase,crop=1280:720"),
        ("pad", (1080, 1920), "pad=1280:720:(ow-iw)/2:(oh-ih)/2:color=0x000000"),
        ("smart", (1440, 1080), "force_original_aspect_ratio=increase,crop=1280:720"),  # 4:3 -> crop
        ("smart", (1080, 1920), "gblur=sigma=40"),  # 9:16 -> blurred background
    ],
)
def test_fit_modes(fit, src, expect):
    p = _plan()
    p.segments = [_seg(p, "a.mp4", fit=fit, src_w=src[0], src_h=src[1])]
    graph, _, _ = ff.build_graph(p)
    assert expect in graph


def test_crop_focus_moves_the_window():
    p = _plan()
    p.segments = [_seg(p, "a.mp4", fit="crop", focus_x=0.0, focus_y=1.0)]
    assert "crop=1280:720:(iw-1280)*0:(ih-720)*1" in ff.build_graph(p)[0]


def test_stills_are_repeated_for_their_duration():
    p = _plan()
    p.segments = [_seg(p, "a.png", still=True, duration=2.0)]
    graph = ff.build_graph(p)[0]
    assert "loop=loop=59:size=1:start=0" in graph and "anullsrc=r=48000" in graph and "]trim=" not in graph


def test_clip_audio_or_silence():
    p = _plan()
    p.segments = [_seg(p, "a.mp4", audio=True, volume=0.5, src_in=1.25), _seg(p, "b.mp4", audio=False)]
    graph = ff.build_graph(p)[0]
    assert "[0:a:0]atrim=start=1.25:duration=3" in graph and "volume=0.5" in graph
    assert "anullsrc=r=48000:cl=stereo,atrim=duration=3" in graph and "[1:a:0]" not in graph


def test_voiceover_music_ducking_and_loop():
    p = _plan()
    p.segments = [_seg(p, "a.mp4", duration=10)]
    vo = ff.AudioPlacement(p.add_input("vo.wav"), "voiceover", at=1.5, src_in=0, duration=5, fade_in=0.2)
    mu = ff.AudioPlacement(
        p.add_input("mu.mp3", loop=True),
        "music",
        at=0,
        src_in=0,
        duration=10,
        volume=0.4,
        fade_out=2,
        duck=True,
    )
    fx = ff.AudioPlacement(p.add_input("fx.wav"), "sfx", at=9, src_in=0, duration=1)
    p.audio = [vo, mu, fx]
    p.duration = 10
    graph = ff.build_graph(p)[0]
    assert "adelay=delays=1500:all=1[au0]" in graph and "afade=t=in:st=0:d=0.2" in graph
    assert "afade=t=out:st=8:d=2[au1]" in graph and "adelay=delays=9000:all=1[au2]" in graph
    assert "[au0]apad=whole_dur=10[vbus]" in graph and "[vbus]asplit=2[vmix][sc0]" in graph
    assert "[au1][sc0]sidechaincompress=" in graph
    assert "[ja" not in graph  # one segment: no joins
    assert "[a0][vmix][md0][au2]amix=inputs=4:duration=first" in graph
    argv = ff.build_argv(p, "ffmpeg")
    assert argv[argv.index("mu.mp3") - 9 : argv.index("mu.mp3") - 5] == [
        "-stream_loop",
        "-1",
        "-threads",
        "2",
    ]


def test_music_without_voice_is_not_ducked():
    p = _plan()
    p.segments = [_seg(p, "a.mp4")]
    p.audio = [ff.AudioPlacement(p.add_input("mu.mp3"), "music", at=0, src_in=0, duration=3, duck=True)]
    graph = ff.build_graph(p)[0]
    assert "sidechaincompress" not in graph and "[a0][au0]amix=inputs=2" in graph


def test_overlays_are_images_with_time_windows():
    p = _plan()
    p.segments = [_seg(p, "a.mp4")]
    p.overlays = [ff.OverlayPlacement(p.add_input("ov00.png"), 0.5, 2.25)]
    graph = ff.build_graph(p)[0]
    assert (
        "[jv" not in graph
        and "[v0][1:v:0]overlay=0:0:eof_action=repeat:enable='between(t,0.5,2.25)'[ov0]" in graph
    )


def test_burned_subtitles_use_generated_names_and_validated_style():
    p = _plan()
    p.segments = [_seg(p, "a.mp4")]
    style = caption_force_style(CaptionStyle(text_color="#FF8000", background=True), "Brand Sans")
    p.subtitles = ff.SubtitlePlan("subs.srt", "burn", force_style=style, fonts_dir="fonts")
    graph = ff.build_graph(p)[0]
    assert "subtitles=filename=subs.srt:fontsdir=fonts:force_style='FontName=Brand Sans," in graph
    assert "PrimaryColour=&H000080FF" in graph and "BorderStyle=3" in graph
    p.subtitles = ff.SubtitlePlan("subs.srt", "burn", force_style="FontName=x',y=1:z")
    with pytest.raises(ValueError):
        ff.build_graph(p)
    p.subtitles = ff.SubtitlePlan("../subs.srt", "burn")
    with pytest.raises(ValueError):
        ff.build_graph(p)


def test_soft_subtitles_are_muxed_as_mov_text():
    p = _plan()
    p.segments = [_seg(p, "a.mp4")]
    p.subtitles = ff.SubtitlePlan("subs.srt", "soft", language="deu", input=p.add_input("subs.srt"))
    p.duration = 3
    argv = ff.build_argv(p, "ffmpeg")
    assert "subtitles=" not in argv[argv.index("-filter_complex") + 1]
    i = argv.index("1:s:0")
    assert argv[i - 1] == "-map" and argv[i + 1 : i + 5] == [
        "-c:s",
        "mov_text",
        "-metadata:s:s:0",
        "language=deu",
    ]


def test_parse_probe_handles_rotation_and_bad_values():
    raw = {
        "format": {"format_name": "mov,mp4,m4a,3gp,3g2,mj2", "duration": "4.5"},
        "streams": [
            {"codec_type": "video", "width": 1920, "height": 1080, "side_data_list": [{"rotation": -90}]},
            {"codec_type": "audio"},
        ],
    }
    p = ff.parse_probe(raw)
    assert (p.width, p.height, p.duration, p.has_audio, p.is_still) == (1080, 1920, 4.5, True, False)
    img = ff.parse_probe(
        {
            "format": {"format_name": "png_pipe", "duration": "N/A"},
            "streams": [{"codec_type": "video", "width": 8, "height": 8}],
        }
    )
    assert img.is_still and img.duration is None
    assert ff.parse_probe({}).has_video is False


# ---------------------------------------------------------------------------- the plan from a timeline


def _media(kind: str, name: str, **probe) -> Media:
    aid = uuid.uuid4()
    defaults = {"video": dict(format="mov", duration=5.0, width=1280, height=720, has_video=True, has_audio=True),
                "image": dict(format="png_pipe", duration=None, width=800, height=800, has_video=True),
                "audio": dict(format="wav", duration=8.0, has_audio=True),
                "document": dict(format="", duration=None)}[kind]  # fmt: skip
    return Media(
        name, InputAsset(aid, name, kind, "x/y", 10, "0" * 64, f"k/{aid}"), ff.Probe(**{**defaults, **probe})
    )


def test_user_text_never_reaches_the_command(tmp_path: Path):
    clip, srt = _media("video", "in00.mp4"), _media("document", "in01.srt")
    (tmp_path / "in01.srt").write_text(f"1\n00:00:00,000 --> 00:00:02,000\n{EVIL}\n")
    media = {m.asset.id: m for m in (clip, srt)}
    t = Timeline.model_validate(
        {
            "clips": [{"asset_id": str(clip.asset.id), "label": EVIL[:200]}],
            "overlays": [{"text": EVIL, "end_s": 2}],
            "captions": {"asset_id": str(srt.asset.id), "mode": "burn"},
        }
    )
    built = build_plan(t, PRESETS["landscape"], "draft", media, tmp_path, CreativeSettings())
    argv = ff.build_argv(built.plan, "ffmpeg")
    joined = "\n".join(argv)
    for frag in ("rm -rf", "touch", "$(", "`id`", "%{pts}", "/tmp/pwn"):
        assert frag not in joined
    assert (tmp_path / "ov00.png").read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    written = (tmp_path / "subs.srt").read_text()
    assert "{" not in written and "\\" not in written and "rm -rf" in written  # text kept, markup removed


def test_plan_with_brand_intro_outro_watermark_and_offsets(tmp_path: Path):
    intro, outro = _media("video", "in00.mp4", duration=2.0), _media("image", "in01.png")
    logo = _media("image", "in02.png", width=200, height=100)
    c1, c2 = _media("video", "in03.mp4", duration=6.0), _media("image", "in04.jpg")
    vo, srt = _media("audio", "in05.wav", duration=20.0), _media("document", "in06.srt")
    from PIL import Image

    Image.new("RGBA", (200, 100), (255, 255, 255, 255)).save(tmp_path / "in02.png")
    (tmp_path / "in06.srt").write_text("1\n00:00:00,500 --> 00:00:01,500\nHi\n")
    media = {m.asset.id: m for m in (intro, outro, logo, c1, c2, vo, srt)}
    brand = BrandView(
        "k", "Kit", BrandStyle(), [], str(logo.asset.id), None, str(intro.asset.id), str(outro.asset.id)
    )
    t = Timeline.model_validate(
        {
            "clips": [
                {"asset_id": str(c1.asset.id), "in_s": 1, "out_s": 5},
                {
                    "asset_id": str(c2.asset.id),
                    "duration_s": 3,
                    "transition": {"type": "crossfade", "duration_s": 1},
                },
            ],
            "audio": [{"asset_id": str(vo.asset.id), "role": "voiceover", "start_s": 0.5}],
            "overlays": [{"text": "Hello", "start_s": 0, "end_s": 100}],
            "captions": {"asset_id": str(srt.asset.id), "mode": "burn"},
        }
    )
    b = build_plan(t, PRESETS["vertical"], "standard", media, tmp_path, CreativeSettings(), brand=brand)
    roles = [s.role for s in b.plan.segments]
    assert roles == ["intro", "clip", "clip", "outro"]
    # intro 2 s, clip 4 s, still 3 s with a 1 s crossfade, outro (image) 4 s
    assert (b.main_start, b.main_end, b.total) == (2.0, 8.0, 12.0)
    assert b.plan.segments[1].transition == "cut"  # never crossfade out of the intro
    assert b.plan.audio[0].at == 2.5 and b.plan.audio[0].duration == 5.5  # cut at the end of the main part
    assert [(o.start, o.end) for o in b.plan.overlays] == [(2.0, 8.0), (2.0, 8.0)]  # text, then watermark
    assert (tmp_path / "subs.srt").read_text().startswith("1\n00:00:02,500 --> 00:00:03,500")
    assert {r["role"] for r in b.roles} == {
        "intro",
        "outro",
        "clip",
        "voiceover",
        "watermark",
        "captions:burn",
    }
    assert b.plan.width == 1080 and b.plan.height == 1920 and b.plan.crf == 21


def test_plan_enforces_platform_limits(tmp_path: Path):
    long = _media("video", "in00.mp4", duration=100.0)
    media = {long.asset.id: long}
    t = Timeline.model_validate({"clips": [{"asset_id": str(long.asset.id)}]})
    with pytest.raises(JobFailed, match="at most 60 s"):
        build_plan(t, PRESETS["instagram_feed"], "draft", media, tmp_path, CreativeSettings())
    b = build_plan(
        t, PRESETS["instagram_feed"], "draft", media, tmp_path, CreativeSettings(), trim_to_max=True
    )
    assert b.total == 60 and b.notes
    st = CreativeSettings(max_output_seconds=30)
    with pytest.raises(JobFailed, match="at most 30 s"):
        build_plan(t, PRESETS["landscape"], "draft", media, tmp_path, st)


def test_plan_rejects_wrong_kinds_and_empty_ranges(tmp_path: Path):
    aud, vid = _media("audio", "in00.wav"), _media("video", "in01.mp4", duration=3.0, has_audio=False)
    media = {m.asset.id: m for m in (aud, vid)}
    st = CreativeSettings()
    with pytest.raises(JobFailed, match="must be a video or an image"):
        build_plan(
            Timeline.model_validate({"clips": [{"asset_id": str(aud.asset.id)}]}),
            PRESETS["draft"],
            "draft",
            media,
            tmp_path,
            st,
        )
    with pytest.raises(JobFailed, match="past the end"):
        build_plan(
            Timeline.model_validate({"clips": [{"asset_id": str(vid.asset.id), "in_s": 3}]}),
            PRESETS["draft"],
            "draft",
            media,
            tmp_path,
            st,
        )
    bad_audio = {"clips": [{"asset_id": str(vid.asset.id)}], "audio": [{"asset_id": str(vid.asset.id)}]}
    with pytest.raises(JobFailed, match="has no sound"):
        build_plan(Timeline.model_validate(bad_audio), PRESETS["draft"], "draft", media, tmp_path, st)
    srt = _media("document", "in02.srt")
    media[srt.asset.id] = srt
    (tmp_path / "in02.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nx\n")
    caps = {"clips": [{"asset_id": str(vid.asset.id)}], "captions": {"asset_id": str(srt.asset.id)}}
    with pytest.raises(JobFailed, match="cannot burn in subtitles"):
        build_plan(
            Timeline.model_validate(caps), PRESETS["draft"], "draft", media, tmp_path, st, has_libass=False
        )


# ---------------------------------------------------------------------------- the runner


@pytest.mark.skipif(not shutil.which("sleep"), reason="needs sleep")
async def test_run_enforces_the_wall_clock_limit(tmp_path: Path):
    t0 = time.monotonic()
    with pytest.raises(ff.FFmpegError, match="longer than"):
        await ff.run(
            ["sleep", "30"], tmp_path, timeout=0.5, cpu_s=10, max_file_bytes=1024, max_memory_bytes=0
        )
    assert time.monotonic() - t0 < 5


async def test_run_reports_failures_and_uses_a_clean_environment(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("VIRELO_SESSION_SECRET", "do-not-leak")
    code = "import os,sys; sys.stdout.write(repr(sorted(os.environ))); sys.stderr.write('boom'); sys.exit(3)"
    with pytest.raises(ff.FFmpegError, match="boom"):
        await ff.run(
            [sys.executable, "-c", code],
            tmp_path,
            timeout=20,
            cpu_s=20,
            max_file_bytes=1024,
            max_memory_bytes=0,
        )
    out, _ = await ff.run(
        [sys.executable, "-c", "import os,sys; sys.stdout.write(' '.join(sorted(os.environ)))"],
        tmp_path, timeout=20, cpu_s=20, max_file_bytes=1024**2, max_memory_bytes=0,
    )  # fmt: skip
    assert "VIRELO_SESSION_SECRET" not in out.decode() and "PATH" in out.decode()


async def test_run_file_size_limit(tmp_path: Path):
    code = "open('big.bin','wb').write(b'x' * 200000)"
    with pytest.raises(ff.FFmpegError):
        await ff.run(
            [sys.executable, "-c", code],
            tmp_path,
            timeout=20,
            cpu_s=20,
            max_file_bytes=50000,
            max_memory_bytes=0,
        )
