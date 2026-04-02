from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel

from chief_of_staff.infra.database.repositories.unit_of_work import SQLAlchemyUnitOfWork

router = APIRouter(prefix="/api/notes", tags=["notes"])


class NoteOut(BaseModel):
    id: UUID
    title: str
    body: str
    note_type: str
    status: str
    created_at: datetime
    updated_at: datetime


class NotesListOut(BaseModel):
    notes: list[NoteOut]
    total: int


class StatsOut(BaseModel):
    total: int
    by_type: dict[str, int]


@router.get("", response_model=NotesListOut)
async def list_notes(
    request: Request,
    note_type: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> NotesListOut:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        if note_type:
            from chief_of_staff.domain.models.note import NoteType
            notes = await uow.notes.get_by_type(NoteType(note_type), limit=limit)
        else:
            notes = await uow.notes.get_recent(limit=limit)

    return NotesListOut(
        notes=[
            NoteOut(
                id=n.id,
                title=n.title,
                body=n.body,
                note_type=n.note_type.value,
                status=n.status.value,
                created_at=n.created_at,
                updated_at=n.updated_at,
            )
            for n in notes
        ],
        total=len(notes),
    )


@router.get("/stats", response_model=StatsOut)
async def get_stats(request: Request) -> StatsOut:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        all_notes = await uow.notes.get_recent(limit=1000)

    by_type: dict[str, int] = {}
    for n in all_notes:
        t = n.note_type.value
        by_type[t] = by_type.get(t, 0) + 1

    return StatsOut(total=len(all_notes), by_type=by_type)


@router.patch("/{note_id}/archive")
async def archive_note(request: Request, note_id: UUID) -> dict:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        from sqlalchemy import update
        from chief_of_staff.infra.database.orm import NoteRow
        await uow._session.execute(
            update(NoteRow).where(NoteRow.id == note_id).values(status="archived")
        )
        await uow.commit()
    return {"status": "archived", "id": str(note_id)}


@router.patch("/{note_id}/restore")
async def restore_note(request: Request, note_id: UUID) -> dict:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        from sqlalchemy import update
        from chief_of_staff.infra.database.orm import NoteRow
        await uow._session.execute(
            update(NoteRow).where(NoteRow.id == note_id).values(status="active")
        )
        await uow.commit()
    return {"status": "active", "id": str(note_id)}


@router.delete("/{note_id}")
async def delete_note(request: Request, note_id: UUID) -> dict:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        from sqlalchemy import update
        from chief_of_staff.infra.database.orm import NoteRow
        await uow._session.execute(
            update(NoteRow).where(NoteRow.id == note_id).values(status="deleted")
        )
        await uow.commit()
    return {"status": "deleted", "id": str(note_id)}
