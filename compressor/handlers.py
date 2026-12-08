"""Telegram handlers: commands and incoming video/document messages."""

from __future__ import annotations

import html
import logging
from pathlib import Path

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

from . import texts
from .config import Settings
from .jobs import CompressionService, Job
from .utils import human_size, safe_filename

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


def setup_handlers(dp: Router, service: CompressionService, settings: Settings) -> None:
    """Register all bot handlers on the dispatcher."""
    router = Router()

    @router.message(CommandStart())
    async def cmd_start(message: Message) -> None:
        await message.answer(texts.WELCOME)

    @router.message(Command("help"))
    async def cmd_help(message: Message) -> None:
        await message.answer(texts.HELP)

    @router.message(Command("cancel"))
    async def cmd_cancel(message: Message) -> None:
        if await service.cancel(message.chat.id):
            await message.answer(texts.CANCELLED)
        else:
            await message.answer("در حال حاضر چیزی برای لغو وجود ندارد. ✅")

    @router.message(F.video | F.document)
    async def on_video(message: Message) -> None:
        extracted = extract_video(message)
        if extracted is None:
            return  # not a video: stay silent (e.g. random documents in groups)
        file_id, file_name, file_size = extracted
        display_name = html.escape(safe_filename(file_name))
        size_text = human_size(file_size)

        # Official Bot API cannot download files larger than this.
        if (
            settings.mode == "official"
            and file_size is not None
            and file_size > settings.official_max_download
        ):
            await message.answer(
                texts.official_download_limit(size_text, human_size(settings.official_max_download))
            )
            return

        if service.is_busy(message.chat.id):
            await message.answer(texts.BUSY)
            return

        status = await message.answer(texts.received(display_name, size_text))
        job = Job(
            chat_id=message.chat.id,
            message=message,
            file_id=file_id,
            file_name=file_name,
            file_size=file_size,
            status=status,
        )
        position = await service.submit(job)
        if position > 1 and not job.started:
            try:
                await status.edit_text(texts.received(display_name, size_text, position))
            except TelegramAPIError as exc:
                log.debug("could not show queue position: %s", exc)

    # Without this call the router (and every handler above) stays detached:
    # the bot would poll Telegram happily while silently ignoring all updates.
    dp.include_router(router)
