"""Integration tests that run a real ffmpeg binary when one is available."""

from __future__ import annotations

import asyncio
import subprocess

import pytest

from compressor.config import Settings
from compressor.exceptions import JobCancelled, TranscodeError
from compressor.hardware import Encoder
from compressor.transcoder import Progress, build_plan, run_ffmpeg

CPU = Encoder(key="cpu", codec="libx264", label="x264 (پردازشگر)")


def _generate_sample(ffmpeg: str, path: str, *, duration: int = 3) -> None:
    result = subprocess.run(
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size=640x360:rate=30:duration={duration}",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:duration={duration}",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-b:v",
            "2M",
            "-c:a",
            "aac",
            path,
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def _plan(settings: Settings, input_path: str, output_path: str):
    from compressor.transcoder import VideoInfo

    info = VideoInfo(
        duration=3.0,
        width=640,
        height=360,
        fps=30.0,
        v_codec="h264",
        a_codec="aac",
        v_bitrate_kbps=2000,
        a_bitrate_kbps=128,
        size_bytes=1,
        pix_fmt="yuv420p",
        has_video=True,
    )
    return build_plan(info, settings, CPU, input_path=input_path, output_path=output_path)


def test_run_ffmpeg_produces_output_and_progress(
    ffmpeg_path: str, settings: Settings, tmp_path
) -> None:
    sample = tmp_path / "in.mp4"
    output = tmp_path / "out.mp4"
    _generate_sample(ffmpeg_path, str(sample))

    plan = settings_from_ffmpeg(settings, ffmpeg_path, sample, output)
    events: list[Progress] = []

    asyncio.run(run_ffmpeg(plan.command, on_progress=events.append, min_interval=0.0))

    assert output.exists()
    assert output.stat().st_size > 0
    assert events, "no progress events were emitted"
    final = events[-1]
    assert final.out_seconds is not None
    assert final.out_seconds >= 2.9  # ~3s of video processed
    assert final.out_bytes and final.out_bytes > 0


def test_run_ffmpeg_reports_failure(ffmpeg_path: str, settings: Settings, tmp_path) -> None:
    bad_input = tmp_path / "nope.mp4"
    bad_input.write_bytes(b"this is not a video file at all")
    output = tmp_path / "out.mp4"
    plan = settings_from_ffmpeg(settings, ffmpeg_path, bad_input, output)

    with pytest.raises(TranscodeError):
        asyncio.run(run_ffmpeg(plan.command, min_interval=0.0))


def test_run_ffmpeg_cancel_kills_process(ffmpeg_path: str, settings: Settings, tmp_path) -> None:
    # A long source guarantees the encode is still running when we cancel.
    sample = tmp_path / "long.mp4"
    output = tmp_path / "out.mp4"
    _generate_sample(ffmpeg_path, str(sample), duration=30)

    plan = settings_from_ffmpeg(settings, ffmpeg_path, sample, output)
    cancel = asyncio.Event()

    async def scenario() -> None:
        async def cancel_soon() -> None:
            await asyncio.sleep(0.3)
            cancel.set()

        canceller = asyncio.create_task(cancel_soon())
        with pytest.raises(JobCancelled):
            await run_ffmpeg(plan.command, cancel_event=cancel, min_interval=0.0)
        await canceller

    asyncio.run(scenario())
    # The output must not be a fully encoded file.
    assert not output.exists() or output.stat().st_size < sample.stat().st_size


def settings_from_ffmpeg(settings: Settings, ffmpeg: str, input_path, output_path):
    """Copy settings with the concrete ffmpeg binary and build a plan."""
    from dataclasses import replace

    concrete = replace(settings, ffmpeg_path=ffmpeg)
    return _plan(concrete, str(input_path), str(output_path))
