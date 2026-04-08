from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import structlog

from chief_of_staff.domain.models.base import EntityId, new_id
from chief_of_staff.domain.models.intent import Category, Intent
from chief_of_staff.domain.models.note import Note

logger = structlog.get_logger()


class SpecialistService:
    """Routes extracted data to the appropriate specialist table."""

    def __init__(self, uow: Any) -> None:
        self._uow = uow

    async def process(self, note: Note, intent: Intent) -> dict[str, Any]:
        """Process extracted data and persist to specialist table. Returns metadata for orchestrator."""
        extracted = intent.extracted
        if not extracted:
            return {}

        handler = _HANDLERS.get(intent.category)
        if handler is None:
            return {}

        try:
            async with self._uow:
                result = await handler(self._uow, note, extracted)
                await self._uow.commit()
            logger.info("specialist_processed", category=intent.category, note_id=str(note.id))
            return result
        except Exception:
            logger.exception("specialist_failed", category=intent.category)
            return {}


async def _handle_task(uow: Any, note: Note, extracted: dict) -> dict:
    from chief_of_staff.infra.database.orm import TaskRow

    due_at = None
    if extracted.get("due_date"):
        try:
            due_at = datetime.fromisoformat(extracted["due_date"]).replace(tzinfo=UTC)
        except (ValueError, TypeError):
            pass

    row = TaskRow(
        id=new_id(),
        note_id=note.id,
        title=extracted.get("title", note.title),
        due_at=due_at,
        priority=extracted.get("priority", "normal"),
        is_reminder=note.note_type.value == "reminder",
        status="pending",
    )
    uow._session.add(row)
    await uow._session.flush()

    return {"task_id": str(row.id), "due_at": str(due_at) if due_at else None, "priority": row.priority}


async def _handle_reminder(uow: Any, note: Note, extracted: dict) -> dict:
    from chief_of_staff.infra.database.orm import TaskRow

    remind_at = None
    if extracted.get("remind_date"):
        try:
            remind_at = datetime.fromisoformat(extracted["remind_date"]).replace(tzinfo=UTC)
        except (ValueError, TypeError):
            pass

    row = TaskRow(
        id=new_id(),
        note_id=note.id,
        title=extracted.get("title", note.title),
        due_at=remind_at,
        priority="normal",
        is_reminder=True,
        status="pending",
    )
    uow._session.add(row)
    await uow._session.flush()

    return {"task_id": str(row.id), "remind_at": str(remind_at) if remind_at else None}


async def _handle_expense(uow: Any, note: Note, extracted: dict) -> dict:
    from chief_of_staff.infra.database.orm import ExpenseRow

    amount = Decimal(str(extracted.get("amount", 0)))
    row = ExpenseRow(
        id=new_id(),
        note_id=note.id,
        amount=amount,
        currency=extracted.get("currency", "USD"),
        expense_category=extracted.get("expense_category", "other"),
        description=extracted.get("description", note.title),
    )
    uow._session.add(row)
    await uow._session.flush()

    return {"expense_id": str(row.id), "amount": float(amount), "currency": row.currency, "expense_category": row.expense_category}


async def _handle_workout(uow: Any, note: Note, extracted: dict) -> dict:
    from chief_of_staff.infra.database.orm import ExerciseSetRow, WorkoutRow
    from chief_of_staff.domain.services.workout_parser import parse_workout_text

    workout_id = new_id()
    row = WorkoutRow(
        id=workout_id,
        note_id=note.id,
        activity=extracted.get("activity", "exercise"),
        duration_minutes=extracted.get("duration_minutes"),
        distance_km=Decimal(str(extracted["distance_km"])) if extracted.get("distance_km") else None,
        details=extracted.get("details"),
    )
    uow._session.add(row)
    await uow._session.flush()

    # Auto-parse exercise sets from details text
    details = extracted.get("details") or ""
    parsed_sets = parse_workout_text(details)
    for ps in parsed_sets:
        uow._session.add(ExerciseSetRow(
            id=new_id(),
            workout_id=workout_id,
            exercise_name=ps.exercise_name,
            set_number=ps.set_number,
            reps=ps.reps,
            weight_kg=ps.weight_kg,
            set_type=ps.set_type,
            notes=ps.notes,
        ))
    if parsed_sets:
        await uow._session.flush()

    return {
        "workout_id": str(workout_id),
        "activity": row.activity,
        "duration": row.duration_minutes,
        "exercises_parsed": len(set(ps.exercise_name for ps in parsed_sets)),
        "sets_parsed": len(parsed_sets),
    }


async def _handle_project(uow: Any, note: Note, extracted: dict) -> dict:
    from chief_of_staff.infra.database.orm import ProjectRow

    row = ProjectRow(
        id=new_id(),
        note_id=note.id,
        project_name=extracted.get("project_name", note.title),
        project_status=extracted.get("status", "active"),
        summary=extracted.get("update"),
    )
    uow._session.add(row)
    await uow._session.flush()

    return {"project_id": str(row.id), "project_name": row.project_name, "status": row.project_status}


_HANDLERS = {
    Category.TASK: _handle_task,
    Category.REMINDER: _handle_reminder,
    Category.EXPENSE: _handle_expense,
    Category.WORKOUT: _handle_workout,
    Category.PROJECT: _handle_project,
}
