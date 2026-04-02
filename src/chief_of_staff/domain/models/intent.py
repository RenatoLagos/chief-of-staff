from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class Action(StrEnum):
    STORE = "store"
    QUERY = "query"
    CHAT = "chat"


class Category(StrEnum):
    TASK = "task"
    IDEA = "idea"
    PROJECT = "project"
    EXPENSE = "expense"
    WORKOUT = "workout"
    JOURNAL = "journal"
    REMINDER = "reminder"
    REFERENCE = "reference"
    UNCATEGORIZED = "uncategorized"


@dataclass(frozen=True)
class Intent:
    action: Action
    category: Category
    confidence: float
    reasoning: str
