"""Tests for environment configuration."""

from __future__ import annotations

import pytest

from compressor.config import ConfigError, Settings, load_settings


def test_minimal_settings(clean_env: None) -> None:
    settings = load_settings()
    assert settings.mode == "official"
    assert settings.bot_api_base is None
    assert settings.hardware == "auto"
    assert settings.max_height == 720
    assert settings.max_fps == 60
    assert settings.x264_preset == "veryfast"
    assert settings.crf == 23
    assert settings.crf_lossless == 18
    assert settings.audio_bitrate == "128k"
    assert settings.max_concurrent_jobs == 1
    assert settings.official_max_download == 20 * 1024 * 1024
    assert settings.official_max_upload == 50 * 1024 * 1024
    assert settings.temp_dir is None


def test_missing_token(clean_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BOT_TOKEN")
    with pytest.raises(ConfigError, match="BOT_TOKEN"):
        load_settings()


def test_invalid_token(clean_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_TOKEN", "not-a-token")
    with pytest.raises(ConfigError, match="valid Telegram bot token"):
        load_settings()


def test_local_mode_requires_base(clean_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_API_MODE", "local")
    with pytest.raises(ConfigError, match="BOT_API_BASE"):
        load_settings()


def test_auto_mode_with_base_becomes_local(
    clean_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BOT_API_BASE", "http://localhost:8081/")
    settings = load_settings()
    assert settings.mode == "local"
    assert settings.bot_api_base == "http://localhost:8081"


def test_official_mode_ignores_base(clean_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_API_MODE", "official")
    monkeypatch.setenv("BOT_API_BASE", "http://localhost:8081")
    settings = load_settings()
    assert settings.mode == "official"
    assert settings.bot_api_base is None


def test_unknown_mode_rejected(clean_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_API_MODE", "cloud")
    with pytest.raises(ConfigError, match="BOT_API_MODE"):
        load_settings()


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("CRF", "abc"),
        ("CRF", "99"),
        ("CRF_LOSSLESS", "abc"),
        ("CRF_LOSSLESS", "99"),
        ("MAX_HEIGHT", "72"),
        ("X264_PRESET", "warp-speed"),
        ("AUDIO_BITRATE", "128"),
        ("HARDWARE_ENCODER", "metal"),
        ("MAX_CONCURRENT_JOBS", "0"),
        ("STATUS_EDIT_INTERVAL", "0.1"),
        ("LOG_LEVEL", "LOUD"),
    ],
)
def test_invalid_values_rejected(
    clean_env: None, monkeypatch: pytest.MonkeyPatch, key: str, value: str
) -> None:
    monkeypatch.setenv(key, value)
    with pytest.raises(ConfigError):
        load_settings()


def test_temp_dir_expansion(clean_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEMP_DIR", "/var/tmp/videos")
    settings = load_settings()
    assert settings.temp_dir is not None
    assert str(settings.temp_dir) == "/var/tmp/videos"


def test_lossless_cap_defaults(settings: Settings) -> None:
    assert settings.lossless_max_ratio == 0.75
    assert settings.lossless_skip_below_kbps == 450


def test_lossless_cap_is_configurable(clean_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOSSLESS_MAX_RATIO", "0.6")
    monkeypatch.setenv("LOSSLESS_SKIP_BELOW_KBPS", "800")
    loaded = load_settings()
    assert loaded.lossless_max_ratio == 0.6
    assert loaded.lossless_skip_below_kbps == 800


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("LOSSLESS_MAX_RATIO", "1.5"),
        ("LOSSLESS_MAX_RATIO", "abc"),
        ("LOSSLESS_SKIP_BELOW_KBPS", "-1"),
    ],
)
def test_invalid_lossless_cap_settings(
    clean_env: None, monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError):
        load_settings()
