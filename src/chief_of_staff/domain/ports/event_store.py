from __future__ import annotations

from typing import Protocol

from chief_of_staff.domain.models.base import EntityId
from chief_of_staff.domain.models.event import Event, EventStatus


class EventStore(Protocol):
    async def append(self, event: Event) -> Event: ...

    async def get_by_id(self, event_id: EntityId) -> Event | None: ...

    async def update_status(self, event_id: EntityId, status: EventStatus) -> None: ...
