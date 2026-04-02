from __future__ import annotations

from pathlib import Path
from typing import Self
from unittest.mock import AsyncMock

import pytest

from chief_of_staff.domain.models.base import EntityId
from chief_of_staff.domain.models.event import Event, EventStatus, EventType
from chief_of_staff.domain.models.message import Channel, Message, MessageKind
from chief_of_staff.domain.services.ingest import IngestService


class FakeEventStore:
    def __init__(self) -> None:
        self.events: list[Event] = []

    async def append(self, event: Event) -> Event:
        self.events.append(event)
        return event

    async def get_by_id(self, event_id: EntityId) -> Event | None:
        return next((e for e in self.events if e.id == event_id), None)

    async def update_status(self, event_id: EntityId, status: EventStatus) -> None:
        pass


class FakeMessageRepo:
    def __init__(self) -> None:
        self.messages: list[Message] = []

    async def save(self, message: Message) -> Message:
        self.messages.append(message)
        return message

    async def get_by_event_id(self, event_id: EntityId) -> Message | None:
        return next((m for m in self.messages if m.event_id == event_id), None)


class FakeUnitOfWork:
    def __init__(self) -> None:
        self.events = FakeEventStore()
        self.messages = FakeMessageRepo()
        self.committed = False

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *args) -> None:
        pass

    async def commit(self) -> None:
        self.committed = True

    async def rollback(self) -> None:
        pass


class FakeAudioStore:
    def __init__(self) -> None:
        self.saved: list[tuple[EntityId, bytes, str]] = []

    async def save(self, event_id: EntityId, data: bytes, extension: str) -> Path:
        self.saved.append((event_id, data, extension))
        return Path(f"/tmp/{event_id}{extension}")

    async def get_path(self, event_id: EntityId, extension: str) -> Path | None:
        return None


@pytest.fixture
def uow() -> FakeUnitOfWork:
    return FakeUnitOfWork()


@pytest.fixture
def audio_store() -> FakeAudioStore:
    return FakeAudioStore()


@pytest.fixture
def service(uow: FakeUnitOfWork, audio_store: FakeAudioStore) -> IngestService:
    return IngestService(uow=uow, audio_store=audio_store)


async def test_ingest_text_creates_event_and_message(
    service: IngestService, uow: FakeUnitOfWork
) -> None:
    event = await service.ingest_text(
        source="telegram",
        source_message_id="123",
        text="Test idea",
        channel=Channel.TELEGRAM,
        raw_payload={"text": "Test idea"},
    )

    assert event.event_type == EventType.TEXT_MESSAGE
    assert event.source == "telegram"
    assert len(uow.events.events) == 1
    assert len(uow.messages.messages) == 1
    assert uow.messages.messages[0].user_text == "Test idea"
    assert uow.messages.messages[0].message_kind == MessageKind.TEXT
    assert uow.committed


async def test_ingest_voice_stores_audio_and_creates_event(
    service: IngestService, uow: FakeUnitOfWork, audio_store: FakeAudioStore
) -> None:
    audio_data = b"fake-audio-content"
    event = await service.ingest_voice(
        source="telegram",
        source_message_id="456",
        audio_data=audio_data,
        channel=Channel.TELEGRAM,
        raw_payload={"voice": True},
    )

    assert event.event_type == EventType.VOICE_MESSAGE
    assert len(audio_store.saved) == 1
    assert audio_store.saved[0][1] == audio_data
    assert audio_store.saved[0][2] == ".oga"
    assert len(uow.messages.messages) == 1
    assert uow.messages.messages[0].message_kind == MessageKind.VOICE
    assert uow.committed


async def test_ingest_text_event_has_correct_status(service: IngestService) -> None:
    event = await service.ingest_text(
        source="api",
        source_message_id="789",
        text="via API",
        channel=Channel.API,
        raw_payload={},
    )
    assert event.status == EventStatus.RECEIVED
