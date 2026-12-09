"""Shared fixtures for the test suite."""

from __future__ import annotations

import shutil

import pytest

from compressor.config import Settings, load_settings

# Every environment variable read by load_settings(), so tests are isolated
# from whatever happens to be set on the machine running them.
ALL_ENV_KEYS = (
    "BOT_TOKEN",
    "BOT_API_MODE",
    "BOT_API_BASE",
    "HARDWARE_ENCODER",
    "FFMPEG_PATH",
    "FFPROBE_PATH",
    "MAX_HEIGHT",
    "MAX_FPS",
    "X264_PRESET",
    "CRF",
    "CRF_LOSSLESS",
    "LOSSLESS_MAX_RATIO",
    "LOSSLESS_SKIP_BELOW_KBPS",
    "NVENC_CQ",
    "QSV_GLOBAL_QUALITY",
    "VAAPI_QP",
    "AUDIO_BITRATE",
    "COPY_BELOW_BITRATE_KBPS",
    "MAX_CONCURRENT_JOBS",
    "STATUS_EDIT_INTERVAL",
    "OFFICIAL_MAX_DOWNLOAD",
    "OFFICIAL_MAX_UPLOAD",
    "API_TIMEOUT",
    "DOWNLOAD_TIMEOUT",
    "TEMP_DIR",
    "LOG_LEVEL",
)

VALID_TOKEN = "123456789:AA" + "B" * 30


@pytest.fixture(autouse=True)
def _isolate_dotenv(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make load_settings() ignore any real .env file present in the repo.

    The developer's .env (with a live bot token) must never leak into tests.
    """
    monkeypatch.setattr("compressor.config.load_dotenv", lambda *args, **kwargs: None)


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Provide a minimal, valid environment for load_settings()."""
    monkeypatch.setenv("BOT_TOKEN", VALID_TOKEN)
    for key in ALL_ENV_KEYS:
        if key != "BOT_TOKEN":
            monkeypatch.delenv(key, raising=False)


@pytest.fixture
def settings(clean_env: None) -> Settings:
    return load_settings()


def find_ffmpeg() -> str | None:
    """Locate an ffmpeg binary: PATH first, then the imageio-ffmpeg wheel."""
    path = shutil.which("ffmpeg")
    if path:
        return path
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # pragma: no cover - optional dependency
        return None


@pytest.fixture(scope="session")
def ffmpeg_path() -> str:
    path = find_ffmpeg()
    if path is None:
        pytest.skip("ffmpeg is not available on this machine")
    return path
