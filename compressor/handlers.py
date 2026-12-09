"""Telegram handlers: the main menu, commands and incoming videos.

Every video opens a small menu instead of jumping straight into a job:

    main menu
      ├── ⚡ فشرده‌سازی        → the bot picks everything and starts at once
      ├── 🎚 تغییر کیفیت      → quality sub-menu → (resolution sub-menu) → start
      ├── ✂️ برش ویدیو        → the bot asks for start/end, cuts, and re-opens
      │                        the main menu for the freshly cut clip
      └── ✖️ انصراف

Messages are sent with HTML parse mode; every dynamic value that comes from
the user (file names) must be HTML-escaped by the caller.
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import logging
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from . import texts
from .config import Settings
from .downloader import download_file
from .exceptions import CompressorError, JobCancelled
from .jobs import CompressionService, Job, input_suffix
from .transcoder import probe
from .utils import (
    Throttle,
    human_size,
    human_speed,
    human_time,
    parse_time_range,
    safe_filename,
)

log = logging.getLogger(__name__)

VIDEO_EXTENSIONS = {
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
}

# Standard heights offered in the resolution menu; always filtered to ≤ native.
RESOLUTION_CHOICES = (1080, 720, 480, 360, 240)

_CALLBACK_PREFIX = "tvc"
_QUALITY_LOSSLESS = "lossless"
_QUALITY_STANDARD = "standard"

# Screens of the pre-flight flow.
SCREEN_MAIN = "main"
SCREEN_QUALITY = "quality"
SCREEN_RESOLUTION = "resolution"
SCREEN_TRIM = "trim"


def extract_video(message: Message) -> tuple[str, str, int | None] | None:
    """Return ``(file_id, file_name, file_size)`` for video-like messages."""
    if message.video is not None:
        video = message.video
        return video.file_id, "video.mp4", video.file_size

    document = message.document
    if document is None:
        return None
    mime = (document.mime_type or "").lower()
    name = document.file_name or ""
    suffix = Path(name).suffix.lower()
    if mime.startswith("video/") or suffix in VIDEO_EXTENSIONS:
        if not name:
            name = f"video{suffix or '.mp4'}"
        return document.file_id, name, document.file_size
    return None


def resolution_options(native_height: int) -> list[int]:
    """Heights offered for a video of ``native_height``: native first, then
    the standard ladder — every value is ≤ the native resolution."""
    return [native_height] + [height for height in RESOLUTION_CHOICES if height < native_height]


@dataclass
class _Pending:
    """A video waiting for the user's next menu choice."""

    status: Message  # the menu message; later becomes the job status
    source: Message  # the video message the flow started from
    file_id: str
    file_name: str
    file_size: int | None
    width: int | None
    height: int | None
    duration: float | None = None
    screen: str = SCREEN_MAIN
    quality: str | None = None
    local_path: Path | None = None  # set once downloaded / after a trim
    tmp_dir: Path | None = None
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)


def _button(text: str, action: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=f"{_CALLBACK_PREFIX}:{action}")


def setup_handlers(dp: Router, service: CompressionService, settings: Settings) -> None:
    """Register all bot handlers on the dispatcher."""
    router = Router()
    pending: dict[int, _Pending] = {}

    # ------------------------------------------------------------------
    # keyboards
    # ------------------------------------------------------------------

    def _main_markup() -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [_button(texts.BTN_QUALITY, "m:q"), _button(texts.BTN_TRIM, "m:t")],
                [_button(texts.BTN_COMPRESS, "m:c")],
                [_button(texts.CANCEL_BTN, "x")],
            ]
        )

    def _quality_markup() -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [_button(texts.Q_BTN_LOSSLESS, f"q:{_QUALITY_LOSSLESS}")],
                [_button(texts.Q_BTN_STANDARD, f"q:{_QUALITY_STANDARD}")],
                [_button(texts.BTN_BACK, "b")],
            ]
        )

    def _resolution_markup(native_height: int) -> InlineKeyboardMarkup:
        options = resolution_options(native_height)
        rows: list[list[InlineKeyboardButton]] = []
        for index in range(0, len(options), 2):
            row = []
            for height in options[index : index + 2]:
                label = f"{height}p" + (" (خود ویدیو)" if height == native_height else "")
                row.append(_button(label, f"h:{height}"))
            rows.append(row)
        rows.append([_button(texts.BTN_BACK, "b")])
        return InlineKeyboardMarkup(inline_keyboard=rows)

    def _trim_markup() -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [_button(texts.BTN_BACK, "b")],
                [_button(texts.CANCEL_BTN, "x")],
            ]
        )

    # ------------------------------------------------------------------
    # screens
    # ------------------------------------------------------------------

    def _screen_content(item: _Pending, screen: str) -> tuple[str, InlineKeyboardMarkup]:
        if screen == SCREEN_QUALITY:
            return texts.ask_quality(), _quality_markup()
        if screen == SCREEN_RESOLUTION and item.height:
            return texts.ask_resolution(item.height), _resolution_markup(item.height)
        if screen == SCREEN_TRIM:
            length = human_time(item.duration) if item.duration else None
            return texts.ask_trim(length or None), _trim_markup()
        return (
            texts.main_menu(
                name=html.escape(safe_filename(item.file_name)),
                size=human_size(item.file_size),
            ),
            _main_markup(),
        )

    async def _show(item: _Pending, screen: str) -> None:
        item.screen = screen
        text, markup = _screen_content(item, screen)
        try:
            await item.status.edit_text(text, reply_markup=markup)
        except TelegramAPIError as exc:
            log.debug("menu edit skipped: %s", exc)

    def _forget(chat_id: int, item: _Pending) -> bool:
        """Stop pending work for ``item``; True if it was still the current one."""
        item.cancel_event.set()
        if item.tmp_dir is not None:
            shutil.rmtree(item.tmp_dir, ignore_errors=True)
            item.tmp_dir = None
        if pending.get(chat_id) is item:
            del pending[chat_id]
            return True
        return False

    # ------------------------------------------------------------------
    # probing + submitting
    # ------------------------------------------------------------------

    async def _probe_dimensions(chat_id: int, item: _Pending, *, submit: bool = False) -> None:
        """Make sure the resolution is known before a menu or a job needs it.

        Video messages carry width/height in their metadata; documents (and
        anything else) do not, so the file is downloaded once and probed.  The
        download is kept for the job — it is never fetched twice.
        """
        try:
            if item.local_path is None or not item.local_path.exists():
                await item.status.edit_text(texts.CHECKING_RESOLUTION)
                telegram_file = await service.bot.get_file(item.file_id)
                if not telegram_file.file_path:
                    raise CompressorError("getFile returned no file_path")
                item.tmp_dir = Path(
                    tempfile.mkdtemp(prefix=f"tvc-sel-{chat_id}-", dir=settings.temp_dir)
                )
                item.local_path = item.tmp_dir / f"input{input_suffix(item.file_name)}"
                throttle = Throttle(settings.status_edit_interval)

                async def on_download(done: int, total: int | None, speed: float) -> None:
                    if not throttle.ready():
                        return
                    known_total = total or item.file_size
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
                    try:
                        await item.status.edit_text(text)
                    except TelegramAPIError as exc:
                        log.debug("download progress edit skipped: %s", exc)

                await download_file(
                    service.bot,
                    telegram_file.file_path,
                    item.local_path,
                    total_size=item.file_size,
                    on_progress=on_download,
                    cancel_event=item.cancel_event,
                    timeout=settings.download_timeout,
                )
                if item.cancel_event.is_set():
                    raise JobCancelled("selection cancelled during download")
            info = await probe(item.local_path, ffprobe=settings.ffprobe_path)
            if not info.has_video:
                if _forget(chat_id, item):
                    with contextlib.suppress(TelegramAPIError):
                        await item.status.edit_text(texts.NO_VIDEO)
                return
            item.width, item.height = info.width, info.height
            if item.duration is None:
                item.duration = info.duration
            if pending.get(chat_id) is not item:
                return
            if submit:
                await _enqueue(chat_id, item, _QUALITY_LOSSLESS, item.height)
            else:
                await _show(item, SCREEN_RESOLUTION)
        except JobCancelled:
            # The cancel path (button or /cancel) already updated the UI.
            _forget(chat_id, item)
        except Exception as exc:  # noqa: BLE001 - one place must guard the menu flow
            log.warning("could not probe pending video for chat %s: %s", chat_id, exc)
            if _forget(chat_id, item):
                with contextlib.suppress(TelegramAPIError):
                    await item.status.edit_text(texts.ERROR_DOWNLOAD)

    async def _enqueue(
        chat_id: int,
        item: _Pending,
        quality: str,
        height: int,
    ) -> None:
        """Hand the pending video to the compression queue."""
        display_name = html.escape(safe_filename(item.file_name))
        size_text = human_size(item.file_size)
        try:
            await item.status.edit_text(texts.received(display_name, size_text))
        except TelegramAPIError as exc:
            log.debug("status edit skipped: %s", exc)

        item.quality = quality
        job = Job(
            chat_id=chat_id,
            message=item.source,
            file_id=item.file_id,
            file_name=item.file_name,
            file_size=item.file_size,
            status=item.status,
            quality=quality,
            target_height=height,
            input_path=item.local_path,
            cancel_event=item.cancel_event,
        )
        # The pipeline takes ownership of the pre-downloaded file's directory
        # (it is removed in the pipeline's finally block).
        item.tmp_dir = None
        pending.pop(chat_id, None)
        position = await service.submit(job)
        if position > 1 and not job.started:
            try:
                await item.status.edit_text(texts.received(display_name, size_text, position))
            except TelegramAPIError as exc:
                log.debug("could not show queue position: %s", exc)

    async def _start_compression(chat_id: int, item: _Pending) -> None:
        """'فشرده‌سازی': no more questions, the bot decides and starts."""
        item.quality = _QUALITY_LOSSLESS
        if item.height:
            await _enqueue(chat_id, item, _QUALITY_LOSSLESS, item.height)
        else:
            await _probe_dimensions(chat_id, item, submit=True)

    async def _reopen_after_trim(
        chat_id: int,
        sent: Message,
        output_path: Path,
        *,
        width: int | None,
        height: int | None,
        duration: float,
    ) -> None:
        """Keep only the clip on disk and show the main menu for it."""
        tmp_dir = output_path.parent
        for path in list(tmp_dir.iterdir()):
            if path == output_path:
                continue
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            else:
                with contextlib.suppress(OSError):
                    path.unlink()

        extracted = extract_video(sent)
        if extracted is None:
            log.warning("trimmed clip for chat %s had no file metadata", chat_id)
            return
        file_id, file_name, file_size = extracted
        size = file_size or output_path.stat().st_size
        status = await sent.answer(
            texts.main_menu(name=html.escape(safe_filename(file_name)), size=human_size(size)),
            reply_markup=_main_markup(),
        )
        previous = pending.pop(chat_id, None)
        if previous is not None:
            _forget(chat_id, previous)
        pending[chat_id] = _Pending(
            status=status,
            source=sent,
            file_id=file_id,
            file_name=file_name,
            file_size=file_size or output_path.stat().st_size,
            width=width,
            height=height,
            duration=duration,
            local_path=output_path,
            tmp_dir=tmp_dir,
        )

    async def _submit_trim(chat_id: int, item: _Pending, start: float, end: float) -> None:
        display_name = html.escape(safe_filename(item.file_name))
        try:
            await item.status.edit_text(texts.received(display_name, human_size(item.file_size)))
        except TelegramAPIError as exc:
            log.debug("status edit skipped: %s", exc)

        width, height = item.width, item.height
        duration = end - start

        async def after_trim(sent: Message, output_path: Path) -> None:
            await _reopen_after_trim(
                chat_id,
                sent,
                output_path,
                width=width,
                height=height,
                duration=duration,
            )

        job = Job(
            chat_id=chat_id,
            message=item.source,
            file_id=item.file_id,
            file_name=item.file_name,
            file_size=item.file_size,
            status=item.status,
            quality=_QUALITY_LOSSLESS,
            target_height=None,
            input_path=item.local_path,
            trim_start=start,
            trim_end=end,
            cancel_event=item.cancel_event,
            on_done=after_trim,
        )
        item.tmp_dir = None
        pending.pop(chat_id, None)
        await service.submit(job)

    # ------------------------------------------------------------------
    # commands
    # ------------------------------------------------------------------

    @router.message(CommandStart())
    async def cmd_start(message: Message) -> None:
        await message.answer(texts.WELCOME)

    @router.message(Command("help"))
    async def cmd_help(message: Message) -> None:
        await message.answer(texts.HELP)

    @router.message(Command("cancel"))
    async def cmd_cancel(message: Message) -> None:
        chat_id = message.chat.id
        if await service.cancel(chat_id):
            await message.answer(texts.CANCELLED)
            return
        item = pending.get(chat_id)
        if item is not None:
            _forget(chat_id, item)
            with contextlib.suppress(TelegramAPIError):
                await item.status.edit_text(texts.SELECTION_CANCELLED)
            return
        await message.answer("در حال حاضر چیزی برای لغو وجود ندارد. ✅")

    # ------------------------------------------------------------------
    # videos
    # ------------------------------------------------------------------

    @router.message(F.video | F.document)
    async def on_video(message: Message) -> None:
        extracted = extract_video(message)
        if extracted is None:
            return  # not a video: stay silent (e.g. random documents in groups)
        file_id, file_name, file_size = extracted

        # Official Bot API cannot download files larger than this.
        if (
            settings.mode == "official"
            and file_size is not None
            and file_size > settings.official_max_download
        ):
            await message.answer(
                texts.official_download_limit(
                    human_size(file_size), human_size(settings.official_max_download)
                )
            )
            return

        if service.is_busy(message.chat.id):
            await message.answer(texts.BUSY)
            return

        # A newer video replaces any flow still waiting for an answer.
        stale = pending.get(message.chat.id)
        if stale is not None:
            _forget(message.chat.id, stale)
            with contextlib.suppress(TelegramAPIError):
                await stale.status.edit_text(texts.SELECTION_REPLACED)

        video = message.video
        item = _Pending(
            status=message,  # replaced right after the menu is sent
            source=message,
            file_id=file_id,
            file_name=file_name,
            file_size=file_size,
            width=video.width if video is not None else None,
            height=video.height if video is not None else None,
            duration=float(video.duration) if video is not None and video.duration else None,
        )
        text, markup = _screen_content(item, SCREEN_MAIN)
        item.status = await message.answer(text, reply_markup=markup)
        pending[message.chat.id] = item

    # ------------------------------------------------------------------
    # menu callbacks
    # ------------------------------------------------------------------

    @router.callback_query(F.data.startswith(f"{_CALLBACK_PREFIX}:"))
    async def on_choice(callback: CallbackQuery) -> None:
        message = callback.message
        if not isinstance(message, Message):
            await callback.answer()
            return
        chat_id = message.chat.id
        item = pending.get(chat_id)
        if item is None or message.message_id != item.status.message_id:
            await callback.answer()  # stale menu (superseded or finished)
            return
        await callback.answer()

        parts = (callback.data or "").split(":")
        if len(parts) < 2:
            return
        section, value = parts[1], (parts[2] if len(parts) > 2 else "")

        if section == "x":
            if _forget(chat_id, item):
                with contextlib.suppress(TelegramAPIError):
                    await item.status.edit_text(texts.SELECTION_CANCELLED)
            return

        if section == "b":
            await _show(item, SCREEN_MAIN)
            return

        if section == "m":
            if value == "q":
                await _show(item, SCREEN_QUALITY)
            elif value == "t":
                await _show(item, SCREEN_TRIM)
            elif value == "c":
                await _start_compression(chat_id, item)
            return

        if section == "q" and value in (_QUALITY_LOSSLESS, _QUALITY_STANDARD):
            item.quality = value
            if value == _QUALITY_LOSSLESS:
                # No resolution menu: the video keeps its own resolution.
                if item.height:
                    await _enqueue(chat_id, item, value, item.height)
                else:
                    await _probe_dimensions(chat_id, item, submit=True)
            elif item.height:
                await _show(item, SCREEN_RESOLUTION)
            else:
                await _probe_dimensions(chat_id, item)
            return

        if section == "h" and item.height is not None:
            try:
                height = int(value)
            except ValueError:
                return
            if height not in resolution_options(item.height):
                return
            await _enqueue(chat_id, item, item.quality or _QUALITY_STANDARD, height)

    # ------------------------------------------------------------------
    # trim request (plain text: "00:30 01:20")
    # ------------------------------------------------------------------

    @router.message(F.text & ~F.text.startswith("/"))
    async def on_time_range(message: Message) -> None:
        chat_id = message.chat.id
        item = pending.get(chat_id)
        if item is None or item.screen != SCREEN_TRIM:
            return
        parsed = parse_time_range(message.text or "")
        if parsed is None:
            await message.answer(texts.TRIM_INVALID)
            return
        start, end = parsed
        if item.duration:
            if start >= item.duration - 0.05:
                await message.answer(texts.trim_out_of_range(human_time(item.duration)))
                return
            end = min(end, float(item.duration))
        if end - start < 0.5:
            await message.answer(texts.TRIM_INVALID)
            return
        await _submit_trim(chat_id, item, start, end)

    dp.include_router(router)
