"""Buffer de logs MongoDB (CDC §9.4, ADR-008)."""

from typing import Any

import pytest

from app.core import logging as event_logging
from app.core.logging import EventLogger
from app.models.schemas import LogLevel, LogSource


class FakeLogEntry:
    """Remplace LogEntry pour tester le vidage sans MongoDB."""

    written: list[dict[str, Any]] = []
    fail = False

    def __init__(self, **fields: Any) -> None:
        self.fields = fields

    @classmethod
    async def insert_many(cls, entries: list["FakeLogEntry"]) -> None:
        if cls.fail:
            raise ConnectionError("MongoDB injoignable")
        cls.written.extend(entry.fields for entry in entries)


@pytest.fixture
def fake_entry(monkeypatch: pytest.MonkeyPatch) -> type[FakeLogEntry]:
    FakeLogEntry.written = []
    FakeLogEntry.fail = False
    monkeypatch.setattr(event_logging, "LogEntry", FakeLogEntry)
    return FakeLogEntry


def test_levels_below_log_level_are_ignored() -> None:
    logger = EventLogger()
    logger.emit("debug_event", level=LogLevel.DEBUG)
    logger.emit("info_event")
    assert [e["event"] for e in logger.pending] == ["info_event"]


def test_buffer_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(event_logging, "MAX_PENDING_EVENTS", 3)
    logger = EventLogger()
    for i in range(5):
        logger.emit(f"event_{i}")
    assert [e["event"] for e in logger.pending] == ["event_2", "event_3", "event_4"]
    assert logger.dropped == 2


async def test_flush_writes_in_one_batch(fake_entry: type[FakeLogEntry]) -> None:
    logger = EventLogger()
    logger.emit("a", message_id="wamid.1")
    logger.emit("b", source=LogSource.WORKER)
    assert await logger.flush() == 2
    assert [e["event"] for e in fake_entry.written] == ["a", "b"]
    assert fake_entry.written[1]["source"] == LogSource.WORKER
    assert logger.pending == []


async def test_failed_flush_keeps_events_for_next_attempt(fake_entry: type[FakeLogEntry]) -> None:
    logger = EventLogger()
    logger.emit("a")
    fake_entry.fail = True
    assert await logger.flush() == 0
    assert [e["event"] for e in logger.pending] == ["a"]

    fake_entry.fail = False
    assert await logger.flush() == 1


async def test_stop_flushes_remaining_events(fake_entry: type[FakeLogEntry]) -> None:
    logger = EventLogger()
    logger.start(LogSource.WEBHOOK)
    logger.emit("last_event")
    await logger.stop()
    assert [e["event"] for e in fake_entry.written] == ["last_event"]
