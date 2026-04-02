from __future__ import annotations

from typing import Protocol

from chief_of_staff.domain.models.base import EntityId
from chief_of_staff.domain.models.message import Message


class MessageRepository(Protocol):
    async def save(self, message: Message) -> Message: ...

    async def get_by_event_id(self, event_id: EntityId) -> Message | None: ...

    async def update_transcript(
        self, event_id: EntityId, transcript: str, language: str
    ) -> None: ...
