from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum

from chief_of_staff.domain.models.base import EntityId, new_id


class MessageKind(StrEnum):
    TEXT = "text"
    VOICE = "voice"
    AUDIO = "audio"
    PHOTO = "photo"
    DOCUMENT = "document"


class Channel(StrEnum):
    TELEGRAM = "telegram"
    API = "api"


@dataclass
class Message:
    event_id: EntityId
    channel: Channel
    message_kind: MessageKind
    id: EntityId = field(default_factory=new_id)
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    user_text: str | None = None
    transcript_text: str | None = None
    detected_language: str | None = None
