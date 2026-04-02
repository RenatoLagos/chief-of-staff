from __future__ import annotations

import asyncio
from pathlib import Path

from chief_of_staff.domain.models.base import EntityId


class LocalAudioStore:
    def __init__(self, base_path: Path) -> None:
        self._base_path = base_path

    async def save(self, event_id: EntityId, data: bytes, extension: str) -> Path:
        from datetime import UTC, datetime

        now = datetime.now(UTC)
        directory = self._base_path / f"{now:%Y}" / f"{now:%m}" / f"{now:%d}"
        await asyncio.to_thread(directory.mkdir, parents=True, exist_ok=True)

        file_path = directory / f"{event_id}{extension}"
        await asyncio.to_thread(file_path.write_bytes, data)
        return file_path

    async def get_path(self, event_id: EntityId, extension: str) -> Path | None:
        pattern = f"**/{event_id}{extension}"
        matches = await asyncio.to_thread(lambda: list(self._base_path.glob(pattern)))
        return matches[0] if matches else None
