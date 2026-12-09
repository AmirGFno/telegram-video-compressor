"""End-to-end pipeline test with a fake Telegram bot.

Exercises download → probe → plan → real ffmpeg → upload → cleanup using a
fake bot session that serves real generated video bytes.  ffprobe is replaced
by a tiny executable script because CI machines do not ship ffprobe binaries.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from compressor.config import load_settings
from compressor.hardware import Encoder
from compressor.jobs import CompressionService, Job
from tests.conftest import ALL_ENV_KEYS, VALID_TOKEN

CPU = Encoder(key="cpu", codec="libx264", label="x264 (پردازشگر)")


def _generate_sample(ffmpeg: str, path: Path) -> None:
    result = subprocess.run(
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=640x360:rate=30:duration=2",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=2",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-b:v",
            "6M",
            "-c:a",
            "aac",
            str(path),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def _write_fake_ffprobe(path: Path) -> None:
    payload = {
        "format": {"duration": "2.0", "size": "100", "bit_rate": "6000000"},
        "streams": [
            {
                "codec_type": "video",
                "codec_name": "h264",
                "width": 640,
                "height": 360,
                "bit_rate": "5900000",
                "avg_frame_rate": "30/1",
                "r_frame_rate": "30/1",
                "pix_fmt": "yuv420p",
                "disposition": {"attached_pic": 0},
            },
            {
                "codec_type": "audio",
                "codec_name": "aac",
                "bit_rate": "128000",
            },
        ],
    }
    inner = json.dumps(payload)
    path.write_text(f"#!/usr/bin/env python3\nimport sys\nsys.stdout.write({inner!r})\n")
    path.chmod(0o755)


class FakeStatus:
    def __init__(self) -> None:
        self.texts: list[str] = []

    async def edit_text(self, text: str) -> None:
        self.texts.append(text)


class FakeAPI:
    is_local = False

    def file_url(self, token: str, file_path: object) -> str:
        return f"https://fake-api.example/file/bot{token}/{file_path}"


class FakeSession:
    def __init__(self, data: bytes) -> None:
        self.api = FakeAPI()
        self.data = data

    async def stream_content(
        self, *, url: str, headers=None, timeout=30, chunk_size=65536, raise_for_status=True
    ):
        for start in range(0, len(self.data), chunk_size):
            yield self.data[start : start + chunk_size]


class FakeBot:
    def __init__(self, data: bytes) -> None:
        self.token = "123456:TESTTOKEN"
        self.session = FakeSession(data)
        self.sent: list[dict] = []

    async def get_file(self, file_id: str) -> SimpleNamespace:
        return SimpleNamespace(file_path="videos/abc123.mp4")

    async def send_document(self, chat_id: int, document, *, caption: str | None = None):
        # The file must still exist on disk while Telegram is "receiving" it.
        size = Path(document.path).stat().st_size
        self.sent.append(
            {
                "chat_id": chat_id,
                "filename": document.filename,
                "caption": caption or "",
                "size": size,
            }
        )
        return SimpleNamespace(message_id=99)


def test_full_pipeline(ffmpeg_path: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sample = tmp_path / "sample.mp4"
    _generate_sample(ffmpeg_path, sample)
    data = sample.read_bytes()

    fake_ffprobe = tmp_path / "ffprobe"
    _write_fake_ffprobe(fake_ffprobe)

    work_dir = tmp_path / "work"
    work_dir.mkdir()

    # Isolated settings pointing at the real ffmpeg and the fake ffprobe.
    monkeypatch.setenv("BOT_TOKEN", VALID_TOKEN)
    monkeypatch.setenv("TEMP_DIR", str(work_dir))
    for key in ALL_ENV_KEYS:
        if key not in ("BOT_TOKEN", "TEMP_DIR"):
            monkeypatch.delenv(key, raising=False)
    settings = load_settings()
    settings = replace(settings, ffmpeg_path=ffmpeg_path, ffprobe_path=str(fake_ffprobe))

    bot = FakeBot(data)
    status = FakeStatus()
    service = CompressionService(bot, settings, CPU)

    async def scenario() -> None:
        await service.start()
        try:
            job = Job(
                chat_id=42,
                message=None,  # type: ignore[arg-type] - not used by the pipeline
                file_id="BAACAgIAAxkBAAI",
                file_name="clip.mp4",
                file_size=len(data),
                status=status,  # type: ignore[arg-type]
            )
            position = await service.submit(job)
            assert position == 1
            await asyncio.wait_for(service._queue.join(), timeout=180)
        finally:
            await service.stop()

    asyncio.run(scenario())

    # --- upload happened -------------------------------------------------
    assert len(bot.sent) == 1
    sent = bot.sent[0]
    assert sent["chat_id"] == 42
    assert sent["filename"] == "clip_compressed.mp4"
    assert sent["size"] > 0
    assert "فشرده‌سازی انجام شد" in sent["caption"]
    assert "کاهش" in sent["caption"]

    # --- status messages went through every stage ------------------------
    joined = "\n".join(status.texts)
    assert "در حال دریافت فایل" in joined
    assert "در حال فشرده‌سازی" in joined
    assert "در حال ارسال فایل نهایی" in joined
    assert status.texts[-1].startswith("✅ ارسال شد")

    # --- workspace cleaned up --------------------------------------------
    assert list(work_dir.iterdir()) == []


class NoDownloadBot(FakeBot):
    """A pre-downloaded input must skip get_file entirely."""

    async def get_file(self, file_id: str) -> SimpleNamespace:
        raise AssertionError("get_file must not be called for a pre-downloaded input")


def test_pipeline_with_pre_downloaded_input(
    ffmpeg_path: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The resolution menu downloads once; the job must reuse that file."""
    sample = tmp_path / "sample.mp4"
    _generate_sample(ffmpeg_path, sample)
    data = sample.read_bytes()

    fake_ffprobe = tmp_path / "ffprobe"
    _write_fake_ffprobe(fake_ffprobe)

    work_dir = tmp_path / "work"
    work_dir.mkdir()
    selection_dir = work_dir / "sel"
    selection_dir.mkdir()
    input_path = selection_dir / "input.mp4"
    input_path.write_bytes(data)

    monkeypatch.setenv("BOT_TOKEN", VALID_TOKEN)
    monkeypatch.setenv("TEMP_DIR", str(work_dir))
    for key in ALL_ENV_KEYS:
        if key not in ("BOT_TOKEN", "TEMP_DIR"):
            monkeypatch.delenv(key, raising=False)
    settings = load_settings()
    settings = replace(settings, ffmpeg_path=ffmpeg_path, ffprobe_path=str(fake_ffprobe))

    bot = NoDownloadBot(data)
    status = FakeStatus()
    service = CompressionService(bot, settings, CPU)

    async def scenario() -> None:
        await service.start()
        try:
            job = Job(
                chat_id=42,
                message=None,  # type: ignore[arg-type] - not used by the pipeline
                file_id="BAACAgIAAxkBAAI",
                file_name="clip.mp4",
                file_size=len(data),
                status=status,  # type: ignore[arg-type]
                quality="lossless",
                target_height=360,
                input_path=input_path,
            )
            position = await service.submit(job)
            assert position == 1
            await asyncio.wait_for(service._queue.join(), timeout=180)
        finally:
            await service.stop()

    asyncio.run(scenario())

    assert len(bot.sent) == 1
    sent = bot.sent[0]
    assert sent["filename"] == "clip_compressed.mp4"
    assert "فشرده‌سازی انجام شد" in sent["caption"]

    joined = "\n".join(status.texts)
    assert "در حال دریافت فایل" not in joined  # download was skipped
    assert "در حال فشرده‌سازی" in joined
    assert status.texts[-1].startswith("✅ ارسال شد")

    # the pre-downloaded directory is owned (and cleaned) by the pipeline
    assert list(work_dir.iterdir()) == []


def test_trim_pipeline_keeps_the_clip_and_hands_it_back(
    ffmpeg_path: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A trim job sends the clip, then hands the temp dir to the caller."""
    sample = tmp_path / "sample.mp4"
    _generate_sample(ffmpeg_path, sample)
    data = sample.read_bytes()

    fake_ffprobe = tmp_path / "ffprobe"
    _write_fake_ffprobe(fake_ffprobe)

    work_dir = tmp_path / "work"
    work_dir.mkdir()

    monkeypatch.setenv("BOT_TOKEN", VALID_TOKEN)
    monkeypatch.setenv("TEMP_DIR", str(work_dir))
    for key in ALL_ENV_KEYS:
        if key not in ("BOT_TOKEN", "TEMP_DIR"):
            monkeypatch.delenv(key, raising=False)
    settings = load_settings()
    settings = replace(settings, ffmpeg_path=ffmpeg_path, ffprobe_path=str(fake_ffprobe))

    bot = FakeBot(data)
    status = FakeStatus()
    service = CompressionService(bot, settings, CPU)
    handed: list[tuple[object, Path]] = []

    async def on_done(sent: object, output_path: Path) -> None:
        handed.append((sent, output_path))

    async def scenario() -> None:
        await service.start()
        try:
            job = Job(
                chat_id=42,
                message=None,  # type: ignore[arg-type] - not used by the pipeline
                file_id="BAACAgIAAxkBAAI",
                file_name="clip.mp4",
                file_size=len(data),
                status=status,  # type: ignore[arg-type]
                trim_start=0.5,
                trim_end=1.5,
                on_done=on_done,
            )
            await service.submit(job)
            await asyncio.wait_for(service._queue.join(), timeout=180)
        finally:
            await service.stop()

    asyncio.run(scenario())

    assert len(bot.sent) == 1
    sent = bot.sent[0]
    assert sent["filename"] == "clip_trimmed.mp4"
    assert "برش" in sent["caption"]
    assert sent["size"] < len(data)  # the clip is shorter than the source

    # The caller kept the temp dir and got the clip path back.
    assert len(handed) == 1
    output_path = handed[0][1]
    assert output_path.exists()
    # The temp dir survives the job; the caller (handlers) prunes the source
    # and re-opens the menu for the clip.
    assert sorted(path.name for path in work_dir.rglob("*") if path.is_file()) == [
        "input.mp4",
        "output.mp4",
    ]

    import shutil

    shutil.rmtree(work_dir, ignore_errors=True)
