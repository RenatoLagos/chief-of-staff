from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel
from sqlalchemy import select, update

from chief_of_staff.infra.database.orm import TaskRow
from chief_of_staff.infra.database.repositories.unit_of_work import SQLAlchemyUnitOfWork

router = APIRouter(prefix="/api/tasks", tags=["tasks"])


class TaskOut(BaseModel):
    id: UUID
    note_id: UUID
    title: str
    due_at: datetime | None
    priority: str
    is_reminder: bool
    completed_at: datetime | None
    status: str
    created_at: datetime


@router.get("", response_model=list[TaskOut])
async def list_tasks(request: Request, status: str = "pending") -> list[TaskOut]:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        stmt = (
            select(TaskRow)
            .where(TaskRow.status == status)
            .order_by(TaskRow.due_at.asc().nullslast(), TaskRow.created_at.desc())
            .limit(50)
        )
        rows = (await uow._session.execute(stmt)).scalars().all()

    return [
        TaskOut(
            id=r.id, note_id=r.note_id, title=r.title, due_at=r.due_at,
            priority=r.priority, is_reminder=r.is_reminder,
            completed_at=r.completed_at, status=r.status, created_at=r.created_at,
        )
        for r in rows
    ]


@router.patch("/{task_id}/complete")
async def complete_task(request: Request, task_id: UUID) -> dict:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        await uow._session.execute(
            update(TaskRow)
            .where(TaskRow.id == task_id)
            .values(status="completed", completed_at=datetime.now(UTC))
        )
        await uow.commit()
    return {"status": "completed", "id": str(task_id)}


@router.patch("/{task_id}/reopen")
async def reopen_task(request: Request, task_id: UUID) -> dict:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        await uow._session.execute(
            update(TaskRow)
            .where(TaskRow.id == task_id)
            .values(status="pending", completed_at=None)
        )
        await uow.commit()
    return {"status": "pending", "id": str(task_id)}
