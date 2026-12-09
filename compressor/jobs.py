"""Job queue and the end-to-end processing pipeline.

A small in-memory FIFO queue with N worker tasks processes jobs one at a
time per worker.  Each job flows through:

    download → ffprobe → plan → ffmpeg → upload → final summary

Every stage is cancellable via the job's ``cancel_event`` (``/cancel``) and
updates a single Telegram status message with live progress.
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import logging
import shutil
import tempfile
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

from aiogram import Bot
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramForbiddenError,
    TelegramUnauthorizedError,
)
from aiogram.types import FSInputFile, Message

from . import texts
from .config import Settings
from .downloader import download_file
from .exceptions import CompressorError, JobCancelled
from .hardware import Encoder
from .transcoder import (
    Progress,
    build_plan,
    build_trim_plan,
    format_timestamp,
    probe,
    run_ffmpeg,
)
from .utils import (
    Throttle,
    human_size,
    human_speed,
    human_time,
    reduction_percent,
    safe_filename,
)

log = logging.getLogger(__name__)

_INPUT_SUFFIX_OK = {
    ".mp4",
    ".mkv",
    ".mov",
    ".webm",
    ".avi",
    ".flv",
    ".ts",
    ".m4v",
    ".3gp",
    ".mpg",
    ".mpeg",
    ".wmv",
    ".ogv",
    ".vob",
}


@dataclass
class Job:
    """A single video compression request."""

    chat_id: int
    message: Message
    file_id: str
    file_name: str
    file_size: int | None
    status: Message | None = None
    # User choices from the pre-flight menu:
    quality: str = "standard"  # "standard" | "lossless"
    target_height: int | None = None  # None → settings.max_height
    input_path: Path | None = None  # already downloaded (skips download)
    # Trim request: cut [trim_start, trim_end) instead of re-encoding everything.
    trim_start: float | None = None
    trim_end: float | None = None
    # Called with the sent message + output path when the temp dir must survive
    # the job (the trim flow re-opens the menu for the freshly cut clip).
    on_done: Callable[[Message, Path], Awaitable[None]] | None = None
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    cancelled: bool = False
    started: bool = False
    queue_counted: bool = False  # still counted in the position counter
    throttle: Throttle | None = None


def input_suffix(file_name: str) -> str:
    suffix = Path(safe_filename(file_name)).suffix.lower()
    return suffix if suffix in _INPUT_SUFFIX_OK else ".mp4"


def _output_name(file_name: str) -> str:
    stem = Path(safe_filename(file_name)).stem or "video"
    return f"{stem}_compressed.mp4"


def _error_detail(raw: str) -> str:
    """Pick the most useful single line of an error and HTML-escape it."""
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    detail = lines[0] if lines else raw.strip() or "unknown error"
    return html.escape(detail[:200])


class CompressionService:
    """Owns the job queue, worker tasks and per-chat busy tracking."""

    def __init__(self, bot: Bot, settings: Settings, encoder: Encoder) -> None:
        self.bot = bot
        self.settings = settings
        self.encoder = encoder
        self._queue: asyncio.Queue[Job | None] = asyncio.Queue()
        self._active: dict[int, Job] = {}
        self._workers: list[asyncio.Task[None]] = []
        self._running = 0
        self._queued = 0  # live (not cancelled) jobs waiting in the queue

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        if self._workers:
            return  # already running (startup hook can fire again on polling retry)
        for index in range(self.settings.max_concurrent_jobs):
            task = asyncio.create_task(self._worker(), name=f"compress-worker-{index}")
            self._workers.append(task)
        log.info("compression service started with %d worker(s)", len(self._workers))

    async def stop(self) -> None:
        for _ in self._workers:
            await self._queue.put(None)
        if self._workers:
            await asyncio.gather(*self._workers, return_exceptions=True)
        self._workers.clear()
        log.info("compression service stopped")

    # ------------------------------------------------------------------
    # public API
    # ------------------------------------------------------------------

    def is_busy(self, chat_id: int) -> bool:
        """True while this chat has a queued or running job."""
        return chat_id in self._active

    def _unqueue(self, job: Job) -> None:
        """Drop a job from the position counter exactly once."""
        if job.queue_counted:
            job.queue_counted = False
            self._queued = max(0, self._queued - 1)

    async def submit(self, job: Job) -> int:
        """Enqueue a job and return its 1-based queue position."""
        self._active[job.chat_id] = job
        job.queue_counted = True
        self._queued += 1
        await self._queue.put(job)
        return self._running + self._queued

    async def cancel(self, chat_id: int) -> bool:
        """Cancel the queued/running job of a chat. Returns False if none."""
        job = self._active.get(chat_id)
        if job is None:
            return False
        job.cancelled = True
        job.cancel_event.set()
        if not job.started:
            self._unqueue(job)
            if self._active.get(chat_id) is job:
                del self._active[chat_id]
            await self._edit(job, texts.CANCELLED, force=True)
            log.info("job for chat %s cancelled while queued", chat_id)
        return True

    # ------------------------------------------------------------------
    # workers
    # ------------------------------------------------------------------

    async def _worker(self) -> None:
        while True:
            job = await self._queue.get()
            try:
                if job is None:
                    return
                self._unqueue(job)
                if job.cancelled:
                    continue
                self._running += 1
                job.started = True
                try:
                    await self._process(job)
                finally:
                    self._running -= 1
            finally:
                if job is not None:
                    self._queue.task_done()
                    if self._active.get(job.chat_id) is job:
                        del self._active[job.chat_id]

    # ------------------------------------------------------------------
    # pipeline
    # ------------------------------------------------------------------

    async def _process(self, job: Job) -> None:
        started_at = time.monotonic()
        job.throttle = Throttle(self.settings.status_edit_interval)
        tmp_dir: Path | None = None
        handed_off = False  # True when on_done took ownership of tmp_dir
        try:
            job.file_name = job.file_name or "video.mp4"
            if job.input_path is not None:
                # The pre-flight menu already downloaded and probed the file
                # (documents have no resolution in their Telegram metadata).
                input_path = Path(job.input_path)
                tmp_dir = input_path.parent
            else:
                size_hint = human_size(job.file_size)
                # In local mode getFile blocks until the server finished pulling
                # the file from Telegram, so explain that phase up-front.
                initial_text = (
                    texts.fetching()
                    if self.settings.mode == "local"
                    else texts.downloading(0.0, human_size(0), size_hint, "—")
                )
                await self._edit(job, initial_text, force=True)

                # --- download --------------------------------------------
                telegram_file = await self.bot.get_file(job.file_id)
                if not telegram_file.file_path:
                    raise CompressorError("getFile returned no file_path")
                tmp_dir = Path(
                    tempfile.mkdtemp(prefix=f"tvc-{job.chat_id}-", dir=self.settings.temp_dir)
                )
                input_path = tmp_dir / f"input{input_suffix(job.file_name)}"
                total_size = job.file_size

                async def on_download(done: int, total: int | None, speed: float) -> None:
                    known_total = total or total_size
                    if known_total:
                        percent = min(100.0, done / known_total * 100.0)
                        text = texts.downloading(
                            percent,
                            human_size(done),
                            human_size(known_total),
                            human_speed(speed),
                        )
                    else:
                        text = texts.downloading_unknown(human_size(done), human_speed(speed))
                    await self._edit(job, text)

                await download_file(
                    self.bot,
                    telegram_file.file_path,
                    input_path,
                    total_size=total_size,
                    on_progress=on_download,
                    cancel_event=job.cancel_event,
                    timeout=self.settings.download_timeout,
                )
                if job.cancel_event.is_set():
                    raise JobCancelled("cancelled after download")

            # --- probe ---------------------------------------------------
            info = await probe(input_path, ffprobe=self.settings.ffprobe_path)
            if not info.has_video:
                await self._edit(job, texts.NO_VIDEO, force=True)
                return
            if job.cancel_event.is_set():
                raise JobCancelled("cancelled after probe")

            # --- plan + transcode ---------------------------------------
            output_path = tmp_dir / "output.mp4"
            is_trim = job.trim_start is not None and job.trim_end is not None
            if is_trim:
                assert job.trim_start is not None and job.trim_end is not None
                plan = build_trim_plan(
                    info,
                    self.settings,
                    input_path=input_path,
                    output_path=output_path,
                    start=job.trim_start,
                    end=job.trim_end,
                )
            else:
                plan = build_plan(
                    info,
                    self.settings,
                    self.encoder,
                    input_path=input_path,
                    output_path=output_path,
                    quality=job.quality,
                    target_height=job.target_height,
                )
            resolution = f"{info.width}×{info.height}"
            if plan.target_height:
                resolution += f" → {plan.target_height}p"
            # Progress is relative to the output length, not the source.
            expected = plan.expected_seconds if plan.expected_seconds else info.duration
            initial_percent = 0.0 if expected else None
            await self._edit(
                job,
                texts.compressing(
                    heading="✂️ <b>در حال برش</b>" if is_trim else "⚙️ <b>در حال فشرده‌سازی</b>",
                    method=plan.description,
                    resolution=resolution,
                    percent=initial_percent,
                    elapsed=human_time(0),
                    eta="—",
                    fps="—",
                    speed="—",
                    out_size=human_size(0),
                ),
                force=True,
            )

            async def on_ffmpeg(progress: Progress) -> None:
                percent: float | None = None
                eta: float | None = None
                if progress.out_seconds is not None and expected:
                    percent = min(100.0, max(0.0, progress.out_seconds / expected * 100.0))
                    if progress.speed:
                        remaining = max(expected - progress.out_seconds, 0.0)
                        eta = remaining / progress.speed
                text = texts.compressing(
                    method=plan.description,
                    resolution=resolution,
                    percent=percent,
                    elapsed=human_time(time.monotonic() - started_at),
                    eta=human_time(eta) if eta is not None else "—",
                    fps=f"{progress.fps:.0f}" if progress.fps else "—",
                    speed=f"{progress.speed:.1f}" if progress.speed else "—",
                    out_size=human_size(progress.out_bytes),
                )
                # The runner already rate-limits emissions.
                await self._edit(job, text, force=True)

            await run_ffmpeg(
                plan.command,
                on_progress=on_ffmpeg,
                cancel_event=job.cancel_event,
                min_interval=self.settings.status_edit_interval,
            )
            if job.cancel_event.is_set():
                raise JobCancelled("cancelled after transcode")

            # --- decide what to send ------------------------------------
            input_size = input_path.stat().st_size
            output_size = output_path.stat().st_size if output_path.exists() else 0

            if is_trim:
                send_path, send_size = output_path, output_size
                send_name = _output_name(job.file_name).replace("_compressed", "_trimmed")
                assert job.trim_start is not None and job.trim_end is not None
                caption = texts.trimmed_caption(
                    range_text=(
                        f"{format_timestamp(job.trim_start)} – {format_timestamp(job.trim_end)}"
                    ),
                    size=human_size(send_size),
                    old_size=human_size(input_size),
                    method=(
                        "بدون بازکدگذاری (کپی جریان)"
                        if plan.mode == "copy"
                        else "x264 (بدون افت کیفیت)"
                    ),
                    reduction=reduction_percent(input_size, send_size),
                )
            elif plan.mode == "copy":
                send_path, send_size = output_path, output_size
                send_name = _output_name(job.file_name)
                caption: str | None = texts.copied_caption(size=human_size(send_size))
            elif output_size >= input_size:
                # Re-encode did not shrink the file: fall back to the input.
                send_path, send_size = input_path, input_size
                send_name = job.file_name
                caption = texts.original_caption(
                    size=human_size(send_size), lossless=job.quality == "lossless"
                )
            else:
                send_path, send_size = output_path, output_size
                send_name = _output_name(job.file_name)
                caption = texts.done_caption(
                    new_size=human_size(send_size),
                    old_size=human_size(input_size),
                    reduction=reduction_percent(input_size, send_size),
                    resolution=resolution,
                    method=plan.description,
                    elapsed=human_time(time.monotonic() - started_at),
                )

            # --- official Bot API upload guard --------------------------
            if self.settings.mode == "official" and send_size > self.settings.official_max_upload:
                await self._edit(
                    job,
                    texts.official_upload_limit(
                        human_size(send_size),
                        human_size(self.settings.official_max_upload),
                    ),
                    force=True,
                )
                return

            # --- upload --------------------------------------------------
            await self._edit(job, texts.uploading(human_size(send_size)), force=True)
            sent = await self._send(job, send_path, send_name, caption or "")
            await self._edit(
                job,
                texts.done_final(human_time(time.monotonic() - started_at)),
                force=True,
            )
            if job.on_done is not None:
                # The caller keeps the temp dir alive and continues the flow
                # (the trim menu re-opens for the clip that was just sent).
                await job.on_done(sent, output_path)
                handed_off = True
            log.info(
                "job for chat %s finished: %s -> %s (%s)",
                job.chat_id,
                human_size(input_size),
                human_size(send_size),
                plan.mode,
            )
        except JobCancelled:
            log.info("job for chat %s cancelled", job.chat_id)
            await self._edit(job, texts.CANCELLED, force=True)
        except CompressorError as exc:
            log.warning("job for chat %s failed: %s", job.chat_id, exc)
            await self._edit(job, texts.error(_error_detail(str(exc))), force=True)
        except (TelegramForbiddenError, TelegramUnauthorizedError) as exc:
            log.info("chat %s unreachable, dropping status update: %s", job.chat_id, exc)
        except TelegramAPIError as exc:
            log.warning("telegram error for chat %s: %s", job.chat_id, exc)
            await self._edit(job, texts.error(_error_detail(str(exc))), force=True)
        except Exception:
            log.exception("unexpected failure for chat %s", job.chat_id)
            await self._edit(job, texts.ERROR_UNEXPECTED, force=True)
        finally:
            if tmp_dir is not None and not handed_off:
                shutil.rmtree(tmp_dir, ignore_errors=True)

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------

    async def _edit(self, job: Job, text: str, *, force: bool = False) -> None:
        """Edit the job's status message (rate-limited unless forced)."""
        if job.status is None:
            return
        if not force and (job.throttle is None or not job.throttle.ready()):
            return
        try:
            await job.status.edit_text(text)
        except TelegramAPIError as exc:
            # "message is not modified" just means the text did not change yet.
            log.debug("status edit skipped: %s", exc)

    async def _send(self, job: Job, path: Path, filename: str, caption: str) -> Message:
        """Send the result file, abortable via the job's cancel event."""
        send_task = asyncio.create_task(
            self.bot.send_document(
                job.chat_id,
                FSInputFile(str(path), filename=filename),
                caption=caption,
            )
        )
        cancel_task = asyncio.create_task(job.cancel_event.wait())
        try:
            done, _ = await asyncio.wait(
                {send_task, cancel_task}, return_when=asyncio.FIRST_COMPLETED
            )
            if cancel_task in done and not send_task.done():
                send_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await send_task
                raise JobCancelled("cancelled while uploading")
            return await send_task
        finally:
            cancel_task.cancel()
