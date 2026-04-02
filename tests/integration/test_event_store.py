"""Integration tests for PostgresEventStore.

These tests require a running PostgreSQL instance.
Set TEST_DATABASE_URL env var or use the default chief_of_staff_test database.
"""
from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from chief_of_staff.domain.models.event import Event, EventStatus, EventType
from chief_of_staff.infra.database.repositories.event_store import PostgresEventStore


@pytest.fixture
def store(session: AsyncSession) -> PostgresEventStore:
    return PostgresEventStore(session)


@pytest.mark.integration
async def test_append_and_get_by_id(store: PostgresEventStore, session: AsyncSession) -> None:
    event = Event(
        source="test",
        source_message_id="t1",
        event_type=EventType.TEXT_MESSAGE,
        raw_payload={"text": "hello"},
    )
    await store.append(event)
    await session.flush()

    found = await store.get_by_id(event.id)
    assert found is not None
    assert found.id == event.id
    assert found.source == "test"
    assert found.event_type == EventType.TEXT_MESSAGE
    assert found.raw_payload == {"text": "hello"}


@pytest.mark.integration
async def test_update_status(store: PostgresEventStore, session: AsyncSession) -> None:
    event = Event(
        source="test",
        source_message_id="t2",
        event_type=EventType.VOICE_MESSAGE,
        raw_payload={},
    )
    await store.append(event)
    await session.flush()

    await store.update_status(event.id, EventStatus.PROCESSED)
    await session.flush()

    found = await store.get_by_id(event.id)
    assert found is not None
    assert found.status == EventStatus.PROCESSED


@pytest.mark.integration
async def test_get_nonexistent_returns_none(store: PostgresEventStore) -> None:
    from chief_of_staff.domain.models.base import new_id

    found = await store.get_by_id(new_id())
    assert found is None
