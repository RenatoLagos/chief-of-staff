from __future__ import annotations

from typing import Protocol

from chief_of_staff.domain.models.base import EntityId
from chief_of_staff.domain.models.note import Note, NoteType


class NoteRepository(Protocol):
    async def save(self, note: Note) -> Note: ...

    async def get_by_id(self, note_id: EntityId) -> Note | None: ...

    async def get_recent(self, limit: int = 20) -> list[Note]: ...

    async def get_by_type(self, note_type: NoteType, limit: int = 20) -> list[Note]: ...
