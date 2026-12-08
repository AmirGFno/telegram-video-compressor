"""Tests for the streaming downloader with a fake bot session."""

from __future__ import annotations

import asyncio
from pathlib import Path

import aiohttp
import pytest

from compressor.downloader import download_file
from compressor.exceptions import DownloadError, JobCancelled


class FakeAPI:
    is_local = False

    def file_url(self, token: str, path: object) -> str:
        return f"https://api.example/file/bot{token}/{path}"


class LocalAPI:
    """Mimics TelegramAPIServer(is_local=True): absolute paths on disk."""

    is_local = True

    def file_url(self, token: str, path: object) -> str:  # noqa: ARG002
        raise AssertionError("file_url must not be used in local mode")


class FakeSession:
    def __init__(self, chunks: list[bytes], *, fail: bool = False) -> None:
        self.api = FakeAPI()
        self.chunks = chunks
        self.fail = fail
        self.requested_url: str | None = None

    async def stream_content(
        self,
        *,
        url: str,
        headers: dict | None = None,  # noqa: ARG002 - interface compatibility
        timeout: int = 30,  # noqa: ARG002
        chunk_size: int = 65536,  # noqa: ARG002
        raise_for_status: bool = True,  # noqa: ARG002
    ):
        self.requested_url = url
        if self.fail:
            raise aiohttp.ClientConnectionError("connection reset")
        for chunk in self.chunks:
            yield chunk


class FakeBot:
    def __init__(self, session: FakeSession) -> None:
        self.token = "123456:SECRET"
        self.session = session


def test_download_writes_all_bytes(tmp_path: Path) -> None:
    session = FakeSession([b"a" * 1000, b"b" * 500])
    bot = FakeBot(session)
    events: list[tuple[int, int | None, float]] = []
    dest = tmp_path / "file.bin"

    total = asyncio.run(
        download_file(
            bot,
            "videos/file.mp4",
            dest,
            total_size=1500,
            on_progress=lambda done, size, speed: events.append((done, size, speed)),
        )
    )

    assert total == 1500
    assert dest.read_bytes() == b"a" * 1000 + b"b" * 500
    assert session.requested_url == "https://api.example/file/bot123456:SECRET/videos/file.mp4"
    assert [event[0] for event in events] == [1000, 1500]
    assert events[-1][1] == 1500
    assert events[-1][2] > 0


def test_download_honors_cancel_event(tmp_path: Path) -> None:
    session = FakeSession([b"x" * 100])
    bot = FakeBot(session)
    cancel = asyncio.Event()
    cancel.set()
    dest = tmp_path / "file.bin"

    with pytest.raises(JobCancelled):
        asyncio.run(download_file(bot, "file.mp4", dest, cancel_event=cancel))


def test_download_wraps_network_errors(tmp_path: Path) -> None:
    session = FakeSession([], fail=True)
    bot = FakeBot(session)
    dest = tmp_path / "file.bin"

    with pytest.raises(DownloadError, match="download failed"):
        asyncio.run(download_file(bot, "file.mp4", dest))


def test_download_rejects_empty_response(tmp_path: Path) -> None:
    session = FakeSession([])
    bot = FakeBot(session)
    dest = tmp_path / "file.bin"

    with pytest.raises(DownloadError, match="empty file"):
        asyncio.run(download_file(bot, "file.mp4", dest))


def test_local_mode_reads_from_shared_disk(tmp_path: Path) -> None:
    source = tmp_path / "file_0"
    source.write_bytes(b"q" * 3000)
    dest = tmp_path / "out.bin"
    session = FakeSession([])  # HTTP stream must never be touched
    session.api = LocalAPI()
    bot = FakeBot(session)
    events: list[tuple[int, int | None]] = []

    total = asyncio.run(
        download_file(
            bot,
            str(source),
            dest,
            on_progress=lambda done, size, speed: events.append((done, size)),
        )
    )

    assert total == 3000
    assert dest.read_bytes() == b"q" * 3000
    # total_size is filled in from the disk file when the caller does not know it
    assert events[-1] == (3000, 3000)


def test_local_mode_missing_file_raises(tmp_path: Path) -> None:
    session = FakeSession([])
    session.api = LocalAPI()
    bot = FakeBot(session)
    dest = tmp_path / "out.bin"

    with pytest.raises(DownloadError, match="local file not found"):
        asyncio.run(download_file(bot, str(tmp_path / "ghost"), dest))


def test_local_mode_cancel(tmp_path: Path) -> None:
    source = tmp_path / "file_0"
    source.write_bytes(b"y" * 100)
    dest = tmp_path / "out.bin"
    session = FakeSession([])
    session.api = LocalAPI()
    bot = FakeBot(session)
    cancel = asyncio.Event()
    cancel.set()

    with pytest.raises(JobCancelled):
        asyncio.run(download_file(bot, str(source), dest, cancel_event=cancel))
