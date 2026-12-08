"""Expected, user-facing exceptions.

Anything derived from :class:`CompressorError` is treated as a normal failure
that gets a friendly Persian message in the chat; everything else is logged
with a traceback and answered with a generic error.
"""

from __future__ import annotations


class CompressorError(Exception):
    """Base class for expected errors."""


class JobCancelled(CompressorError):
    """Raised when the user cancels a running job (`/cancel`)."""


class DownloadError(CompressorError):
    """Raised when a file cannot be downloaded from Telegram."""


class TranscodeError(CompressorError):
    """Raised when ffprobe or ffmpeg fails."""
