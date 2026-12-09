"""Small formatting and timing helpers used across the app."""

from __future__ import annotations

import math
import re
import time
from pathlib import Path

_UNITS = ("B", "KB", "MB", "GB", "TB")
_UNSAFE_NAME_RE = re.compile(r"[^\w.\- ]", re.UNICODE)


def human_size(num_bytes: int | float | None) -> str:
    """Format a byte count as a short human readable string (1.4 GB, 512 KB…)."""
    if num_bytes is None:
        return "نامشخص"
    size = float(num_bytes)
    if size < 0:
        size = 0.0
    for unit in _UNITS:
        if size < 1024.0 or unit == _UNITS[-1]:
            if unit == "B":
                return f"{int(size)} {unit}"
            return f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{size:.1f} {_UNITS[-1]}"  # pragma: no cover - unreachable


def human_time(seconds: float | None) -> str:
    """Format seconds as H:MM:SS (or M:SS when below an hour)."""
    if seconds is None or not math.isfinite(seconds) or seconds < 0:
        return "—"
    total = int(round(seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def human_speed(bytes_per_second: float | None) -> str:
    """Format a transfer/processing speed (e.g. ``2.4 MB/s``)."""
    if bytes_per_second is None or bytes_per_second <= 0 or not math.isfinite(bytes_per_second):
        return "—"
    return f"{human_size(bytes_per_second)}/s"


def progress_bar(percent: float, width: int = 10) -> str:
    """Render a compact text progress bar like ``[████░░░░░░]``."""
    percent = max(0.0, min(100.0, percent))
    filled = int(round(percent / 100.0 * width))
    return "[" + "█" * filled + "░" * (width - filled) + "]"


def reduction_percent(old_size: int, new_size: int) -> int:
    """Percentage of size saved (never negative)."""
    if old_size <= 0:
        return 0
    return max(0, round((1.0 - new_size / old_size) * 100.0))


def safe_filename(name: str | None, default: str = "video") -> str:
    """Strip path components and unsafe characters from a user supplied name."""
    if not name:
        return default
    base = Path(name).name.strip()
    base = _UNSAFE_NAME_RE.sub("_", base).strip("._ ") or default
    if len(base) > 80:
        stem, dot, ext = base.rpartition(".")
        base = stem[: 80 - len(ext) - 1] + "." + ext if dot and len(ext) <= 8 else base[:80]
    return base


class Throttle:
    """Rate-limits an action to at most once per ``interval`` seconds."""

    def __init__(self, interval: float) -> None:
        self.interval = interval
        self._last = 0.0

    def ready(self, *, force: bool = False) -> bool:
        now = time.monotonic()
        if force or (now - self._last) >= self.interval:
            self._last = now
            return True
        return False


# ---------------------------------------------------------------------------
# user-typed time ranges (video trimming)
# ---------------------------------------------------------------------------

_TIME_TOKEN = re.compile(r"^(?:(\d{1,3}):)?(\d{1,3}):(\d{1,2}(?:\.\d+)?)$")
_PLAIN_SECONDS = re.compile(r"^\d{1,6}(?:\.\d+)?$")
_RANGE_SPLIT = re.compile(r"\s*[,;؛،\-\u2013\u2014]\s*|\s+")


def parse_timestamp(text: str) -> float | None:
    """Parse ``90``, ``90.5``, ``1:30`` or ``1:02:03`` into seconds."""
    token = text.strip()
    if not token:
        return None
    if _PLAIN_SECONDS.match(token):
        return float(token)
    match = _TIME_TOKEN.match(token)
    if match is None:
        return None
    hours, minutes, seconds = match.groups()
    value = int(minutes) * 60 + float(seconds)
    if hours is not None:
        value += int(hours) * 3600
    return value


def parse_time_range(text: str) -> tuple[float, float] | None:
    """Parse ``"00:30 01:20"`` (or ``"30-80"``) into ``(start, end)``.

    Returns ``None`` when the text is not exactly two timestamps with
    ``start < end`` — the caller then asks the user again.
    """
    raw = (text or "").strip()
    if raw.startswith(("-", "\u2013", "\u2014", "+")):
        return None  # a leading sign is never part of a range
    parts = [part for part in _RANGE_SPLIT.split(raw) if part]
    if len(parts) != 2:  # a range always has exactly two ends
        return None
    start, end = parse_timestamp(parts[0]), parse_timestamp(parts[1])
    if start is None or end is None:
        return None
    if start >= end:
        return None
    return start, end
