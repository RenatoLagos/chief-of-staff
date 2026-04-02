from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from chief_of_staff.domain.models.base import EntityId, new_id


class EventType(StrEnum):
    TEXT_MESSAGE = "text_message"
    VOICE_MESSAGE = "voice_message"
    COMMAND = "command"
    AUDIO_FILE = "audio_file"


class EventStatus(StrEnum):
    RECEIVED = "received"
    PROCESSING = "processing"
    PROCESSED = "processed"
    FAILED = "failed"


@dataclass
class Event:
    source: str
    event_type: EventType
    raw_payload: dict[str, Any]
    id: EntityId = field(default_factory=new_id)
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    source_message_id: str | None = None
    status: EventStatus = EventStatus.RECEIVED
