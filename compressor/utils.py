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
