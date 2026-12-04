# SPDX-License-Identifier: AGPL-3.0-or-later
"""FFmpeg: probing inputs, building the render command, and running it with limits.

Safety rules, enforced here:

- FFmpeg and ffprobe are started with an argument list, never through a shell.
- Every input is a file that the job itself wrote into a private scratch directory, under a generated name
  (`in03.mp4`); the process runs with that directory as its working directory, so no path in the command
  comes from a user.
- Inputs may only use the `file` protocol and a fixed list of demuxers (no playlists, no network, no
  concat scripts), so a crafted "video" cannot make FFmpeg read other files or fetch URLs.
- User text never enters the filter graph. Text overlays and the watermark are rendered to PNG by Pillow;
  subtitles are re-written by `subtitles.py`; caption styling comes from validated brand values.
- Numbers in the graph are formatted from validated floats; labels are generated.
- The process gets CPU-time, file-size and data-size (heap) limits, a wall-clock timeout, a lower priority, and
  is killed with its process group if the job is cancelled.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import os
import re
import signal
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

ALLOWED_DEMUXERS = "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,png_pipe,jpeg_pipe,webp_pipe,gif,image2,wav,mp3,ogg,flac,aac,srt"
_SAFE_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}$")
SR = 48000
AFMT = f"aformat=sample_fmts=fltp:sample_rates={SR}:channel_layouts=stereo"


class FFmpegError(Exception):
    """FFmpeg or ffprobe failed. `message` is safe to show to the user."""


def safe_name(name: str) -> str:
    """Names inside the scratch directory are generated; refuse anything else outright."""
    if not _SAFE_NAME.match(name) or ".." in name:
        raise ValueError(f"unsafe scratch file name: {name!r}")
    return name


def num(x: float) -> str:
    """Format a number for the filter graph (no exponent, no locale, finite)."""
    if not math.isfinite(x):
        raise ValueError("non-finite number in filter graph")
    s = f"{x:.4f}".rstrip("0").rstrip(".")
    return s if s not in ("", "-0") else "0"


def input_args(name: str) -> list[str]:
    return ["-protocol_whitelist", "file", "-format_whitelist", ALLOWED_DEMUXERS, "-i", safe_name(name)]


# ---------------------------------------------------------------------------- probing


@dataclass(frozen=True)
class Probe:
    format: str
    duration: float | None
    width: int | None = None
    height: int | None = None
    has_video: bool = False
    has_audio: bool = False
    has_subtitles: bool = False

    @property
    def is_still(self) -> bool:
        return self.has_video and (self.format.endswith("_pipe") or self.format in ("image2", "gif"))


def parse_probe(raw: dict) -> Probe:
    fmt = raw.get("format") or {}
    streams = raw.get("streams") or []
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    width = height = None
    if v:
        width, height = int(v.get("width") or 0) or None, int(v.get("height") or 0) or None
        rot = 0
        for sd in v.get("side_data_list") or []:
            with contextlib.suppress(TypeError, ValueError):
                rot = int(float(sd.get("rotation", 0)))
        if abs(rot) % 180 == 90 and width and height:
            width, height = height, width
    dur = None
    with contextlib.suppress(TypeError, ValueError):
        dur = float(fmt.get("duration"))
    if dur is None and v:
        with contextlib.suppress(TypeError, ValueError):
            dur = float(v.get("duration"))
    if dur is not None and not (0 < dur < 1e7):
        dur = None
    return Probe(
        format=str(fmt.get("format_name") or ""),
        duration=dur,
        width=width,
        height=height,
        has_video=v is not None,
        has_audio=any(s.get("codec_type") == "audio" for s in streams),
        has_subtitles=any(s.get("codec_type") == "subtitle" for s in streams),
    )


def probe_argv(ffprobe: str, name: str) -> list[str]:
    return [
        ffprobe,
        "-v", "error",
        "-hide_banner",
        "-protocol_whitelist", "file",
        "-format_whitelist", ALLOWED_DEMUXERS,
        "-show_entries", "format=format_name,duration:stream=codec_type,width,height,duration:stream_side_data=rotation",
        "-of", "json",
        safe_name(name),
    ]  # fmt: skip


# ---------------------------------------------------------------------------- the render plan


@dataclass
class Segment:
    """One picture on the video track, already resolved against its probed source."""

    input: int
    still: bool
    src_in: float
    duration: float
    src_w: int
    src_h: int
    fit: str = "smart"
    focus_x: float = 0.5
    focus_y: float = 0.5
    transition: str = "cut"  # into this segment
    xfade: float = 0.0
    audio: bool = False  # use the source's own audio
    volume: float = 1.0
    role: str = "clip"  # clip | intro | outro


@dataclass
class AudioPlacement:
    input: int
    role: str  # voiceover | music | sfx
    at: float  # absolute position on the output timeline
    src_in: float
    duration: float
    volume: float = 1.0
    fade_in: float = 0.0
    fade_out: float = 0.0
    duck: bool = False


@dataclass
class OverlayPlacement:
    input: int  # a full-frame transparent PNG
    start: float
    end: float


@dataclass
class SubtitlePlan:
    name: str  # SRT in the scratch directory
    mode: str  # burn | soft
    force_style: str = ""
    fonts_dir: str | None = None
    language: str = "und"
    input: int | None = None  # soft subtitles: index of the SRT input


@dataclass
class RenderPlan:
    width: int
    height: int
    fps: int
    background: str  # #rrggbb
    inputs: list[tuple[str, bool]] = field(default_factory=list)  # (scratch name, loop forever)
    segments: list[Segment] = field(default_factory=list)
    audio: list[AudioPlacement] = field(default_factory=list)
    overlays: list[OverlayPlacement] = field(default_factory=list)
    subtitles: SubtitlePlan | None = None
    duration: float = 0.0  # output length (after any trim)
    x264_preset: str = "medium"
    crf: int = 21
    threads: int = 4
    output: str = "out.mp4"

    def add_input(self, name: str, loop: bool = False) -> int:
        self.inputs.append((safe_name(name), loop))
        return len(self.inputs) - 1


def timeline_length(segments: list[Segment]) -> float:
    total = 0.0
    for i, s in enumerate(segments):
        total += s.duration - (s.xfade if i > 0 and s.transition == "crossfade" else 0.0)
    return total


def segment_starts(segments: list[Segment]) -> list[float]:
    starts, t = [], 0.0
    for i, s in enumerate(segments):
        if i > 0 and s.transition == "crossfade":
            t -= s.xfade
        starts.append(t)
        t += s.duration
    return starts


def clamp_transitions(segments: list[Segment]) -> list[str]:
    """A crossfade must be shorter than both clips it joins. Returns notes about what was shortened."""
    notes = []
    for i, s in enumerate(segments):
        if i == 0 or s.transition != "crossfade":
            s.xfade = 0.0 if i == 0 else s.xfade
            if i == 0:
                s.transition = "cut"
            continue
        limit = round(0.45 * min(s.duration, segments[i - 1].duration), 3)
        if s.xfade > limit:
            notes.append(f"crossfade into clip {i + 1} shortened to {limit:g} s")
            s.xfade = limit
        if s.xfade < 0.05:
            s.transition, s.xfade = "cut", 0.0
    return notes


def _fit_chain(seg: Segment, w: int, h: int, bg: str, n: int) -> tuple[list[str], str]:
    """Statements that scale/crop/pad input `src` to w x h. Returns (statements, output label)."""
    src = f"[{seg.input}:v:0]"
    out = f"[f{n}]"
    color = "0x" + bg[1:]
    mode = seg.fit
    if mode == "smart":
        r_src = seg.src_w / max(1, seg.src_h)
        r_dst = w / h
        mode = "crop" if max(r_src / r_dst, r_dst / r_src) <= 1.3 else "blur"
    if mode == "crop":
        x = f"(iw-{w})*{num(seg.focus_x)}"
        y = f"(ih-{h})*{num(seg.focus_y)}"
        return [f"{src}scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}:{x}:{y}{out}"], out
    if mode == "pad":
        return [
            (
                f"{src}scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
                f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color={color}{out}"
            )
        ], out
    # blur: the picture fitted inside the frame over a blurred, darkened copy that fills it
    return [
        f"{src}split=2[bgs{n}][fgs{n}]",
        f"[bgs{n}]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},gblur=sigma=40,eq=brightness=-0.12[bg{n}]",
        f"[fgs{n}]scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2[fg{n}]",
        f"[bg{n}][fg{n}]overlay=(W-w)/2:(H-h)/2{out}",
    ], out


def build_graph(plan: RenderPlan) -> tuple[str, str, str]:
    """The -filter_complex graph. Returns (graph, video output label, audio output label)."""
    if not plan.segments:
        raise ValueError("nothing to render")
    w, h, fps = plan.width, plan.height, plan.fps
    st: list[str] = []
    norm = f"fps={fps},format=yuv420p,setsar=1,settb=AVTB"
    for n, seg in enumerate(plan.segments):
        stmts, flab = _fit_chain(seg, w, h, plan.background, n)
        if seg.still:
            # Fit the single frame first (cheap), then repeat it for the clip's length.
            frames = max(1, round(seg.duration * fps))
            st += stmts
            st.append(
                f"{flab}loop=loop={frames - 1}:size=1:start=0,settb=AVTB,setpts=N/{fps}/TB,{norm}[v{n}]"
            )
        else:
            st.append(
                f"[{seg.input}:v:0]trim=start={num(seg.src_in)}:duration={num(seg.duration)},setpts=PTS-STARTPTS[t{n}]"
            )
            st += [s.replace(f"[{seg.input}:v:0]", f"[t{n}]", 1) for s in stmts[:1]] + stmts[1:]
            st.append(f"{flab}{norm}[v{n}]")
        d = num(seg.duration)
        if seg.audio:
            st.append(
                f"[{seg.input}:a:0]atrim=start={num(seg.src_in)}:duration={d},asetpts=PTS-STARTPTS,{AFMT},"
                f"volume={num(seg.volume)},apad=whole_dur={d},atrim=duration={d}[a{n}]"
            )
        else:
            st.append(f"anullsrc=r={SR}:cl=stereo,atrim=duration={d},{AFMT}[a{n}]")

    # Join the segments one after another: concat for cuts, xfade/acrossfade for crossfades.
    v, a, acc = "[v0]", "[a0]", plan.segments[0].duration
    for n, seg in enumerate(plan.segments[1:], start=1):
        if seg.transition == "crossfade" and seg.xfade > 0:
            st.append(
                f"{v}[v{n}]xfade=transition=fade:duration={num(seg.xfade)}:offset={num(acc - seg.xfade)}[jv{n}]"
            )
            st.append(f"{a}[a{n}]acrossfade=d={num(seg.xfade)}:c1=tri:c2=tri[ja{n}]")
            acc += seg.duration - seg.xfade
        else:
            st.append(f"{v}{a}[v{n}][a{n}]concat=n=2:v=1:a=1[jv{n}][ja{n}]")
            acc += seg.duration
        v, a = f"[jv{n}]", f"[ja{n}]"

    for k, ov in enumerate(plan.overlays):
        st.append(
            f"{v}[{ov.input}:v:0]overlay=0:0:eof_action=repeat:"
            f"enable='between(t,{num(ov.start)},{num(ov.end)})'[ov{k}]"
        )
        v = f"[ov{k}]"

    sub = plan.subtitles
    if sub and sub.mode == "burn":
        opts = f"filename={safe_name(sub.name)}"
        if sub.fonts_dir:
            opts += f":fontsdir={safe_name(sub.fonts_dir)}"
        if sub.force_style:
            if not re.fullmatch(r"[A-Za-z0-9=&,. \-]+", sub.force_style):
                raise ValueError("unsafe caption style")
            opts += f":force_style='{sub.force_style}'"
        st.append(f"{v}subtitles={opts}[subv]")
        v = "[subv]"
    st.append(f"{v}format=yuv420p[vout]")

    # Audio: the clips' own sound, voice-overs, music (ducked under the voice), sound effects.
    voices, music, sfx = [], [], []
    for k, ap in enumerate(plan.audio):
        chain = (
            f"[{ap.input}:a:0]atrim=start={num(ap.src_in)}:duration={num(ap.duration)},asetpts=PTS-STARTPTS,"
            f"{AFMT},volume={num(ap.volume)}"
        )
        if ap.fade_in > 0:
            chain += f",afade=t=in:st=0:d={num(min(ap.fade_in, ap.duration))}"
        if ap.fade_out > 0:
            fo = min(ap.fade_out, ap.duration)
            chain += f",afade=t=out:st={num(ap.duration - fo)}:d={num(fo)}"
        ms = round(ap.at * 1000)
        if ms > 0:
            chain += f",adelay=delays={ms}:all=1"
        label = f"[au{k}]"
        st.append(chain + label)
        {"voiceover": voices, "music": music}.get(ap.role, sfx).append((label, ap))

    mix = [a]
    ducked = [m for m in music if m[1].duck]
    if voices:
        if len(voices) == 1:
            st.append(f"{voices[0][0]}apad=whole_dur={num(acc)}[vbus]")
        else:
            st.append(
                "".join(lab for lab, _ in voices)
                + f"amix=inputs={len(voices)}:duration=longest:normalize=0,apad=whole_dur={num(acc)}[vbus]"
            )
        if ducked:
            outs = "".join(f"[sc{i}]" for i in range(len(ducked)))
            st.append(f"[vbus]asplit={len(ducked) + 1}[vmix]{outs}")
            mix.append("[vmix]")
        else:
            mix.append("[vbus]")
    for i, (lab, _ap) in enumerate(music):
        if voices and _ap.duck:
            j = ducked.index((lab, _ap))
            st.append(f"{lab}[sc{j}]sidechaincompress=threshold=0.02:ratio=8:attack=15:release=350[md{i}]")
            mix.append(f"[md{i}]")
        else:
            mix.append(lab)
    mix += [lab for lab, _ in sfx]
    if len(mix) == 1:
        st.append(f"{a}alimiter=limit=0.97:latency=1[aout]")
    else:
        st.append(
            "".join(mix)
            + f"amix=inputs={len(mix)}:duration=first:dropout_transition=0:normalize=0,alimiter=limit=0.97:latency=1[aout]"
        )
    return ";".join(st), "[vout]", "[aout]"


def build_argv(plan: RenderPlan, ffmpeg: str) -> list[str]:
    graph, vout, aout = build_graph(plan)
    threads = max(1, int(plan.threads))
    argv = [ffmpeg, "-hide_banner", "-nostdin", "-y", "-loglevel", "error", "-nostats", "-progress", "pipe:1"]
    # FFmpeg sizes every thread pool by the host's CPU count, not the container's share: on a 16-core host a
    # 3-clip render started ~240 threads. Cap the filter graph, each decoder and the encoder.
    argv += ["-filter_complex_threads", str(threads)]
    for name, loop in plan.inputs:
        if loop:
            argv += ["-stream_loop", "-1"]
        argv += ["-threads", str(min(2, threads)), *input_args(name)]
    argv += ["-filter_complex", graph, "-map", vout, "-map", aout]
    sub = plan.subtitles
    if sub and sub.mode == "soft" and sub.input is not None:
        argv += [
            "-map",
            f"{sub.input}:s:0",
            "-c:s",
            "mov_text",
            "-metadata:s:s:0",
            f"language={sub.language}",
        ]
    argv += [
        "-c:v", "libx264", "-preset", plan.x264_preset, "-crf", str(int(plan.crf)), "-pix_fmt", "yuv420p",
        "-profile:v", "high", "-r", str(int(plan.fps)),
        "-c:a", "aac", "-b:a", "192k", "-ar", str(SR), "-ac", "2",
        "-threads", str(threads),
        "-t", num(plan.duration),
        "-movflags", "+faststart", "-f", "mp4", safe_name(plan.output),
    ]  # fmt: skip
    return argv


# ---------------------------------------------------------------------------- running


def _limits(cpu_s: int, fsize: int, mem: int) -> Callable[[], None]:
    def apply() -> None:  # runs in the child between fork and exec
        import resource

        with contextlib.suppress(OSError):
            os.nice(5)
        limits = [(resource.RLIMIT_CPU, cpu_s), (resource.RLIMIT_FSIZE, fsize), (resource.RLIMIT_CORE, 0)]
        if mem:
            limits.append((resource.RLIMIT_DATA, mem))
        for lim, val in limits:
            with contextlib.suppress(ValueError, OSError):
                resource.setrlimit(lim, (val, val))

    return apply


def _env(cwd: Path) -> dict[str, str]:
    # A minimal environment: nothing from the worker's (no credentials), fontconfig caches in the scratch dir.
    return {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": str(cwd),
        "XDG_CACHE_HOME": str(cwd / ".cache"),
        "LANG": "C.UTF-8",
        # Fewer malloc arenas: less memory reserved per encoder thread.
        "MALLOC_ARENA_MAX": "2",
    }


def _kill(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)


def _tail(err: bytes) -> str:
    # The first lines name the cause; the rest is usually the consequences.
    text = [ln.strip() for ln in err.decode("utf-8", "replace").strip().splitlines() if ln.strip()]
    return " | ".join(text[:3])[:600]


async def run(
    argv: list[str],
    cwd: Path,
    *,
    timeout: float,
    cpu_s: int,
    max_file_bytes: int,
    max_memory_bytes: int,
    on_progress: Callable[[float], Awaitable[None]] | None = None,
) -> tuple[bytes, bytes]:
    """Run FFmpeg or ffprobe. `on_progress` gets output seconds from `-progress` lines."""
    proc = await asyncio.create_subprocess_exec(
        *argv,
        cwd=str(cwd),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=_env(cwd),
        start_new_session=True,
        preexec_fn=_limits(cpu_s, max_file_bytes, max_memory_bytes),
    )
    out = bytearray()
    err = bytearray()

    async def read_out() -> None:
        assert proc.stdout is not None
        async for line in proc.stdout:
            if on_progress is None:
                if len(out) < 4 * 1024**2:
                    out.extend(line)
                continue
            if line.startswith((b"out_time_us=", b"out_time_ms=")):
                with contextlib.suppress(ValueError):
                    await on_progress(int(line.split(b"=", 1)[1]) / 1e6)

    async def read_err() -> None:
        assert proc.stderr is not None
        while chunk := await proc.stderr.read(65536):
            err.extend(chunk)
            del err[:-16384]

    try:
        await asyncio.wait_for(asyncio.gather(read_out(), read_err(), proc.wait()), timeout)
    except TimeoutError as e:
        _kill(proc)
        raise FFmpegError(f"Rendering took longer than {timeout:g} seconds and was stopped.") from e
    finally:
        _kill(proc)  # cancelled job, or an error while reading
    if proc.returncode != 0:
        rc = proc.returncode
        if rc in (-signal.SIGXFSZ, 128 + signal.SIGXFSZ):
            raise FFmpegError("The output would be larger than this installation allows.")
        if rc in (-signal.SIGXCPU, -signal.SIGKILL):
            raise FFmpegError("Rendering used more CPU time or memory than this installation allows.")
        raise FFmpegError(f"FFmpeg failed: {_tail(bytes(err)) or f'exit code {rc}'}")
    return bytes(out), bytes(err)


async def probe(ffprobe: str, cwd: Path, name: str, timeout: float) -> Probe:
    try:
        out, _ = await run(
            probe_argv(ffprobe, name), cwd, timeout=timeout, cpu_s=int(timeout) + 5,
            max_file_bytes=16 * 1024**2, max_memory_bytes=0,
        )  # fmt: skip
    except FFmpegError as e:
        raise FFmpegError("A file could not be read as audio, video or an image.") from e
    try:
        return parse_probe(json.loads(out or b"{}"))
    except (ValueError, TypeError) as e:
        raise FFmpegError("A file could not be read as audio, video or an image.") from e


async def version(ffmpeg: str) -> str:
    try:
        proc = await asyncio.create_subprocess_exec(
            ffmpeg,
            "-hide_banner",
            "-version",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), 10)
    except (OSError, TimeoutError):
        return "unknown"
    first = out.decode("utf-8", "replace").splitlines()[:1]
    return first[0][:120] if first else "unknown"
