"""Tests for the job queue service lifecycle."""

from __future__ import annotations

import asyncio

from compressor.config import Settings
from compressor.hardware import Encoder
from compressor.jobs import CompressionService, Job

CPU = Encoder(key="cpu", codec="libx264", label="x264 (پردازشگر)")


def _job(chat_id: int = 1) -> Job:
    return Job(
        chat_id=chat_id,
        message=None,  # type: ignore[arg-type] - unused outside the pipeline
        file_id="BAACAgIAAxkBAAI",
        file_name="clip.mp4",
        file_size=1024,
        status=None,
    )


def test_service_start_is_idempotent(settings: Settings) -> None:
    service = CompressionService(None, settings, CPU)  # type: ignore[arg-type]

    async def scenario() -> None:
        await service.start()
        await service.start()  # polling retries must not spawn extra workers
        assert len(service._workers) == settings.max_concurrent_jobs
        await service.stop()
        assert service._workers == []
        await service.stop()  # stopping twice is safe

    asyncio.run(scenario())


def test_queued_job_can_be_cancelled(settings: Settings) -> None:
    service = CompressionService(None, settings, CPU)  # type: ignore[arg-type]

    async def scenario() -> None:
        # Workers are not started, so the job stays queued.
        position = await service.submit(_job())
        assert position == 1
        assert service.is_busy(1)

        assert await service.cancel(1) is True
        assert not service.is_busy(1)
        assert await service.cancel(1) is False  # nothing left to cancel

        # The chat is free for a new submission right away.
        assert await service.submit(_job()) == 1

    asyncio.run(scenario())


def test_busy_tracking_is_per_chat(settings: Settings) -> None:
    service = CompressionService(None, settings, CPU)  # type: ignore[arg-type]

    async def scenario() -> None:
        await service.submit(_job(chat_id=1))
        await service.submit(_job(chat_id=2))
        assert service.is_busy(1)
        assert service.is_busy(2)
        assert not service.is_busy(3)
        # Queue position accounts for the other waiting job.
        assert await service.submit(_job(chat_id=1)) == 3

    asyncio.run(scenario())
