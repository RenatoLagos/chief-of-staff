from __future__ import annotations

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from chief_of_staff.domain.models.base import EntityId
from chief_of_staff.domain.models.event import Event, EventStatus, EventType
from chief_of_staff.infra.database.orm import EventRow


class PostgresEventStore:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def append(self, event: Event) -> Event:
        row = EventRow(
            id=event.id,
            created_at=event.created_at,
            source=event.source,
            source_message_id=event.source_message_id,
            event_type=event.event_type.value,
            raw_payload_json=event.raw_payload,
            status=event.status.value,
        )
        self._session.add(row)
        await self._session.flush()
        return event

    async def get_by_id(self, event_id: EntityId) -> Event | None:
        stmt = select(EventRow).where(EventRow.id == event_id)
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        if row is None:
            return None
        return self._to_domain(row)

    async def update_status(self, event_id: EntityId, status: EventStatus) -> None:
        stmt = update(EventRow).where(EventRow.id == event_id).values(status=status.value)
        await self._session.execute(stmt)

    @staticmethod
    def _to_domain(row: EventRow) -> Event:
        return Event(
            id=row.id,
            created_at=row.created_at,
            source=row.source,
            source_message_id=row.source_message_id,
            event_type=EventType(row.event_type),
            raw_payload=row.raw_payload_json,
            status=EventStatus(row.status),
        )
