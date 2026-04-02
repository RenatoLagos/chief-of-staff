from __future__ import annotations

import structlog

from chief_of_staff.domain.models.base import new_id
from chief_of_staff.domain.models.event import Event, EventType
from chief_of_staff.domain.models.message import Channel, Message, MessageKind
from chief_of_staff.domain.ports.audio_store import AudioStore
from chief_of_staff.domain.ports.unit_of_work import UnitOfWork

logger = structlog.get_logger()


class IngestService:
    def __init__(self, uow: UnitOfWork, audio_store: AudioStore) -> None:
        self._uow = uow
        self._audio = audio_store

    async def ingest_text(
        self,
        *,
        source: str,
        source_message_id: str,
        text: str,
        channel: Channel,
        raw_payload: dict,
    ) -> Event:
        async with self._uow:
            event = Event(
                source=source,
                source_message_id=source_message_id,
                event_type=EventType.TEXT_MESSAGE,
                raw_payload=raw_payload,
            )
            await self._uow.events.append(event)

            message = Message(
                id=new_id(),
                event_id=event.id,
                channel=channel,
                message_kind=MessageKind.TEXT,
                user_text=text,
            )
            await self._uow.messages.save(message)
            await self._uow.commit()

        logger.info("text_ingested", event_id=str(event.id), source=source)
        return event

    async def ingest_voice(
        self,
        *,
        source: str,
        source_message_id: str,
        audio_data: bytes,
        channel: Channel,
        raw_payload: dict,
        extension: str = ".oga",
    ) -> Event:
        async with self._uow:
            event = Event(
                source=source,
                source_message_id=source_message_id,
                event_type=EventType.VOICE_MESSAGE,
                raw_payload=raw_payload,
            )
            await self._uow.events.append(event)

            audio_path = await self._audio.save(event.id, audio_data, extension)

            message = Message(
                id=new_id(),
                event_id=event.id,
                channel=channel,
                message_kind=MessageKind.VOICE,
            )
            await self._uow.messages.save(message)
            await self._uow.commit()

        logger.info(
            "voice_ingested",
            event_id=str(event.id),
            source=source,
            audio_path=str(audio_path),
        )
        return event
