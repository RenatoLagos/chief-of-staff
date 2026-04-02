from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum

from chief_of_staff.domain.models.base import EntityId, new_id


class NoteType(StrEnum):
    TASK = "task"
    IDEA = "idea"
    PROJECT = "project"
    EXPENSE = "expense"
    WORKOUT = "workout"
    JOURNAL = "journal"
    REMINDER = "reminder"
    REFERENCE = "reference"
    UNCATEGORIZED = "uncategorized"


class NoteStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"
    DELETED = "deleted"


@dataclass
class Note:
    title: str
    body: str
    note_type: NoteType
    id: EntityId = field(default_factory=new_id)
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    source_message_id: EntityId | None = None
    status: NoteStatus = NoteStatus.ACTIVE
