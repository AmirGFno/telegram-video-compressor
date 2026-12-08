"""Application entry point: configuration, hardware detection, polling."""

from __future__ import annotations

import asyncio
import logging
import shutil
import sys

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import PRODUCTION, TelegramAPIServer
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramNetworkError, TelegramUnauthorizedError

from .config import ConfigError, Settings, load_settings
from .handlers import setup_handlers
from .hardware import Encoder, HardwareError, detect_encoder
from .jobs import CompressionService

log = logging.getLogger("compressor")


def _setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level),
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    logging.getLogger("aiohttp").setLevel(logging.WARNING)
    logging.getLogger("aiogram").setLevel(logging.INFO)


def _check_tools(settings: Settings) -> None:
    missing = [
        tool for tool in (settings.ffmpeg_path, settings.ffprobe_path) if shutil.which(tool) is None
    ]
    if missing:
        print(f"❌ ابزار موردنیاز یافت نشد: {', '.join(missing)}", file=sys.stderr)
        print(
            "   لطفاً ffmpeg را نصب کنید (مثلاً: sudo apt install ffmpeg) "
            "یا مسیر آن را در FFMPEG_PATH / FFPROBE_PATH تنظیم کنید.",
            file=sys.stderr,
        )
        sys.exit(1)


async def _run(settings: Settings, encoder: Encoder) -> None:
    if settings.mode == "local":
        # is_local=True: getFile returns absolute paths on the server's disk
        # (the server exposes no HTTP file route), so the downloader reads
        # them from the shared filesystem.
        api = TelegramAPIServer.from_base(settings.bot_api_base or "", is_local=True)
        log.info("transport: Local Bot API server at %s", settings.bot_api_base)
    else:
        api = PRODUCTION
        log.info(
            "transport: official Bot API (download limit %s)",
            settings.official_max_download,
        )

    session = AiohttpSession(api=api, timeout=settings.api_timeout)
    bot = Bot(
        settings.bot_token,
        session=session,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher()
    service = CompressionService(bot, settings, encoder)
    setup_handlers(dp, service, settings)

    # Wait until Telegram is reachable and the token is valid. bot.me() caches
    # the result, so the polling loop's own me() call becomes a no-op and can
    # no longer kill the process on a transient connection error.
    while True:
        try:
            me = await bot.me()
            break
        except TelegramUnauthorizedError:
            print(
                "❌ BOT_TOKEN نامعتبر است؛ توکن جدید از @BotFather بگیرید و دوباره اجرا کنید.",
                file=sys.stderr,
            )
            raise SystemExit(1) from None
        except TelegramNetworkError as exc:
            log.warning("Telegram is unreachable (%s); retrying in 10 seconds...", exc)
            await asyncio.sleep(10)
    log.info("bot authorized as @%s", me.username)

    dp.startup.register(service.start)
    dp.shutdown.register(service.stop)

    # The getUpdates loop already retries network errors internally; this
    # outer guard covers failures of the polling bootstrap itself.
    while True:
        try:
            await dp.start_polling(bot)
            return  # clean shutdown requested via SIGINT/SIGTERM
        except TelegramNetworkError as exc:
            log.warning("polling interrupted (%s); restarting in 10 seconds...", exc)
            await asyncio.sleep(10)


def main() -> None:
    try:
        settings = load_settings()
    except ConfigError as exc:
        print(f"❌ خطا در پیکربندی: {exc}", file=sys.stderr)
        sys.exit(1)

    _setup_logging(settings.log_level)
    _check_tools(settings)

    try:
        encoder = detect_encoder(settings.hardware, ffmpeg=settings.ffmpeg_path)
    except HardwareError as exc:
        print(f"❌ encoder detection failed: {exc}", file=sys.stderr)
        print(
            "   لطفاً ffmpeg را با پشتیبانی از libx264 نصب کنید "
            "(بستهٔ استاندارد distro ها شامل آن است).",
            file=sys.stderr,
        )
        sys.exit(1)
    log.info("encoder: %s (%s)", encoder.key, encoder.codec)

    asyncio.run(_run(settings, encoder))


if __name__ == "__main__":
    main()
