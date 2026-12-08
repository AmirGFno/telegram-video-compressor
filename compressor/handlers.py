"""Telegram handlers: pre-flight menus, commands and incoming videos.

Before any compression starts the bot asks two short questions via inline
keyboards:

1. quality — "no quality loss" (visually lossless) vs "standard quality";
2. resolution — only heights that are **≤ the video's own resolution**,
   so the output is never upscaled.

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
from .utils import Throttle, human_size, human_speed, safe_filename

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
    """A video waiting for the user's quality/resolution choice."""

    status: Message  # the question message; later becomes the job status
    source: Message  # the original video message
    file_id: str
    file_name: str
    file_size: int | None
    width: int | None
    height: int | None
    quality: str | None = None
    local_path: Path | None = None  # set once downloaded for probing
    tmp_dir: Path | None = None
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)


def setup_handlers(dp: Router, service: CompressionService, settings: Settings) -> None:
    """Register all bot handlers on the dispatcher."""
    router = Router()
    pending: dict[int, _Pending] = {}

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

    def _quality_markup() -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text=texts.Q_BTN_LOSSLESS,
                        callback_data=f"{_CALLBACK_PREFIX}:q:{_QUALITY_LOSSLESS}",
                    )
                ],
                [
                    InlineKeyboardButton(
                        text=texts.Q_BTN_STANDARD,
                        callback_data=f"{_CALLBACK_PREFIX}:q:{_QUALITY_STANDARD}",
                    )
                ],
                [
                    InlineKeyboardButton(
                        text=texts.CANCEL_BTN,
                        callback_data=f"{_CALLBACK_PREFIX}:x",
                    )
                ],
            ]
        )

    def _resolution_markup(native_height: int) -> InlineKeyboardMarkup:
        options = resolution_options(native_height)
        rows: list[list[InlineKeyboardButton]] = []
        for index in range(0, len(options), 2):
            row = []
            for height in options[index : index + 2]:
                label = f"{height}p" + (" (خود ویدیو)" if height == native_height else "")
                row.append(
                    InlineKeyboardButton(
                        text=label,
                        callback_data=f"{_CALLBACK_PREFIX}:h:{height}",
                    )
                )
            rows.append(row)
        rows.append(
            [InlineKeyboardButton(text=texts.CANCEL_BTN, callback_data=f"{_CALLBACK_PREFIX}:x")]
        )
        return InlineKeyboardMarkup(inline_keyboard=rows)

    async def _show_resolution_menu(chat_id: int, item: _Pending) -> None:
        assert item.height is not None
        try:
            await item.status.edit_text(
                texts.ask_resolution(item.height),
                reply_markup=_resolution_markup(item.height),
            )
        except TelegramAPIError as exc:
            log.debug("resolution menu edit skipped: %s", exc)

    async def _probe_dimensions(chat_id: int, item: _Pending, *, submit: bool = False) -> None:
        """Download + ffprobe for files without Telegram resolution metadata.

        The downloaded file is kept so the job pipeline can reuse it.
        ``submit=True`` starts the job right after probing (lossless mode
        keeps the native resolution, so there is no menu to show).
        """
        try:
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
            if pending.get(chat_id) is item:
                if submit:
                    await _submit(chat_id, item, item.height)
                else:
                    await _show_resolution_menu(chat_id, item)
        except JobCancelled:
            # The cancel path (button or /cancel) already updated the UI.
            _forget(chat_id, item)
        except Exception as exc:  # noqa: BLE001 - one place must guard the menu flow
            log.warning("could not probe pending video for chat %s: %s", chat_id, exc)
            if _forget(chat_id, item):
                with contextlib.suppress(TelegramAPIError):
                    await item.status.edit_text(texts.ERROR_DOWNLOAD)

    async def _submit(chat_id: int, item: _Pending, height: int) -> None:
        display_name = html.escape(safe_filename(item.file_name))
        size_text = human_size(item.file_size)
        try:
            await item.status.edit_text(texts.received(display_name, size_text))
        except TelegramAPIError as exc:
            log.debug("status edit skipped: %s", exc)

        job = Job(
            chat_id=chat_id,
            message=item.source,
            file_id=item.file_id,
            file_name=item.file_name,
            file_size=item.file_size,
            status=item.status,
            quality=item.quality or _QUALITY_STANDARD,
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

        # A newer video replaces any selection still waiting for an answer.
        stale = pending.get(message.chat.id)
        if stale is not None:
            _forget(message.chat.id, stale)
            with contextlib.suppress(TelegramAPIError):
                await stale.status.edit_text(texts.SELECTION_REPLACED)

        video = message.video
        status = await message.answer(texts.ask_quality(), reply_markup=_quality_markup())
        pending[message.chat.id] = _Pending(
            status=status,
            source=message,
            file_id=file_id,
            file_name=file_name,
            file_size=file_size,
            width=video.width if video is not None else None,
            height=video.height if video is not None else None,
        )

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
        if len(parts) == 3 and parts[1] == "q":
            if parts[2] not in (_QUALITY_LOSSLESS, _QUALITY_STANDARD):
                return
            item.quality = parts[2]
            if item.quality == _QUALITY_LOSSLESS:
                # No resolution menu: the video keeps its own resolution and
                # compression starts immediately.
                if item.height:
                    await _submit(chat_id, item, item.height)
                else:
                    await _probe_dimensions(chat_id, item, submit=True)
            elif item.height:
                await _show_resolution_menu(chat_id, item)
            else:
                await _probe_dimensions(chat_id, item)
        elif len(parts) == 3 and parts[1] == "h":
            if item.quality is None or item.height is None:
                return
            try:
                height = int(parts[2])
            except ValueError:
                return
            if height not in resolution_options(item.height):
                return
            await _submit(chat_id, item, height)
        elif parts[1:] == ["x"] and _forget(chat_id, item):
            with contextlib.suppress(TelegramAPIError):
                await item.status.edit_text(texts.SELECTION_CANCELLED)

    dp.include_router(router)
