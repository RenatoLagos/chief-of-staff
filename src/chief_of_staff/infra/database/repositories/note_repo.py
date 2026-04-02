from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from chief_of_staff.domain.models.base import EntityId
from chief_of_staff.domain.models.note import Note, NoteStatus, NoteType
from chief_of_staff.infra.database.orm import NoteRow


class PostgresNoteRepo:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def save(self, note: Note) -> Note:
        row = NoteRow(
            id=note.id,
            title=note.title,
            body=note.body,
            note_type=note.note_type.value,
            created_at=note.created_at,
            updated_at=note.updated_at,
            source_message_id=note.source_message_id,
            status=note.status.value,
        )
        self._session.add(row)
        await self._session.flush()
        return note

    async def get_by_id(self, note_id: EntityId) -> Note | None:
        stmt = select(NoteRow).where(NoteRow.id == note_id)
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        if row is None:
            return None
        return self._to_domain(row)

    async def get_recent(self, limit: int = 20) -> list[Note]:
        stmt = (
            select(NoteRow)
            .where(NoteRow.status == "active")
            .order_by(NoteRow.created_at.desc())
            .limit(limit)
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [self._to_domain(r) for r in rows]

    async def get_by_type(self, note_type: NoteType, limit: int = 20) -> list[Note]:
        stmt = (
            select(NoteRow)
            .where(NoteRow.note_type == note_type.value, NoteRow.status == "active")
            .order_by(NoteRow.created_at.desc())
            .limit(limit)
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [self._to_domain(r) for r in rows]

    @staticmethod
    def _to_domain(row: NoteRow) -> Note:
        return Note(
            id=row.id,
            title=row.title,
            body=row.body,
            note_type=NoteType(row.note_type),
            created_at=row.created_at,
            updated_at=row.updated_at,
            source_message_id=row.source_message_id,
            status=NoteStatus(row.status),
        )
