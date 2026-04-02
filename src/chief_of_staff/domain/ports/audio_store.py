from __future__ import annotations

from pathlib import Path
from typing import Protocol

from chief_of_staff.domain.models.base import EntityId


class AudioStore(Protocol):
    async def save(self, event_id: EntityId, data: bytes, extension: str) -> Path: ...

    async def get_path(self, event_id: EntityId, extension: str) -> Path | None: ...
