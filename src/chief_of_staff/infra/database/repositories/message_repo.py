from __future__ import annotations

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from chief_of_staff.domain.models.base import EntityId
from chief_of_staff.domain.models.message import Channel, Message, MessageKind
from chief_of_staff.infra.database.orm import MessageRow


class PostgresMessageRepo:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def save(self, message: Message) -> Message:
        row = MessageRow(
            id=message.id,
            event_id=message.event_id,
            channel=message.channel.value,
            user_text=message.user_text,
            transcript_text=message.transcript_text,
            detected_language=message.detected_language,
            message_kind=message.message_kind.value,
            created_at=message.created_at,
        )
        self._session.add(row)
        await self._session.flush()
        return message

    async def get_by_event_id(self, event_id: EntityId) -> Message | None:
        stmt = select(MessageRow).where(MessageRow.event_id == event_id)
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        if row is None:
            return None
        return self._to_domain(row)

    async def update_transcript(
        self, event_id: EntityId, transcript: str, language: str
    ) -> None:
        stmt = (
            update(MessageRow)
            .where(MessageRow.event_id == event_id)
            .values(transcript_text=transcript, detected_language=language)
        )
        await self._session.execute(stmt)

    @staticmethod
    def _to_domain(row: MessageRow) -> Message:
        return Message(
            id=row.id,
            event_id=row.event_id,
            channel=Channel(row.channel),
            user_text=row.user_text,
            transcript_text=row.transcript_text,
            detected_language=row.detected_language,
            message_kind=MessageKind(row.message_kind),
            created_at=row.created_at,
        )
