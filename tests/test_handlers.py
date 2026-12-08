"""Handler wiring tests: updates must actually reach the registered handlers.

Regression: ``setup_handlers`` used to build a Router without ever attaching
it to the Dispatcher, so the live bot authorized and polled normally but
silently ignored every incoming update (no handlers matched, no errors in
the log). These tests feed real updates through the dispatcher and assert
that the bot answers.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.enums import MessageEntityType
from aiogram.methods import SendMessage
from aiogram.types import (
    Chat,
    Message,
    MessageEntity,
    Update,
    User,
    Video,
)

from compressor import texts
from compressor.config import Settings
from compressor.handlers import setup_handlers

TOKEN = "123456789:AA" + "B" * 30


class RecordingSession(BaseSession):
    """Session stub that records outgoing sendMessage calls."""

    def __init__(self) -> None:
        super().__init__()
        self.sent: list[SendMessage] = []

    async def close(self) -> None:
        pass

    async def make_request(
        self,
        bot: Bot,
        method: object,
        timeout: int | None = None,
    ) -> Message:
        if not isinstance(method, SendMessage):
            raise AssertionError(f"unexpected API call: {type(method).__name__}")
        self.sent.append(method)
        return Message(
            message_id=len(self.sent),
            date=datetime.now(UTC),
            chat=Chat(id=int(method.chat_id), type="private"),
            text=method.text,
        )

    async def stream_content(  # type: ignore[override]
        self,
        url: str,
        headers: dict[str, object] | None = None,
        timeout: int = 30,
        chunk_size: int = 65536,
        raise_for_status: bool = True,
    ):  # pragma: no cover - never used by these tests
        raise AssertionError("streaming is not expected in these tests")
        yield b""


def _message(text: str | None = None, *, video: Video | None = None) -> Message:
    entities = None
    if text is not None:
        command_length = len(text.split()[0])
        entities = [
            MessageEntity(type=MessageEntityType.BOT_COMMAND, offset=0, length=command_length)
        ]
    return Message(
        message_id=1,
        date=datetime.now(UTC),
        chat=Chat(id=42, type="private"),
        from_user=User(id=42, is_bot=False, first_name="Test"),
        text=text,
        entities=entities,
        video=video,
    )


def _update(message: Message) -> Update:
    return Update(update_id=1, message=message)


def test_router_is_attached_to_dispatcher(settings: Settings) -> None:
    dp = Dispatcher()
    setup_handlers(dp, SimpleNamespace(), settings)
    assert "message" in dp.resolve_used_update_types()


def test_start_command_gets_welcome_reply(settings: Settings) -> None:
    session = RecordingSession()
    bot = Bot(TOKEN, session=session)
    dp = Dispatcher()
    setup_handlers(dp, SimpleNamespace(), settings)

    async def scenario() -> None:
        await dp.feed_update(bot=bot, update=_update(_message("/start")))

    asyncio.run(scenario())
    assert len(session.sent) == 1
    assert session.sent[0].text == texts.WELCOME


def test_video_message_submits_a_job(settings: Settings) -> None:
    session = RecordingSession()
    bot = Bot(TOKEN, session=session)
    dp = Dispatcher()
    submitted: list[object] = []

    async def submit(job: object) -> int:
        submitted.append(job)
        return 1

    service = SimpleNamespace(is_busy=lambda _chat_id: False, submit=submit)
    setup_handlers(dp, service, settings)

    video = Video(
        file_id="BAACAgIAAxkBAAI",
        file_unique_id="AgAD",
        width=1280,
        height=720,
        duration=3,
        file_size=1024,
    )

    async def scenario() -> None:
        await dp.feed_update(bot=bot, update=_update(_message(video=video)))

    asyncio.run(scenario())
    assert len(submitted) == 1
    assert len(session.sent) == 1
    assert "فایل دریافت شد" in (session.sent[0].text or "")
