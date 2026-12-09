"""ffprobe wrapper, command planning and ffmpeg execution with progress."""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import re
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import Settings
from .exceptions import JobCancelled, TranscodeError
from .hardware import Encoder

log = logging.getLogger(__name__)

_TIME_RE = re.compile(r"^(\d+):(\d{2}):(\d{2})(?:\.(\d+))?$")


@dataclass(frozen=True)
class VideoInfo:
    """Everything we need to know about the input file."""

    duration: float | None
    width: int
    height: int
    fps: float | None
    v_codec: str | None
    a_codec: str | None
    v_bitrate_kbps: int | None
    a_bitrate_kbps: int | None
    size_bytes: int
    pix_fmt: str | None
    has_video: bool


@dataclass(frozen=True)
class Plan:
    """A ready-to-run ffmpeg command plus a human description of it."""

    mode: str  # "transcode" | "copy"
    command: list[str]
    description: str
    target_height: int | None  # set when the video is downscaled
    expected_seconds: float | None = None  # output length, when it differs


@dataclass(frozen=True)
class Progress:
    """One progress snapshot emitted by ffmpeg's ``-progress`` output."""

    out_seconds: float | None
    fps: float | None
    speed: float | None  # processing speed multiplier, e.g. 9.6
    out_bytes: int | None  # output file size so far
    frames: int | None


# Callbacks may be plain or async (editors await message updates).
ProgressCallback = Callable[[Progress], None | Awaitable[None]]


# ---------------------------------------------------------------------------
# ffprobe
# ---------------------------------------------------------------------------


def _to_float(value: Any) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _to_int(value: Any) -> int | None:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _parse_rate(raw: Any) -> float | None:
    """Parse an ffprobe frame rate like ``30000/1001`` or ``25/1``."""
    if not raw or raw in ("0/0", "N/A"):
        return None
    text = str(raw)
    if "/" in text:
        num, _, den = text.partition("/")
        try:
            value = int(num) / int(den)
        except (ValueError, ZeroDivisionError):
            return None
    else:
        try:
            value = float(text)
        except ValueError:
            return None
    return value if 0 < value < 1000 else None


def _parse_duration(raw: Any) -> float | None:
    """Parse ``HH:MM:SS.microseconds`` (ffprobe's ``out_time`` format)."""
    if not raw:
        return None
    match = _TIME_RE.match(str(raw).strip())
    if not match:
        return None
    hours, minutes, seconds, frac = match.groups()
    value = int(hours) * 3600 + int(minutes) * 60 + int(seconds)
    if frac:
        value += int(frac.ljust(6, "0")[:6]) / 1_000_000
    return value


def _rotation(stream: dict[str, Any]) -> int:
    for side_data in stream.get("side_data_list") or []:
        rotation = side_data.get("rotation")
        if rotation is not None:
            try:
                return int(rotation) % 360
            except (TypeError, ValueError):
                continue
    tags = stream.get("tags") or {}
    try:
        return int(tags.get("rotate") or 0) % 360
    except (TypeError, ValueError):
        return 0


def parse_ffprobe_output(data: dict[str, Any], *, size_bytes: int) -> VideoInfo:
    """Build :class:`VideoInfo` from decoded ffprobe JSON."""
    fmt = data.get("format") or {}
    streams = data.get("streams") or []

    video: dict[str, Any] | None = None
    audio: dict[str, Any] | None = None
    for stream in streams:
        codec_type = stream.get("codec_type")
        if codec_type == "video" and video is None:
            # Skip embedded cover art ("attached pictures").
            if (stream.get("disposition") or {}).get("attached_pic"):
                continue
            video = stream
        elif codec_type == "audio" and audio is None:
            audio = stream

    duration = _to_float(fmt.get("duration"))
    if duration is None:
        stream_durations = [
            value for value in (_to_float(s.get("duration")) for s in streams) if value is not None
        ]
        duration = max(stream_durations) if stream_durations else None

    width = height = 0
    fps: float | None = None
    v_codec: str | None = None
    v_bitrate: int | None = None
    pix_fmt: str | None = None
    if video is not None:
        width = int(video.get("width") or 0)
        height = int(video.get("height") or 0)
        if _rotation(video) % 180 == 90:
            width, height = height, width
        fps = _parse_rate(video.get("avg_frame_rate")) or _parse_rate(video.get("r_frame_rate"))
        v_codec = video.get("codec_name")
        v_bitrate = _to_int(video.get("bit_rate"))
        pix_fmt = video.get("pix_fmt")

    a_codec = audio.get("codec_name") if audio else None
    a_bitrate = _to_int(audio.get("bit_rate")) if audio else None

    return VideoInfo(
        duration=duration,
        width=width,
        height=height,
        fps=fps,
        v_codec=v_codec,
        a_codec=a_codec,
        v_bitrate_kbps=v_bitrate // 1000 if v_bitrate else None,
        a_bitrate_kbps=a_bitrate // 1000 if a_bitrate else None,
        size_bytes=size_bytes,
        pix_fmt=pix_fmt,
        has_video=video is not None,
    )


async def probe(path: str | Path, *, ffprobe: str = "ffprobe", timeout: float = 60.0) -> VideoInfo:
    """Run ffprobe on ``path`` and return parsed stream information."""
    path = Path(path)
    cmd = [
        ffprobe,
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        msg = f"ffprobe not found: {ffprobe!r} (install ffmpeg or set FFPROBE_PATH)"
        raise TranscodeError(msg) from exc
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except TimeoutError as exc:
        proc.kill()
        msg = "ffprobe timed out"
        raise TranscodeError(msg) from exc
    if proc.returncode != 0:
        detail = stderr.decode(errors="replace").strip()[:300] or "unknown error"
        msg = f"ffprobe failed: {detail}"
        raise TranscodeError(msg)
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError as exc:
        msg = "ffprobe returned invalid JSON"
        raise TranscodeError(msg) from exc

    try:
        size_bytes = path.stat().st_size
    except OSError:
        size_bytes = 0
    return parse_ffprobe_output(data, size_bytes=size_bytes)


# ---------------------------------------------------------------------------
# command planning
# ---------------------------------------------------------------------------


def _can_copy(info: VideoInfo, settings: Settings, *, target_height: int) -> bool:
    """Decide whether a re-encode would actually help.

    When the source is already H.264/AAC, small enough and below the
    bitrate threshold, remuxing (stream copy) is near-instant and keeps the
    original quality — re-encoding would only waste time and possibly grow
    the file.  ``target_height`` is the user's chosen (or default) output
    height: a copy is only allowed when it already satisfies it.
    """
    if not info.has_video:
        return False
    if info.v_codec != "h264":
        return False
    if info.a_codec not in (None, "aac", "mp3"):
        return False
    if info.height > target_height:
        return False
    if info.fps is not None and info.fps > settings.max_fps + 0.5:
        return False
    if info.v_bitrate_kbps is None:
        return False
    return info.v_bitrate_kbps <= settings.copy_below_bitrate_kbps


_QUALITY_STANDARD = "standard"
_QUALITY_LOSSLESS = "lossless"


def _lossless_cap_kbps(info: VideoInfo, settings: Settings) -> int | None:
    """Hard ceiling for the "no quality loss" mode, in kbps.

    ``LOSSLESS_MAX_RATIO`` (default 0.75) is the largest fraction of the
    source video bitrate the encoder may spend, so the output is always
    meaningfully smaller than the input.  ``None`` means "no ceiling" (the
    bitrate is unknown, so plain CRF is used and the caller's no-gain
    fallback may still send the original file).
    """
    if not info.v_bitrate_kbps:
        return None
    cap = int(info.v_bitrate_kbps * settings.lossless_max_ratio)
    return max(100, cap)


def build_plan(
    info: VideoInfo,
    settings: Settings,
    encoder: Encoder,
    *,
    input_path: str | Path,
    output_path: str | Path,
    quality: str = "standard",
    target_height: int | None = None,
) -> Plan:
    """Build the full ffmpeg command for this input.

    :param quality: ``"standard"`` (CRF 23-style, the encoder's usual
        quality) or ``"lossless"`` (visually lossless: x264 at
        ``CRF_LOSSLESS``, guaranteed to never degrade quality).
    :param target_height: maximum output height chosen by the user;
        ``None`` falls back to ``settings.max_height``.  The video is only
        scaled when it is larger — never upscaled.
    """
    input_path = str(input_path)
    output_path = str(output_path)
    effective_height = target_height or settings.max_height

    head = ["-hide_banner", "-nostdin", "-y", "-loglevel", "error"]
    maps = ["-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn"]
    mux = ["-movflags", "+faststart", "-progress", "pipe:1", "-nostats"]

    copy_allowed = _can_copy(info, settings, target_height=effective_height)
    if copy_allowed and quality == _QUALITY_LOSSLESS:
        # A remux keeps the exact same bytes, so it never helps when the user
        # explicitly asked for the file to get smaller — unless the source is
        # already so tiny that re-encoding would only hurt.
        copy_allowed = (info.v_bitrate_kbps or 0) < settings.lossless_skip_below_kbps
    if copy_allowed:
        command = (
            [settings.ffmpeg_path]
            + head
            + ["-i", input_path]
            + maps
            + ["-c", "copy"]
            + mux
            + [output_path]
        )
        return Plan(
            mode="copy",
            command=command,
            description="بدون بازکدگذاری (کپی جریان)",
            target_height=None,
        )

    # --- video filters -----------------------------------------------------
    filters: list[str] = []
    scaled_to: int | None = None
    if info.height > effective_height:
        filters.append(f"scale=-2:{effective_height}")
        scaled_to = effective_height
    if info.fps is not None and info.fps > settings.max_fps + 0.5:
        filters.append(f"fps={settings.max_fps}")

    input_args: list[str] = []
    if encoder.key == "vaapi":
        input_args = ["-vaapi_device", encoder.device or "/dev/dri/renderD128"]
        # VAAPI consumes hardware frames only: convert to nv12 and upload.
        filters += ["format=nv12", "hwupload"]

    # --- rate control per encoder -----------------------------------------
    if quality == "lossless":
        # The "no quality loss" promise outranks speed: always x264 with a
        # visually-lossless CRF, whatever GPU would have been used otherwise.
        video_args = [
            "-c:v",
            "libx264",
            "-preset",
            settings.x264_preset,
            "-crf",
            str(settings.crf_lossless),
            "-pix_fmt",
            "yuv420p",
        ]
        quality_label = f"x264 (بدون افت کیفیت) — CRF {settings.crf_lossless}"
        # CRF alone is blind to the input: an already-efficient video can come
        # out *bigger*, which used to end in "no benefit, sending the original".
        # A VBV ceiling tied to the source bitrate guarantees a real gain while
        # leaving CRF in charge whenever the video has bitrate to spare.
        cap_kbps = _lossless_cap_kbps(info, settings)
        if cap_kbps:
            video_args += ["-maxrate", f"{cap_kbps}k", "-bufsize", f"{cap_kbps * 2}k"]
            quality_label += f"، سقف {cap_kbps} kbps"
    elif encoder.key == "cpu":
        video_args = [
            "-c:v",
            "libx264",
            "-preset",
            settings.x264_preset,
            "-crf",
            str(settings.crf),
            "-pix_fmt",
            "yuv420p",
        ]
        quality_label = f"CRF {settings.crf}"
    elif encoder.key == "nvenc":
        # -b:v 0 + -cq selects NVENC's VBR-quality mode.
        video_args = [
            "-c:v",
            "h264_nvenc",
            "-preset",
            "p4",
            "-cq",
            str(settings.nvenc_cq),
            "-b:v",
            "0",
            "-pix_fmt",
            "yuv420p",
        ]
        quality_label = f"کیفیت {settings.nvenc_cq}"
    elif encoder.key == "qsv":
        # -b:v 0 + -global_quality selects Intel's ICQ mode.
        video_args = [
            "-c:v",
            "h264_qsv",
            "-b:v",
            "0",
            "-global_quality",
            str(settings.qsv_global_quality),
            "-pix_fmt",
            "yuv420p",
        ]
        quality_label = f"کیفیت {settings.qsv_global_quality}"
    else:  # vaapi
        video_args = ["-c:v", "h264_vaapi", "-qp", str(settings.vaapi_qp)]
        quality_label = f"کیفیت {settings.vaapi_qp}"

    # --- audio --------------------------------------------------------------
    if info.a_codec is None:
        audio_args = ["-an"]
    elif info.a_codec in ("aac", "mp3") and (
        quality == "lossless" or info.a_bitrate_kbps is None or info.a_bitrate_kbps <= 192
    ):
        audio_args = ["-c:a", "copy"]
    else:
        audio_args = ["-c:a", "aac", "-b:a", settings.audio_bitrate]

    command = [settings.ffmpeg_path] + head + input_args + ["-i", input_path] + maps
    if filters:
        command += ["-vf", ",".join(filters)]
    command += video_args + audio_args + mux + [output_path]

    description = quality_label if quality == "lossless" else f"{encoder.label} — {quality_label}"
    return Plan(
        mode="transcode",
        command=command,
        description=description,
        target_height=scaled_to,
    )


# ---------------------------------------------------------------------------
# trimming
# ---------------------------------------------------------------------------


def format_timestamp(seconds: float) -> str:
    """``95.4`` → ``01:35`` (rounded down, trimmed to what users type)."""
    total = max(0, int(seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _trim_copy_safe(info: VideoInfo) -> bool:
    """Can the range be cut without re-encoding?"""
    if not info.has_video:
        return False
    if info.v_codec != "h264":
        return False
    return info.a_codec in (None, "aac", "mp3")


def build_trim_plan(
    info: VideoInfo,
    settings: Settings,
    *,
    input_path: str | Path,
    output_path: str | Path,
    start: float,
    end: float,
) -> Plan:
    """Build the ffmpeg command that cuts ``[start, end)`` out of the input.

    H.264/AAC sources are stream-copied: instant and bit-exact.  Everything
    else is re-encoded with the same quality-preserving settings as the
    "no quality loss" mode (native resolution, capped bitrate) so the clip
    stays playable in an MP4 container.
    """
    input_path = str(input_path)
    output_path = str(output_path)
    start = max(0.0, start)
    duration = max(0.1, end - start)

    head = ["-hide_banner", "-nostdin", "-y", "-loglevel", "error"]
    maps = ["-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn"]
    mux = ["-movflags", "+faststart", "-progress", "pipe:1", "-nostats"]
    # -ss before -i seeks by keyframe (fast); -t then limits the duration.
    seek = ["-ss", f"{start:.3f}", "-t", f"{duration:.3f}"]
    range_text = f"{format_timestamp(start)} – {format_timestamp(end)}"

    if _trim_copy_safe(info):
        command = (
            [settings.ffmpeg_path]
            + head
            + seek
            + ["-i", input_path]
            + maps
            + ["-c", "copy", "-avoid_negative_ts", "make_zero"]
            + mux
            + [output_path]
        )
        return Plan(
            mode="copy",
            command=command,
            description=f"برش {range_text} — بدون بازکدگذاری",
            target_height=None,
            expected_seconds=duration,
        )

    video_args = [
        "-c:v",
        "libx264",
        "-preset",
        settings.x264_preset,
        "-crf",
        str(settings.crf_lossless),
        "-pix_fmt",
        "yuv420p",
    ]
    cap_kbps = _lossless_cap_kbps(info, settings)
    if cap_kbps:
        video_args += ["-maxrate", f"{cap_kbps}k", "-bufsize", f"{cap_kbps * 2}k"]
    if info.a_codec is None:
        audio_args = ["-an"]
    elif info.a_codec in ("aac", "mp3"):
        audio_args = ["-c:a", "copy"]
    else:
        audio_args = ["-c:a", "aac", "-b:a", settings.audio_bitrate]

    command = (
        [settings.ffmpeg_path]
        + head
        + seek
        + ["-i", input_path]
        + maps
        + video_args
        + audio_args
        + mux
        + [output_path]
    )
    return Plan(
        mode="transcode",
        command=command,
        description=f"برش {range_text} — x264 (بدون افت کیفیت)",
        target_height=None,
        expected_seconds=duration,
    )


# ---------------------------------------------------------------------------
# ffmpeg execution
# ---------------------------------------------------------------------------


def _feed_progress(line: str, state: dict[str, Any]) -> None:
    """Update ``state`` from one ``-progress`` key=value line."""
    if "=" not in line:
        return
    key, _, value = line.partition("=")
    key = key.strip()
    value = value.strip()
    try:
        if key in ("out_time_us", "out_time"):
            # `out_time` is formatted as HH:MM:SS.micro; both arrive each block.
            if key == "out_time_us":
                state["out_seconds"] = int(value) / 1_000_000
            else:
                parsed = _parse_duration(value)
                if parsed is not None:
                    state["out_seconds"] = parsed
        elif key == "fps":
            state["fps"] = float(value) if value not in ("N/A", "") else None
        elif key == "speed":
            state["speed"] = float(value.rstrip("x")) if value not in ("N/A", "") else None
        elif key == "total_size":
            state["out_bytes"] = int(value)
        elif key == "frame":
            state["frames"] = int(value)
    except ValueError:
        # A malformed value from ffmpeg must never break the pipeline.
        return


async def run_ffmpeg(
    command: list[str],
    *,
    on_progress: ProgressCallback | None = None,
    cancel_event: asyncio.Event | None = None,
    min_interval: float = 1.0,
) -> None:
    """Run an ffmpeg command, streaming parsed progress and honoring cancel.

    :param command: full argv including the ffmpeg binary.
    :param on_progress: callable receiving :class:`Progress`; throttled to
        ``min_interval`` seconds but always called for the final snapshot.
    :param cancel_event: when set, ffmpeg is killed and
        :class:`JobCancelled` is raised.
    :raises TranscodeError: when ffmpeg exits with a non-zero status.
    :raises JobCancelled: when the job was cancelled.
    """
    log.debug("ffmpeg: %s", " ".join(command))
    try:
        proc = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        msg = f"ffmpeg not found: {command[0]!r}"
        raise TranscodeError(msg) from exc

    stderr_tail: deque[str] = deque(maxlen=50)
    state: dict[str, Any] = {
        "out_seconds": None,
        "fps": None,
        "speed": None,
        "out_bytes": None,
        "frames": None,
    }
    last_emit = 0.0

    async def _emit(final: bool = False) -> None:
        nonlocal last_emit
        if on_progress is None:
            return
        now = time.monotonic()
        if not final and (now - last_emit) < min_interval:
            return
        last_emit = now
        result = on_progress(
            Progress(
                out_seconds=state["out_seconds"],
                fps=state["fps"],
                speed=state["speed"],
                out_bytes=state["out_bytes"],
                frames=state["frames"],
            )
        )
        if inspect.isawaitable(result):
            await result

    async def _drain_stderr() -> None:
        assert proc.stderr is not None
        async for raw in proc.stderr:
            line = raw.decode(errors="replace").rstrip()
            if line:
                stderr_tail.append(line)
                log.debug("ffmpeg stderr: %s", line)

    async def _drain_stdout() -> None:
        assert proc.stdout is not None
        async for raw in proc.stdout:
            for line in raw.decode(errors="replace").splitlines():
                line = line.strip()
                if not line:
                    continue
                _feed_progress(line, state)
                if line == "progress=end":
                    await _emit(final=True)
                elif line.startswith(("out_time", "frame=")):
                    await _emit()

    stderr_task = asyncio.create_task(_drain_stderr())
    stdout_task = asyncio.create_task(_drain_stdout())
    wait_task = asyncio.create_task(proc.wait())
    cancel_task = asyncio.create_task(cancel_event.wait()) if cancel_event is not None else None

    try:
        if cancel_task is not None:
            done, _ = await asyncio.wait(
                {wait_task, cancel_task}, return_when=asyncio.FIRST_COMPLETED
            )
            if cancel_task in done and not wait_task.done():
                proc.kill()
                await wait_task
                log.debug("ffmpeg killed after cancel request")
                raise JobCancelled("cancelled while transcoding")
        await wait_task
        if cancel_event is not None and cancel_event.is_set():
            raise JobCancelled("cancelled while transcoding")
    finally:
        try:
            await asyncio.wait_for(
                asyncio.gather(stdout_task, stderr_task, return_exceptions=True),
                timeout=5.0,
            )
        except TimeoutError:  # pragma: no cover - pipes close on exit
            stdout_task.cancel()
            stderr_task.cancel()
            await asyncio.gather(stdout_task, stderr_task, return_exceptions=True)
        if cancel_task is not None:
            cancel_task.cancel()

    if proc.returncode != 0:
        detail = " | ".join(part for part in stderr_tail if part.strip())
        if not detail:
            detail = f"ffmpeg exited with code {proc.returncode}"
        msg = detail[-600:]
        raise TranscodeError(msg)
