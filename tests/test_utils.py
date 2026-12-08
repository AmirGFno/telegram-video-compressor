"""Tests for formatting helpers."""

from __future__ import annotations

import time

from compressor.utils import (
    Throttle,
    human_size,
    human_speed,
    human_time,
    progress_bar,
    reduction_percent,
    safe_filename,
)


def test_human_size_bytes_and_kb() -> None:
    assert human_size(0) == "0 B"
    assert human_size(999) == "999 B"
    assert human_size(1024) == "1.0 KB"
    assert human_size(None) == "نامشخص"


def test_human_size_mb_and_gb() -> None:
    assert human_size(1024 * 1024) == "1.0 MB"
    assert human_size(int(1.5 * 1024**3)) == "1.5 GB"
    assert human_size(20 * 1024 * 1024) == "20.0 MB"


def test_human_time() -> None:
    assert human_time(None) == "—"
    assert human_time(-1) == "—"
    assert human_time(45) == "0:45"
    assert human_time(90) == "1:30"
    assert human_time(3600) == "1:00:00"
    assert human_time(3725) == "1:02:05"


def test_human_speed() -> None:
    assert human_speed(None) == "—"
    assert human_speed(0) == "—"
    assert human_speed(2 * 1024 * 1024) == "2.0 MB/s"


def test_progress_bar() -> None:
    assert progress_bar(0) == "[░░░░░░░░░░]"
    assert progress_bar(100) == "[██████████]"
    assert progress_bar(50) == "[█████░░░░░]"
    assert progress_bar(-5) == "[░░░░░░░░░░]"
    assert progress_bar(200) == "[██████████]"


def test_reduction_percent() -> None:
    assert reduction_percent(100, 25) == 75
    assert reduction_percent(100, 100) == 0
    assert reduction_percent(100, 150) == 0  # never negative
    assert reduction_percent(0, 10) == 0


def test_safe_filename_strips_paths_and_unsafe_chars() -> None:
    assert safe_filename("../../etc/passwd") == "passwd"
    assert safe_filename("my video.mp4") == "my video.mp4"
    assert safe_filename("we<ird>.mp4") == "we_ird_.mp4"
    assert safe_filename("") == "video"
    assert safe_filename(None) == "video"
    assert safe_filename("...") == "video"


def test_safe_filename_truncates_long_names() -> None:
    name = "x" * 200 + ".mp4"
    result = safe_filename(name)
    assert len(result) <= 80
    assert result.endswith(".mp4")


def test_throttle_limits_calls() -> None:
    throttle = Throttle(interval=5.0)
    throttle._last = time.monotonic()  # pretend a call happened just now
    assert throttle.ready() is False
    assert throttle.ready(force=True) is True
    assert throttle.ready() is False
    throttle._last -= 5.0  # interval elapsed
    assert throttle.ready() is True
