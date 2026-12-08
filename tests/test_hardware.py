"""Tests for hardware encoder detection."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence

import pytest

from compressor.hardware import (
    HardwareError,
    detect_encoder,
    parse_encoder_names,
)

ENCODERS_OUTPUT = """
Encoders:
 V..... = Video
 A..... = Audio
 S..... = Subtitle
 .F.... = Frame-level multithreading
 ..S... = Slice-level multithreading
 ...Y.. = Codec is experimental
 ....L. = Supports lossless compression
 ------
 V....D libx264              libx264 H.264 / AVC / MPEG-4 AVC (codec h264)
 V....D h264_nvenc           NVIDIA NVENC H.264 encoder (codec h264)
 V....D h264_vaapi           H.264/AVC (VAAPI) encoder (codec h264)
 V..... h264_qsv             H.264 / AVC (Intel Quick Sync Video) (codec h264)
 A....D aac                  AAC (Advanced Audio Coding)
"""


def _completed(
    cmd: Sequence[str], code: int, out: str = "", err: str = ""
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(list(cmd), code, out, err)


def make_runner(
    encoders_output: str = ENCODERS_OUTPUT,
    failing: Sequence[str] = (),
):
    """Build a fake command runner.

    ``failing`` lists substrings; any test-encode command containing one of
    them exits with status 1.
    """

    def runner(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        joined = " ".join(cmd)
        if "-encoders" in joined:
            return _completed(cmd, 0, encoders_output)
        for name in failing:
            if name in joined:
                return _completed(cmd, 1, "", "device error")
        return _completed(cmd, 0)

    return runner


def test_parse_encoder_names() -> None:
    names = parse_encoder_names(ENCODERS_OUTPUT)
    assert {"libx264", "h264_nvenc", "h264_vaapi", "h264_qsv"} <= names
    assert "aac" not in names  # audio encoders are excluded
    assert "=" not in names  # legend lines are ignored


def test_auto_prefers_nvenc() -> None:
    encoder = detect_encoder("auto", runner=make_runner(), devices=["/dev/dri/renderD128"])
    assert encoder.key == "nvenc"
    assert encoder.codec == "h264_nvenc"


def test_auto_falls_back_to_vaapi_when_nvenc_fails() -> None:
    encoder = detect_encoder(
        "auto",
        runner=make_runner(failing=("h264_nvenc",)),
        devices=["/dev/dri/renderD128"],
    )
    assert encoder.key == "vaapi"
    assert encoder.device == "/dev/dri/renderD128"


def test_auto_skips_vaapi_without_devices() -> None:
    encoder = detect_encoder(
        "auto",
        runner=make_runner(failing=("h264_nvenc",)),
        devices=[],
    )
    assert encoder.key == "qsv"


def test_auto_falls_back_to_cpu() -> None:
    encoder = detect_encoder(
        "auto",
        runner=make_runner(failing=("h264_nvenc", "h264_vaapi", "h264_qsv")),
        devices=["/dev/dri/renderD128"],
    )
    assert encoder.key == "cpu"
    assert encoder.codec == "libx264"


def test_auto_uses_cpu_when_hw_encoders_not_built() -> None:
    output = ENCODERS_OUTPUT.replace("h264_nvenc", "gone_nvenc")
    output = output.replace("h264_vaapi", "gone_vaapi")
    output = output.replace("h264_qsv", "gone_qsv")
    encoder = detect_encoder("auto", runner=make_runner(output), devices=["/dev/dri/renderD128"])
    assert encoder.key == "cpu"


def test_explicit_cpu_preference() -> None:
    encoder = detect_encoder("cpu", runner=make_runner())
    assert encoder.key == "cpu"


def test_explicit_nvenc_failure_raises() -> None:
    with pytest.raises(HardwareError, match="no working H.264 encoder"):
        detect_encoder("nvenc", runner=make_runner(failing=("h264_nvenc",)), devices=[])


def test_no_encoder_at_all_raises() -> None:
    empty = "Encoders:\n V..... = Video\n"
    with pytest.raises(HardwareError, match="no working H.264 encoder"):
        detect_encoder("auto", runner=make_runner(empty), devices=[])


def test_missing_ffmpeg_binary_raises() -> None:
    with pytest.raises(HardwareError, match="ffmpeg not found"):
        detect_encoder("auto", ffmpeg="definitely-not-a-real-ffmpeg-binary")
