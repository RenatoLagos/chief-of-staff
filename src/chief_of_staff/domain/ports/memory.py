from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from chief_of_staff.domain.models.base import EntityId


@dataclass(frozen=True)
class MemoryMatch:
    note_id: EntityId
    title: str
    body: str
    note_type: str
    similarity: float
    created_at: str


class MemoryStore(Protocol):
    async def store_embedding(
        self, object_type: str, object_id: EntityId, embedding: list[float], model: str
    ) -> None: ...

    async def search(
        self, query_embedding: list[float], limit: int = 5
    ) -> list[MemoryMatch]: ...
