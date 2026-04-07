from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel
from sqlalchemy import delete as sa_delete, select, update

from chief_of_staff.domain.models.base import new_id
from chief_of_staff.infra.database.orm import NoteRow, TaskRow
from chief_of_staff.infra.database.repositories.unit_of_work import SQLAlchemyUnitOfWork

router = APIRouter(prefix="/api/tasks", tags=["tasks"])


class TaskIn(BaseModel):
    title: str
    domain: str = "personal"
    priority: str = "normal"
    due_at: datetime | None = None


class TaskOut(BaseModel):
    id: UUID
    note_id: UUID
    title: str
    due_at: datetime | None
    priority: str
    is_reminder: bool
    completed_at: datetime | None
    domain: str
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
            completed_at=r.completed_at, domain=r.domain, status=r.status,
            created_at=r.created_at,
        )
        for r in rows
    ]


@router.post("", response_model=TaskOut)
async def create_task(request: Request, payload: TaskIn) -> TaskOut:
    """Create a to-do item. Auto-creates a backing NoteRow."""
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    note_id = new_id()
    task_id = new_id()
    now = datetime.now(UTC)
    async with uow:
        uow._session.add(NoteRow(
            id=note_id,
            title=payload.title,
            body="",
            note_type="task",
            status="active",
        ))
        await uow._session.flush()
        uow._session.add(TaskRow(
            id=task_id,
            note_id=note_id,
            title=payload.title,
            domain=payload.domain,
            priority=payload.priority,
            due_at=payload.due_at,
        ))
        await uow.commit()
    return TaskOut(
        id=task_id, note_id=note_id, title=payload.title, due_at=payload.due_at,
        priority=payload.priority, is_reminder=False, completed_at=None,
        domain=payload.domain, status="pending", created_at=now,
    )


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


@router.delete("/{task_id}")
async def delete_task(request: Request, task_id: UUID) -> dict:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        task = (await uow._session.execute(
            select(TaskRow).where(TaskRow.id == task_id)
        )).scalar_one_or_none()
        if not task:
            return {"error": "not found"}
        await uow._session.execute(
            sa_delete(TaskRow).where(TaskRow.id == task_id)
        )
        await uow._session.execute(
            update(NoteRow).where(NoteRow.id == task.note_id).values(status="deleted")
        )
        await uow.commit()
    return {"status": "deleted", "id": str(task_id)}
