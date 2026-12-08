"""Hardware encoder detection.

The bot picks the fastest available H.264 encoder in this order:

1. explicit preference from ``HARDWARE_ENCODER`` (nvenc/vaapi/qsv/cpu)
2. ``auto``: NVENC (NVIDIA) → VAAPI (AMD/Intel on Linux) → QSV (Intel) → x264

Listing encoders with ``ffmpeg -encoders`` only proves the build supports
them, not that the machine can actually use them, so every candidate is
verified with a tiny real test encode before it is selected.
"""

from __future__ import annotations

import glob
import logging
import shutil
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass

log = logging.getLogger(__name__)

_LAVFI_SOURCE = "color=black:size=128x128:rate=30:duration=0.2"


class HardwareError(RuntimeError):
    """Raised when no usable encoder can be found."""


@dataclass(frozen=True)
class Encoder:
    """A verified, usable H.264 encoder."""

    key: str  # nvenc | vaapi | qsv | cpu
    codec: str  # h264_nvenc | h264_vaapi | h264_qsv | libx264
    label: str  # human readable (Persian) label for chat messages
    device: str | None = None  # VAAPI render node


CommandResult = subprocess.CompletedProcess[str]
Runner = Callable[[Sequence[str]], CommandResult]


def _default_runner(cmd: Sequence[str], timeout: float = 20.0) -> CommandResult:
    return subprocess.run(  # noqa: S603 - cmd is built internally, never user input
        list(cmd),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def parse_encoder_names(encoders_output: str) -> set[str]:
    """Parse ``ffmpeg -encoders`` output into a set of encoder names."""
    names: set[str] = set()
    for line in encoders_output.splitlines():
        parts = line.split()
        if (
            len(parts) >= 2
            and parts[0].startswith("V")
            and "." in parts[0]
            and parts[1] != "="  # skip legend lines like "V..... = Video"
        ):
            names.add(parts[1])
    return names


def vaapi_devices(devices_glob: str = "/dev/dri/renderD*") -> list[str]:
    """Return available VAAPI render nodes, sorted for reproducibility."""
    return sorted(glob.glob(devices_glob))


def _test_encode(encoder: Encoder, ffmpeg: str, runner: Runner) -> bool:
    """Run a 1-frame test encode to prove the encoder really works here."""
    cmd: list[str] = [ffmpeg, "-hide_banner", "-loglevel", "error"]
    if encoder.key == "vaapi":
        cmd += ["-vaapi_device", encoder.device or ""]
    cmd += ["-f", "lavfi", "-i", _LAVFI_SOURCE]
    if encoder.key == "vaapi":
        cmd += ["-vf", "format=nv12,hwupload"]
    cmd += ["-frames:v", "1", "-c:v", encoder.codec, "-f", "null", "-"]
    try:
        result = runner(cmd)
    except (OSError, subprocess.SubprocessError) as exc:
        log.debug("test encode for %s failed to run: %s", encoder.key, exc)
        return False
    if result.returncode != 0:
        log.debug("test encode for %s failed: %s", encoder.key, (result.stderr or "")[-400:])
        return False
    return True


def _candidate(key: str, devices: list[str]) -> Encoder | None:
    if key == "nvenc":
        return Encoder(key="nvenc", codec="h264_nvenc", label="NVENC (گرافیک NVIDIA)")
    if key == "qsv":
        return Encoder(key="qsv", codec="h264_qsv", label="QSV (پردازشگر اینتل)")
    if key == "vaapi":
        if not devices:
            return None
        return Encoder(key="vaapi", codec="h264_vaapi", label="VAAPI (گرافیک)", device=devices[0])
    if key == "cpu":
        return Encoder(key="cpu", codec="libx264", label="x264 (پردازشگر)")
    return None


def detect_encoder(
    preference: str = "auto",
    *,
    ffmpeg: str = "ffmpeg",
    runner: Runner | None = None,
    devices: list[str] | None = None,
) -> Encoder:
    """Detect the best usable encoder.

    :param preference: ``auto`` or an explicit encoder key.
    :param ffmpeg: ffmpeg binary to test with.
    :param runner: injectable command runner (used by tests).
    :param devices: injectable VAAPI device list (used by tests).
    :raises HardwareError: when ffmpeg is missing or nothing can be encoded.
    """
    if shutil.which(ffmpeg) is None and runner is None:
        msg = f"ffmpeg not found: {ffmpeg!r} (install ffmpeg or set FFMPEG_PATH)"
        raise HardwareError(msg)

    run = runner or _default_runner
    if devices is None:
        devices = vaapi_devices()

    encoders_output = ""
    try:
        result = run([ffmpeg, "-hide_banner", "-encoders"])
        encoders_output = result.stdout or ""
    except (OSError, subprocess.SubprocessError) as exc:
        msg = f"failed to run {ffmpeg}: {exc}"
        raise HardwareError(msg) from exc

    available = parse_encoder_names(encoders_output)

    order = ("nvenc", "vaapi", "qsv", "cpu") if preference == "auto" else (preference,)
    attempted: list[str] = []
    for key in order:
        encoder = _candidate(key, devices)
        if encoder is None:
            continue
        if encoder.codec not in available:
            log.info("encoder %s not built into this ffmpeg, skipping", encoder.codec)
            continue
        attempted.append(key)
        if _test_encode(encoder, ffmpeg, run):
            log.info("using encoder: %s (%s)", encoder.key, encoder.codec)
            return encoder

    msg = (
        "no working H.264 encoder found "
        f"(preference={preference!r}, tested={attempted or ['none']})"
    )
    raise HardwareError(msg)
