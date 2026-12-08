"""Handler wiring tests: menus, callbacks and the update → reply path.

Regression: ``setup_handlers`` used to build a Router without ever attaching
it to the Dispatcher, so the live bot authorized and polled normally but
silently ignored every incoming update.  These tests feed real updates
through the dispatcher and assert that the bot asks its questions, shows a
resolution menu capped at the native height and submits a configured job.
"""

from __future__ import annotations

import asyncio
import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.methods import AnswerCallbackQuery, EditMessageText, GetFile, SendMessage
from aiogram.types import (
    CallbackQuery,
    Chat,
    File,
    InlineKeyboardMarkup,
    Message,
    MessageEntity,
    Update,
    User,
    Video,
)

from compressor import texts
from compressor.config import Settings
from compressor.handlers import setup_handlers
from compressor.transcoder import VideoInfo

TOKEN = "123456789:AA" + "B" * 30
NOW = datetime(2026, 12, 8, tzinfo=UTC)


class RecordingSession(BaseSession):
    """Session stub that records every API call and fakes its response."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[object] = []
        self.responses: list[Message] = []

    async def close(self) -> None:
        pass

    async def make_request(self, bot: Bot, method: object, timeout: int | None = None) -> object:
        self.calls.append(method)
        if isinstance(method, SendMessage):
            reply = Message(
                message_id=len(self.responses) + 1,
                date=NOW,
                chat=Chat(id=int(method.chat_id), type="private"),
                text=method.text,
                reply_markup=method.reply_markup,
            )
        elif isinstance(method, EditMessageText):
            reply = Message(
                message_id=method.message_id,
                date=NOW,
                chat=Chat(id=int(method.chat_id), type="private"),
                text=method.text,
                reply_markup=method.reply_markup,
            )
        elif isinstance(method, AnswerCallbackQuery):
            return True
        elif isinstance(method, GetFile):
            return File(file_id="file1", file_unique_id="uniq1", file_path="videos/abc.mp4")
        else:
            raise AssertionError(f"unexpected API call: {type(method).__name__}")
        # Mount the response to the bot, exactly like the real session does:
        # shortcuts such as message.edit_text() need the bot context.
        mounted = Message.model_validate(reply.model_dump(), context={"bot": bot})
        self.responses.append(mounted)
        return mounted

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


class FakeService:
    """Minimal stand-in for CompressionService used by the handlers."""

    def __init__(self, bot: Bot) -> None:
        self.bot = bot
        self.busy = False
        self.submitted: list[object] = []

    def is_busy(self, chat_id: int) -> bool:
        return self.busy

    async def submit(self, job: object) -> int:
        self.submitted.append(job)
        return 1


def _build(settings: Settings) -> tuple[Dispatcher, RecordingSession, Bot, FakeService]:
    session = RecordingSession()
    bot = Bot(TOKEN, session=session)
    dp = Dispatcher()
    service = FakeService(bot)
    setup_handlers(dp, service, settings)
    return dp, session, bot, service


def _video_message(*, height: int = 1080, width: int = 1920) -> Message:
    video = Video(
        file_id="BAACAgIAAxkBAAI",
        file_unique_id="AgAD",
        width=width,
        height=height,
        duration=30,
        file_size=5000,
    )
    return Message(
        message_id=1,
        date=NOW,
        chat=Chat(id=42, type="private"),
        from_user=User(id=42, is_bot=False, first_name="Test"),
        video=video,
    )


def _document_message() -> Message:
    from aiogram.types import Document

    document = Document(
        file_id="BAACAgIAAxkBAAI",
        file_unique_id="AgAD",
        mime_type="video/mp4",
        file_name="clip.mp4",
        file_size=5000,
    )
    return Message(
        message_id=1,
        date=NOW,
        chat=Chat(id=42, type="private"),
        from_user=User(id=42, is_bot=False, first_name="Test"),
        document=document,
    )


def _text_message(text: str) -> Message:
    command = text.split()[0]
    return Message(
        message_id=1,
        date=NOW,
        chat=Chat(id=42, type="private"),
        from_user=User(id=42, is_bot=False, first_name="Test"),
        text=text,
        entities=[
            MessageEntity(type="bot_command", offset=0, length=len(command)),
        ],
    )


def _update(update_id: int, **kwargs: object) -> Update:
    return Update(update_id=update_id, **kwargs)  # type: ignore[arg-type]


def _callback(session: RecordingSession, data: str, update_id: int) -> Update:
    """A callback query on the latest message the bot sent/edited."""
    assert session.responses, "expected a bot message to attach the callback to"
    status = session.responses[-1]
    query = CallbackQuery(
        id=f"cb{update_id}",
        from_user=User(id=42, is_bot=False, first_name="Test"),
        chat_instance="chat-instance",
        message=status,
        data=data,
    )
    return _update(update_id, callback_query=query)


def _buttons(markup: InlineKeyboardMarkup | None) -> list[tuple[str, str]]:
    assert markup is not None, "expected an inline keyboard"
    return [
        (button.text, button.callback_data or "")
        for row in markup.inline_keyboard
        for button in row
    ]


def _sends(session: RecordingSession) -> list[SendMessage]:
    return [m for m in session.calls if isinstance(m, SendMessage)]


def _edits(session: RecordingSession) -> list[EditMessageText]:
    return [m for m in session.calls if isinstance(m, EditMessageText)]


# ---------------------------------------------------------------------------
# wiring
# ---------------------------------------------------------------------------


def test_router_is_attached_to_dispatcher(settings: Settings) -> None:
    dp = Dispatcher()
    setup_handlers(dp, FakeService(Bot(TOKEN, session=RecordingSession())), settings)
    assert "message" in dp.resolve_used_update_types()


def test_start_command_gets_welcome_reply(settings: Settings) -> None:
    session = RecordingSession()
    bot = Bot(TOKEN, session=session)
    dp = Dispatcher()
    setup_handlers(dp, FakeService(bot), settings)

    async def scenario() -> None:
        await dp.feed_update(bot=bot, update=_update(1, message=_text_message("/start")))

    asyncio.run(scenario())
    assert len(_sends(session)) == 1
    assert _sends(session)[0].text == texts.WELCOME


# ---------------------------------------------------------------------------
# pre-flight menus
# ---------------------------------------------------------------------------


def test_video_asks_for_quality_first(settings: Settings) -> None:
    dp, session, bot, service = _build(settings)

    async def scenario() -> None:
        await dp.feed_update(bot=bot, update=_update(1, message=_video_message()))

    asyncio.run(scenario())
    sends = _sends(session)
    assert len(sends) == 1
    assert "کیفیت خروجی" in (sends[0].text or "")
    labels = _buttons(sends[0].reply_markup)
    assert labels == [
        (texts.Q_BTN_LOSSLESS, "tvc:q:lossless"),
        (texts.Q_BTN_STANDARD, "tvc:q:standard"),
        (texts.CANCEL_BTN, "tvc:x"),
    ]
    assert service.submitted == []  # nothing runs before both answers


def test_resolution_menu_is_capped_at_native(settings: Settings) -> None:
    dp, session, bot, service = _build(settings)

    async def scenario() -> None:
        await dp.feed_update(bot=bot, update=_update(1, message=_video_message(height=1080)))
        await dp.feed_update(bot=bot, update=_callback(session, "tvc:q:standard", 2))

    asyncio.run(scenario())
    edits = _edits(session)
    assert len(edits) == 1
    assert "رزولوشن خروجی" in (edits[0].text or "")
    assert "1080p" in (edits[0].text or "")
    labels = _buttons(edits[0].reply_markup)
    # native first, then only smaller standard heights, cancel last
    assert [data for _, data in labels] == [
        "tvc:h:1080",
        "tvc:h:720",
        "tvc:h:480",
        "tvc:h:360",
        "tvc:h:240",
        "tvc:x",
    ]
    assert "خود ویدیو" in labels[0][0]
    assert service.submitted == []


def test_small_video_offers_only_available_heights(settings: Settings) -> None:
    dp, session, bot, _service = _build(settings)

    async def scenario() -> None:
        await dp.feed_update(bot=bot, update=_update(1, message=_video_message(height=360)))
        await dp.feed_update(bot=bot, update=_callback(session, "tvc:q:standard", 2))

    asyncio.run(scenario())
    labels = _buttons(_edits(session)[-1].reply_markup)
    assert [data for _, data in labels] == ["tvc:h:360", "tvc:h:240", "tvc:x"]


def test_resolution_choice_submits_job_with_user_options(settings: Settings) -> None:
    dp, session, bot, service = _build(settings)

    async def scenario() -> None:
        await dp.feed_update(bot=bot, update=_update(1, message=_video_message(height=1080)))
        await dp.feed_update(bot=bot, update=_callback(session, "tvc:q:standard", 2))
        await dp.feed_update(bot=bot, update=_callback(session, "tvc:h:720", 3))
        # a stale second tap must not submit twice
        await dp.feed_update(bot=bot, update=_callback(session, "tvc:h:480", 4))

    asyncio.run(scenario())
    assert len(service.submitted) == 1
    job = service.submitted[0]
    assert job.quality == "standard"
    assert job.target_height == 720
    assert job.input_path is None  # video metadata knew the resolution
    assert any("فایل دریافت شد" in (edit.text or "") for edit in _edits(session))


def test_cancel_button_cancels_the_selection(settings: Settings) -> None:
    dp, session, bot, service = _build(settings)

    async def scenario() -> None:
        await dp.feed_update(bot=bot, update=_update(1, message=_video_message()))
        await dp.feed_update(bot=bot, update=_callback(session, "tvc:x", 2))
        # the menu is gone: a late quality tap changes nothing
        await dp.feed_update(bot=bot, update=_callback(session, "tvc:q:lossless", 3))

    asyncio.run(scenario())
    assert any("انتخاب لغو" in (edit.text or "") for edit in _edits(session))
    assert service.submitted == []


def test_busy_chat_gets_no_menu(settings: Settings) -> None:
    dp, session, bot, service = _build(settings)
    service.busy = True

    async def scenario() -> None:
        await dp.feed_update(bot=bot, update=_update(1, message=_video_message()))

    asyncio.run(scenario())
    sends = _sends(session)
    assert len(sends) == 1
    assert sends[0].reply_markup is None
    assert "در حال پردازش" in (sends[0].text or "")


def test_document_without_metadata_downloads_to_probe(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    dp, session, bot, service = _build(settings)
    downloaded: list[Path] = []

    async def fake_download(_bot: object, _file_path: object, dest: Path, **kwargs: object) -> None:
        downloaded.append(Path(dest))
        Path(dest).write_bytes(b"fake-video-bytes")

    async def fake_probe(path: object, **kwargs: object) -> VideoInfo:
        assert Path(path).exists()
        return VideoInfo(
            duration=2.0,
            width=1280,
            height=720,
            fps=30.0,
            v_codec="h264",
            a_codec="aac",
            v_bitrate_kbps=800,
            a_bitrate_kbps=128,
            size_bytes=16,
            pix_fmt="yuv420p",
            has_video=True,
        )

    monkeypatch.setattr("compressor.handlers.download_file", fake_download)
    monkeypatch.setattr("compressor.handlers.probe", fake_probe)

    async def scenario() -> None:
        await dp.feed_update(bot=bot, update=_update(1, message=_document_message()))
        await dp.feed_update(bot=bot, update=_callback(session, "tvc:q:standard", 2))
        labels = _buttons(_edits(session)[-1].reply_markup)
        assert [data for _, data in labels] == [
            "tvc:h:720",
            "tvc:h:480",
            "tvc:h:360",
            "tvc:h:240",
            "tvc:x",
        ]
        await dp.feed_update(bot=bot, update=_callback(session, "tvc:h:480", 3))

    try:
        asyncio.run(scenario())
    finally:
        if service.submitted and service.submitted[0].input_path is not None:
            shutil.rmtree(Path(service.submitted[0].input_path).parent, ignore_errors=True)

    assert len(downloaded) == 1
    assert len(service.submitted) == 1
    job = service.submitted[0]
    assert job.quality == "standard"
    assert job.target_height == 480
    assert job.input_path is not None  # the pipeline reuses the probed file


def test_lossless_starts_immediately_at_native_resolution(settings: Settings) -> None:
    """'No quality loss' skips the resolution menu and keeps the native size."""
    dp, session, bot, service = _build(settings)

    async def scenario() -> None:
        await dp.feed_update(bot=bot, update=_update(1, message=_video_message(height=1080)))
        await dp.feed_update(bot=bot, update=_callback(session, "tvc:q:lossless", 2))

    asyncio.run(scenario())
    edits = _edits(session)
    assert len(edits) == 1  # straight to "received" — no resolution menu
    assert "رزولوشن خروجی" not in (edits[0].text or "")
    assert "فایل دریافت شد" in (edits[0].text or "")
    assert len(service.submitted) == 1
    job = service.submitted[0]
    assert job.quality == "lossless"
    assert job.target_height == 1080  # the video's own resolution
    assert job.input_path is None


def test_document_lossless_submits_directly_after_probe(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Documents need one download+probe, then lossless starts by itself."""
    dp, session, bot, service = _build(settings)

    async def fake_download(_bot: object, _file_path: object, dest: Path, **kwargs: object) -> None:
        Path(dest).write_bytes(b"fake-video-bytes")

    async def fake_probe(path: object, **kwargs: object) -> VideoInfo:
        return VideoInfo(
            duration=2.0,
            width=1280,
            height=720,
            fps=30.0,
            v_codec="h264",
            a_codec="aac",
            v_bitrate_kbps=800,
            a_bitrate_kbps=128,
            size_bytes=16,
            pix_fmt="yuv420p",
            has_video=True,
        )

    monkeypatch.setattr("compressor.handlers.download_file", fake_download)
    monkeypatch.setattr("compressor.handlers.probe", fake_probe)

    async def scenario() -> None:
        await dp.feed_update(bot=bot, update=_update(1, message=_document_message()))
        await dp.feed_update(bot=bot, update=_callback(session, "tvc:q:lossless", 2))

    try:
        asyncio.run(scenario())
    finally:
        if service.submitted and service.submitted[0].input_path is not None:
            shutil.rmtree(Path(service.submitted[0].input_path).parent, ignore_errors=True)

    assert not any("رزولوشن خروجی" in (edit.text or "") for edit in _edits(session))
    assert len(service.submitted) == 1
    job = service.submitted[0]
    assert job.quality == "lossless"
    assert job.target_height == 720  # probed native resolution
    assert job.input_path is not None
