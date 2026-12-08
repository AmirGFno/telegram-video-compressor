"""Streaming file downloads from Telegram.

Two paths, chosen by the configured API server:

* **Official Bot API** — plain HTTP stream from ``{base}/file/bot...``.
* **Local Bot API server** — the server only exposes the JSON ``/bot``
  endpoint (no HTTP file route), so in ``--local`` mode ``getFile`` returns
  an *absolute path* on the server's disk.  The bot and the server must
  share that filesystem (same host, or a shared Docker volume); we then read
  the file directly, with the same progress/cancellation semantics.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

import aiofiles
import aiohttp
from aiogram import Bot
from aiogram.exceptions import TelegramForbiddenError, TelegramNetworkError

from .exceptions import DownloadError, JobCancelled

log = logging.getLogger(__name__)

# (downloaded_bytes, total_bytes_or_None, speed_bytes_per_second)
# Callbacks may be plain or async (editors await message updates).
ProgressCallback = Callable[[int, int | None, float], None | Awaitable[None]]


async def download_file(
    bot: Bot,
    file_path: str,
    destination: str | Path,
    *,
    total_size: int | None = None,
    on_progress: ProgressCallback | None = None,
    cancel_event: asyncio.Event | None = None,
    timeout: int = 3600,
    chunk_size: int = 1024 * 1024,
) -> int:
    """Download ``file_path`` to ``destination`` and return the byte count.

    Raises :class:`DownloadError` on network/IO failures and
    :class:`JobCancelled` when ``cancel_event`` is set mid-download.
    """
    destination = Path(destination)
    if bot.session.api.is_local:
        return await _download_from_disk(
            file_path,
            destination,
            total_size=total_size,
            on_progress=on_progress,
            cancel_event=cancel_event,
            chunk_size=chunk_size,
        )
    return await _download_over_http(
        bot,
        file_path,
        destination,
        total_size=total_size,
        on_progress=on_progress,
        cancel_event=cancel_event,
        timeout=timeout,
        chunk_size=chunk_size,
    )


async def _report(
    on_progress: ProgressCallback | None,
    downloaded: int,
    total: int | None,
    speed: float,
) -> None:
    if on_progress is None:
        return
    result = on_progress(downloaded, total, speed)
    if inspect.isawaitable(result):
        await result


async def _download_from_disk(
    file_path: str,
    destination: Path,
    *,
    total_size: int | None,
    on_progress: ProgressCallback | None,
    cancel_event: asyncio.Event | None,
    chunk_size: int,
) -> int:
    """Read a file that the Local Bot API server stored on shared storage."""
    source = Path(file_path)
    if not source.is_file():
        msg = (
            f"local file not found: {source} — the bot and the Local Bot API "
            "server must share the filesystem (same host or shared volume)"
        )
        raise DownloadError(msg)

    try:
        if total_size is None:
            total_size = source.stat().st_size
    except OSError as exc:
        raise DownloadError(f"cannot stat local file: {exc}") from exc

    downloaded = 0
    started = time.monotonic()
    try:
        async with (
            aiofiles.open(source, "rb") as src,
            aiofiles.open(destination, "wb") as dst,
        ):
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise JobCancelled("cancelled while downloading")
                chunk = await src.read(chunk_size)
                if not chunk:
                    break
                await dst.write(chunk)
                downloaded += len(chunk)
                elapsed = max(time.monotonic() - started, 1e-6)
                await _report(on_progress, downloaded, total_size, downloaded / elapsed)
    except JobCancelled:
        raise
    except OSError as exc:
        msg = f"cannot copy local file: {exc}"
        raise DownloadError(msg) from exc

    if downloaded == 0:
        msg = "local file is empty"
        raise DownloadError(msg)
    log.debug("copied %s bytes from local file %s", downloaded, source)
    return downloaded


async def _download_over_http(
    bot: Bot,
    file_path: str,
    destination: Path,
    *,
    total_size: int | None,
    on_progress: ProgressCallback | None,
    cancel_event: asyncio.Event | None,
    timeout: int,
    chunk_size: int,
) -> int:
    """Stream a file over HTTP from the configured Bot API server."""
    url = bot.session.api.file_url(bot.token, file_path)
    downloaded = 0
    started = time.monotonic()

    stream = bot.session.stream_content(
        url=url,
        timeout=timeout,
        chunk_size=chunk_size,
        raise_for_status=True,
    )
    try:
        with destination.open("wb") as fh:
            async for chunk in stream:
                if cancel_event is not None and cancel_event.is_set():
                    raise JobCancelled("cancelled while downloading")
                fh.write(chunk)
                downloaded += len(chunk)
                elapsed = max(time.monotonic() - started, 1e-6)
                await _report(on_progress, downloaded, total_size, downloaded / elapsed)
    except JobCancelled:
        raise
    except (aiohttp.ClientError, TimeoutError) as exc:
        msg = f"download failed: {type(exc).__name__}: {exc}"
        raise DownloadError(msg) from exc
    except (TelegramNetworkError, TelegramForbiddenError) as exc:
        msg = f"download failed: {type(exc).__name__}: {exc}"
        raise DownloadError(msg) from exc
    except OSError as exc:
        msg = f"cannot write file: {exc}"
        raise DownloadError(msg) from exc
    finally:
        await stream.aclose()

    if downloaded == 0:
        msg = "download returned an empty file"
        raise DownloadError(msg)
    log.debug("downloaded %s bytes to %s", downloaded, destination)
    return downloaded
