from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel
from sqlalchemy import func, select, update

from chief_of_staff.domain.models.base import new_id
from chief_of_staff.infra.database.orm import (
    ExpenseRow,
    NoteRow,
    ProjectMetricConfigRow,
    ProjectMetricSnapshotRow,
    ProjectRow,
    TaskRow,
)
from chief_of_staff.infra.database.repositories.unit_of_work import SQLAlchemyUnitOfWork

router = APIRouter(prefix="/api/projects", tags=["projects"])


# --- Schemas ---

class ProjectOut(BaseModel):
    id: UUID
    note_id: UUID
    project_name: str
    project_status: str
    summary: str | None
    idea_note_id: UUID | None
    created_at: datetime
    task_count: int
    expense_total: float


class MetricConfigOut(BaseModel):
    id: UUID
    metric_name: str
    metric_type: str
    target_value: float | None
    unit: str | None
    latest_value: float | None


class SnapshotOut(BaseModel):
    id: UUID
    value: float
    recorded_at: datetime
    source: str


class ProjectDetail(BaseModel):
    project: ProjectOut
    metrics: list[MetricConfigOut]


class MetricConfigIn(BaseModel):
    metric_name: str
    metric_type: str = "count"
    target_value: float | None = None
    unit: str | None = None


class SnapshotIn(BaseModel):
    value: float
    source: str = "manual"


# --- Projects list ---

@router.get("", response_model=list[ProjectOut])
async def list_projects(request: Request) -> list[ProjectOut]:
    sf = request.app.state.session_factory
    uow = SQLAlchemyUnitOfWork(sf)
    async with uow:
        projects = (await uow._session.execute(
            select(ProjectRow).where(ProjectRow.project_status != "deleted").order_by(ProjectRow.created_at.desc()).limit(50)
        )).scalars().all()

        result = []
        for p in projects:
            # Task count
            tc = (await uow._session.execute(
                select(func.count(TaskRow.id)).where(TaskRow.domain == "main_project", TaskRow.status == "pending")
            )).scalar() or 0

            # Expense total linked to this project
            et = (await uow._session.execute(
                select(func.sum(ExpenseRow.amount)).where(ExpenseRow.project_id == p.id)
            )).scalar() or 0

            result.append(ProjectOut(
                id=p.id, note_id=p.note_id, project_name=p.project_name,
                project_status=p.project_status, summary=p.summary,
                idea_note_id=p.idea_note_id, created_at=p.created_at,
                task_count=tc, expense_total=float(et),
            ))

    return result


# --- Archived projects (MUST be before /{project_id} routes) ---

@router.get("/archived/list", response_model=list[ProjectOut])
async def list_archived(request: Request) -> list[ProjectOut]:
    sf = request.app.state.session_factory
    uow = SQLAlchemyUnitOfWork(sf)
    async with uow:
        projects = (await uow._session.execute(
            select(ProjectRow).where(ProjectRow.project_status == "archived")
            .order_by(ProjectRow.created_at.desc()).limit(50)
        )).scalars().all()
    return [
        ProjectOut(
            id=p.id, note_id=p.note_id, project_name=p.project_name,
            project_status=p.project_status, summary=p.summary,
            idea_note_id=p.idea_note_id, created_at=p.created_at,
            task_count=0, expense_total=0,
        )
        for p in projects
    ]


# --- Project detail with metrics ---

@router.get("/{project_id}", response_model=ProjectDetail)
async def get_project(request: Request, project_id: UUID) -> ProjectDetail:
    sf = request.app.state.session_factory
    uow = SQLAlchemyUnitOfWork(sf)
    async with uow:
        p = (await uow._session.execute(
            select(ProjectRow).where(ProjectRow.id == project_id)
        )).scalar_one_or_none()
        if not p:
            return ProjectDetail(
                project=ProjectOut(id=project_id, note_id=project_id, project_name="Not found",
                    project_status="unknown", summary=None, idea_note_id=None,
                    created_at=datetime.now(UTC), task_count=0, expense_total=0),
                metrics=[],
            )

        # Metrics
        configs = (await uow._session.execute(
            select(ProjectMetricConfigRow).where(ProjectMetricConfigRow.project_id == project_id)
        )).scalars().all()

        metrics = []
        for c in configs:
            latest = (await uow._session.execute(
                select(ProjectMetricSnapshotRow.value)
                .where(ProjectMetricSnapshotRow.config_id == c.id)
                .order_by(ProjectMetricSnapshotRow.recorded_at.desc())
                .limit(1)
            )).scalar_one_or_none()

            metrics.append(MetricConfigOut(
                id=c.id, metric_name=c.metric_name, metric_type=c.metric_type,
                target_value=float(c.target_value) if c.target_value else None,
                unit=c.unit, latest_value=float(latest) if latest else None,
            ))

        et = (await uow._session.execute(
            select(func.sum(ExpenseRow.amount)).where(ExpenseRow.project_id == project_id)
        )).scalar() or 0

    return ProjectDetail(
        project=ProjectOut(
            id=p.id, note_id=p.note_id, project_name=p.project_name,
            project_status=p.project_status, summary=p.summary,
            idea_note_id=p.idea_note_id, created_at=p.created_at,
            task_count=0, expense_total=float(et),
        ),
        metrics=metrics,
    )


# --- Promote idea to project ---

@router.post("/promote/{idea_note_id}")
async def promote_idea(request: Request, idea_note_id: UUID) -> dict:
    sf = request.app.state.session_factory
    uow = SQLAlchemyUnitOfWork(sf)
    async with uow:
        note = (await uow._session.execute(
            select(NoteRow).where(NoteRow.id == idea_note_id)
        )).scalar_one_or_none()
        if not note:
            return {"error": "Note not found"}

        project_id = new_id()
        uow._session.add(ProjectRow(
            id=project_id,
            note_id=idea_note_id,
            project_name=note.title[:200],
            project_status="active",
            summary=note.body[:500] if note.body != note.title else None,
            idea_note_id=idea_note_id,
        ))
        await uow.commit()

    return {"project_id": str(project_id), "project_name": note.title}


# --- Metrics CRUD ---

@router.post("/{project_id}/metrics", response_model=MetricConfigOut)
async def add_metric(request: Request, project_id: UUID, metric: MetricConfigIn) -> MetricConfigOut:
    metric_id = new_id()
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        uow._session.add(ProjectMetricConfigRow(
            id=metric_id, project_id=project_id,
            metric_name=metric.metric_name, metric_type=metric.metric_type,
            target_value=Decimal(str(metric.target_value)) if metric.target_value else None,
            unit=metric.unit,
        ))
        await uow.commit()
    return MetricConfigOut(
        id=metric_id, metric_name=metric.metric_name, metric_type=metric.metric_type,
        target_value=metric.target_value, unit=metric.unit, latest_value=None,
    )


@router.post("/{project_id}/metrics/{config_id}/snapshot")
async def add_snapshot(request: Request, project_id: UUID, config_id: UUID, snap: SnapshotIn) -> dict:
    snap_id = new_id()
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        uow._session.add(ProjectMetricSnapshotRow(
            id=snap_id, config_id=config_id,
            value=Decimal(str(snap.value)), source=snap.source,
        ))
        await uow.commit()
    return {"snapshot_id": str(snap_id), "value": snap.value}


@router.get("/{project_id}/metrics/{config_id}/history", response_model=list[SnapshotOut])
async def metric_history(request: Request, project_id: UUID, config_id: UUID, limit: int = 30) -> list[SnapshotOut]:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        rows = (await uow._session.execute(
            select(ProjectMetricSnapshotRow)
            .where(ProjectMetricSnapshotRow.config_id == config_id)
            .order_by(ProjectMetricSnapshotRow.recorded_at.desc())
            .limit(limit)
        )).scalars().all()
    return [
        SnapshotOut(id=r.id, value=float(r.value), recorded_at=r.recorded_at, source=r.source)
        for r in rows
    ]


# --- Update project status ---

@router.patch("/{project_id}/status")
async def update_status(request: Request, project_id: UUID, status: str) -> dict:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        await uow._session.execute(
            update(ProjectRow).where(ProjectRow.id == project_id).values(project_status=status)
        )
        await uow.commit()
    return {"status": status}


# --- Project features/notes ---

@router.get("/{project_id}/features")
async def get_project_features(request: Request, project_id: UUID) -> list[dict]:
    """Get notes linked to a project (via note_id or source_message_id)."""
    sf = request.app.state.session_factory
    uow = SQLAlchemyUnitOfWork(sf)
    async with uow:
        # Get the project's note_id
        project = (await uow._session.execute(
            select(ProjectRow).where(ProjectRow.id == project_id)
        )).scalar_one_or_none()
        if not project:
            return []

        # Find notes that reference this project's note_id (active + done, exclude archived/deleted)
        from sqlalchemy import or_
        notes = (await uow._session.execute(
            select(NoteRow).where(
                or_(
                    NoteRow.source_message_id == project.note_id,
                    NoteRow.id == project.note_id,
                ),
                NoteRow.status.in_(["active", "done"]),
            ).order_by(NoteRow.created_at.desc()).limit(100)
        )).scalars().all()

    return [
        {
            "id": str(n.id),
            "title": n.title,
            "body": n.body[:300],
            "note_type": n.note_type,
            "status": n.status,
            "created_at": n.created_at.isoformat(),
        }
        for n in notes
    ]


@router.patch("/features/{note_id}/toggle-done")
async def toggle_feature_done(request: Request, note_id: UUID) -> dict:
    """Toggle a feature note between active and done."""
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        row = (await uow._session.execute(
            select(NoteRow).where(NoteRow.id == note_id)
        )).scalar_one_or_none()
        if not row:
            return {"error": "Note not found"}

        new_status = "active" if row.status == "done" else "done"
        await uow._session.execute(
            update(NoteRow).where(NoteRow.id == note_id).values(status=new_status)
        )
        await uow.commit()
    return {"id": str(note_id), "status": new_status}


@router.delete("/features/{note_id}")
async def delete_feature(request: Request, note_id: UUID) -> dict:
    """Soft-delete a feature note."""
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        await uow._session.execute(
            update(NoteRow).where(NoteRow.id == note_id).values(status="deleted")
        )
        await uow.commit()
    return {"id": str(note_id), "status": "deleted"}


@router.post("/{project_id}/features")
async def add_feature_to_project(request: Request, project_id: UUID, title: str, body: str = "") -> dict:
    """Add a feature/note linked to a project."""
    sf = request.app.state.session_factory
    uow = SQLAlchemyUnitOfWork(sf)
    async with uow:
        project = (await uow._session.execute(
            select(ProjectRow).where(ProjectRow.id == project_id)
        )).scalar_one_or_none()
        if not project:
            return {"error": "Project not found"}

        note_id = new_id()
        uow._session.add(NoteRow(
            id=note_id,
            title=title,
            body=body or title,
            note_type="reference",
            status="active",
            source_message_id=project.note_id,
        ))
        await uow.commit()
    return {"note_id": str(note_id), "title": title}
