"""Environment-based configuration.

All runtime settings come from environment variables (optionally loaded from
a `.env` file).  Invalid values raise :class:`ConfigError` with a human
readable message so misconfiguration is caught before the bot starts.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BOT_MODES = ("auto", "official", "local")
HARDWARE_MODES = ("auto", "nvenc", "vaapi", "qsv", "cpu")
X264_PRESETS = (
    "ultrafast",
    "superfast",
    "veryfast",
    "faster",
    "fast",
    "medium",
    "slow",
    "slower",
    "veryslow",
)
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")

_TOKEN_RE = re.compile(r"^\d{5,}:[A-Za-z0-9_-]{20,}$")
_BITRATE_RE = re.compile(r"^\d{2,4}k$")


class ConfigError(RuntimeError):
    """Invalid or missing configuration."""


@dataclass(frozen=True)
class Settings:
    """Resolved runtime configuration."""

    bot_token: str
    mode: str  # "official" | "local" (resolved from BOT_API_MODE)
    bot_api_base: str | None  # only set in local mode
    hardware: str  # requested encoder policy: auto|nvenc|vaapi|qsv|cpu
    ffmpeg_path: str
    ffprobe_path: str
    max_height: int
    max_fps: int
    x264_preset: str
    crf: int
    crf_lossless: int
    lossless_max_ratio: float
    lossless_skip_below_kbps: int
    nvenc_cq: int
    qsv_global_quality: int
    vaapi_qp: int
    audio_bitrate: str
    copy_below_bitrate_kbps: int
    max_concurrent_jobs: int
    status_edit_interval: float
    official_max_download: int
    official_max_upload: int
    api_timeout: int
    download_timeout: int
    temp_dir: Path | None
    log_level: str


def _env_str(name: str, default: str = "", *, required: bool = False) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        if required:
            raise ConfigError(f"{name} is not set (create a .env file, see .env.example)")
        return default
    return value


def _env_int(
    name: str, default: int, *, minimum: int | None = None, maximum: int | None = None
) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc
    if minimum is not None and value < minimum:
        raise ConfigError(f"{name} must be >= {minimum}, got {value}")
    if maximum is not None and value > maximum:
        raise ConfigError(f"{name} must be <= {maximum}, got {value}")
    return value


def _env_float(
    name: str, default: float, *, minimum: float | None = None, maximum: float | None = None
) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number, got {raw!r}") from exc
    if minimum is not None and value < minimum:
        raise ConfigError(f"{name} must be >= {minimum}, got {value}")
    if maximum is not None and value > maximum:
        raise ConfigError(f"{name} must be <= {maximum}, got {value}")
    return value


def load_settings() -> Settings:
    """Load and validate settings from the environment / `.env` file."""
    load_dotenv()

    token = _env_str("BOT_TOKEN", required=True)
    if not _TOKEN_RE.match(token):
        raise ConfigError(
            "BOT_TOKEN does not look like a valid Telegram bot token (ask @BotFather)"
        )

    # --- Bot API transport -------------------------------------------------
    mode_raw = _env_str("BOT_API_MODE", "auto").lower()
    if mode_raw not in BOT_MODES:
        raise ConfigError(f"BOT_API_MODE must be one of {', '.join(BOT_MODES)}, got {mode_raw!r}")
    base = _env_str("BOT_API_BASE").rstrip("/") or None
    if mode_raw == "local" and base is None:
        raise ConfigError(
            "BOT_API_BASE is required when BOT_API_MODE=local (e.g. http://localhost:8081)"
        )
    mode = ("local" if base else "official") if mode_raw == "auto" else mode_raw
    bot_api_base = base if mode == "local" else None

    # --- encoder policy ----------------------------------------------------
    hardware = _env_str("HARDWARE_ENCODER", "auto").lower()
    if hardware not in HARDWARE_MODES:
        raise ConfigError(
            f"HARDWARE_ENCODER must be one of {', '.join(HARDWARE_MODES)}, got {hardware!r}"
        )

    ffmpeg_path = _env_str("FFMPEG_PATH", "ffmpeg")
    ffprobe_path = _env_str("FFPROBE_PATH", "ffprobe")

    # --- video settings ----------------------------------------------------
    max_height = _env_int("MAX_HEIGHT", 720, minimum=144, maximum=4320)
    max_fps = _env_int("MAX_FPS", 60, minimum=1, maximum=240)

    x264_preset = _env_str("X264_PRESET", "veryfast").lower()
    if x264_preset not in X264_PRESETS:
        raise ConfigError(
            f"X264_PRESET must be one of {', '.join(X264_PRESETS)}, got {x264_preset!r}"
        )

    crf = _env_int("CRF", 23, minimum=0, maximum=51)
    crf_lossless = _env_int("CRF_LOSSLESS", 18, minimum=0, maximum=51)
    # Ceiling for the "no quality loss" mode: the encoder may never spend
    # more than this fraction of the source's video bitrate, so the output is
    # always smaller than the input even when the source is already optimal.
    lossless_max_ratio = _env_float("LOSSLESS_MAX_RATIO", 0.75, minimum=0.2, maximum=1.0)
    # Below this source bitrate the video is already tiny: re-encoding would
    # only waste time and quality, so the file is remuxed instead.
    lossless_skip_below_kbps = _env_int(
        "LOSSLESS_SKIP_BELOW_KBPS", 450, minimum=0, maximum=1_000_000
    )
    nvenc_cq = _env_int("NVENC_CQ", 25, minimum=0, maximum=51)
    qsv_global_quality = _env_int("QSV_GLOBAL_QUALITY", 26, minimum=1, maximum=51)
    vaapi_qp = _env_int("VAAPI_QP", 28, minimum=0, maximum=51)

    audio_bitrate = _env_str("AUDIO_BITRATE", "128k").lower()
    if not _BITRATE_RE.match(audio_bitrate):
        raise ConfigError(f"AUDIO_BITRATE must look like '128k', got {audio_bitrate!r}")

    copy_below_bitrate = _env_int("COPY_BELOW_BITRATE_KBPS", 1200, minimum=0, maximum=1_000_000)

    # --- queue / UX --------------------------------------------------------
    max_concurrent_jobs = _env_int("MAX_CONCURRENT_JOBS", 1, minimum=1, maximum=8)
    status_edit_interval = _env_float("STATUS_EDIT_INTERVAL", 2.0, minimum=0.5, maximum=60.0)

    # --- transport limits (Bot API official server) ------------------------
    official_max_download = _env_int("OFFICIAL_MAX_DOWNLOAD", 20 * 1024 * 1024, minimum=1024)
    official_max_upload = _env_int("OFFICIAL_MAX_UPLOAD", 50 * 1024 * 1024, minimum=1024)

    # --- timeouts / storage ------------------------------------------------
    api_timeout = _env_int("API_TIMEOUT", 3600, minimum=10, maximum=86_400)
    download_timeout = _env_int("DOWNLOAD_TIMEOUT", 3600, minimum=10, maximum=86_400)

    temp_raw = _env_str("TEMP_DIR")
    temp_dir = Path(temp_raw).expanduser() if temp_raw else None

    log_level = _env_str("LOG_LEVEL", "INFO").upper()
    if log_level not in LOG_LEVELS:
        raise ConfigError(f"LOG_LEVEL must be one of {', '.join(LOG_LEVELS)}, got {log_level!r}")

    return Settings(
        bot_token=token,
        mode=mode,
        bot_api_base=bot_api_base,
        hardware=hardware,
        ffmpeg_path=ffmpeg_path,
        ffprobe_path=ffprobe_path,
        max_height=max_height,
        max_fps=max_fps,
        x264_preset=x264_preset,
        crf=crf,
        crf_lossless=crf_lossless,
        lossless_max_ratio=lossless_max_ratio,
        lossless_skip_below_kbps=lossless_skip_below_kbps,
        nvenc_cq=nvenc_cq,
        qsv_global_quality=qsv_global_quality,
        vaapi_qp=vaapi_qp,
        audio_bitrate=audio_bitrate,
        copy_below_bitrate_kbps=copy_below_bitrate,
        max_concurrent_jobs=max_concurrent_jobs,
        status_edit_interval=status_edit_interval,
        official_max_download=official_max_download,
        official_max_upload=official_max_upload,
        api_timeout=api_timeout,
        download_timeout=download_timeout,
        temp_dir=temp_dir,
        log_level=log_level,
    )
