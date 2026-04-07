from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import aliased

from chief_of_staff.domain.models.base import new_id
from chief_of_staff.domain.services.idea_evaluator import IdeaEvaluatorService, persist_evaluation
from chief_of_staff.infra.database.orm import IdeaEvaluationRow, NoteRow
from chief_of_staff.infra.database.repositories.unit_of_work import SQLAlchemyUnitOfWork
from chief_of_staff.infra.llm.openai_chat import OpenAILLM
from chief_of_staff.infra.search.tavily import TavilySearch

router = APIRouter(prefix="/api/ideas", tags=["ideas"])


class IdeaIn(BaseModel):
    title: str
    body: str = ""


class IdeaOut(BaseModel):
    id: UUID
    title: str
    body: str
    status: str
    created_at: datetime
    verdict: str | None = None
    difficulty_score: int | None = None
    market_potential: str | None = None
    competition_level: str | None = None
    time_to_mvp: str | None = None


class EvaluationOut(BaseModel):
    id: UUID
    note_id: UUID
    idea_title: str
    idea_type: str
    difficulty_score: int | None
    market_potential: str | None
    estimated_revenue: str | None
    competition_level: str | None
    time_to_mvp: str | None
    target_audience: str | None
    strengths: list | None
    risks: list | None
    market_data: dict | None
    verdict: str
    full_analysis: str | None
    model_used: str | None
    created_at: datetime


@router.get("", response_model=list[IdeaOut])
async def list_ideas(request: Request) -> list[IdeaOut]:
    """List all idea notes with their latest evaluation verdict (if any)."""
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        notes = (await uow._session.execute(
            select(NoteRow)
            .where(NoteRow.note_type == "idea", NoteRow.status == "active")
            .order_by(NoteRow.created_at.desc())
            .limit(100)
        )).scalars().all()

        note_ids = [n.id for n in notes]
        evals = {}
        if note_ids:
            eval_rows = (await uow._session.execute(
                select(IdeaEvaluationRow)
                .where(IdeaEvaluationRow.note_id.in_(note_ids))
                .order_by(IdeaEvaluationRow.created_at.desc())
            )).scalars().all()
            for e in eval_rows:
                if e.note_id not in evals:
                    evals[e.note_id] = e

    return [
        IdeaOut(
            id=n.id, title=n.title, body=n.body, status=n.status,
            created_at=n.created_at,
            verdict=evals[n.id].verdict if n.id in evals else None,
            difficulty_score=evals[n.id].difficulty_score if n.id in evals else None,
            market_potential=evals[n.id].market_potential if n.id in evals else None,
            competition_level=evals[n.id].competition_level if n.id in evals else None,
            time_to_mvp=evals[n.id].time_to_mvp if n.id in evals else None,
        )
        for n in notes
    ]


@router.post("", response_model=IdeaOut)
async def create_idea(request: Request, payload: IdeaIn) -> IdeaOut:
    """Create a new idea note."""
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    note_id = new_id()
    async with uow:
        uow._session.add(NoteRow(
            id=note_id,
            title=payload.title,
            body=payload.body or payload.title,
            note_type="idea",
            status="active",
        ))
        await uow.commit()
    return IdeaOut(
        id=note_id, title=payload.title, body=payload.body,
        status="active", created_at=datetime.utcnow(),
    )


@router.delete("/{note_id}")
async def delete_idea(request: Request, note_id: UUID) -> dict:
    """Soft-delete an idea note."""
    from sqlalchemy import update
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        await uow._session.execute(
            update(NoteRow).where(NoteRow.id == note_id).values(status="deleted")
        )
        await uow.commit()
    return {"status": "deleted", "id": str(note_id)}


@router.post("/{note_id}/evaluate")
async def evaluate_idea(request: Request, note_id: UUID) -> dict:
    """Evaluate an idea note using web research + GPT-5.4."""
    sf = request.app.state.session_factory
    settings = request.app.state.settings

    # Get the note
    uow = SQLAlchemyUnitOfWork(sf)
    async with uow:
        note_row = (await uow._session.execute(
            select(NoteRow).where(NoteRow.id == note_id)
        )).scalar_one_or_none()

    if not note_row:
        return {"error": "Note not found"}

    if note_row.note_type != "idea":
        return {"error": "Note is not an idea"}

    # Setup evaluator with GPT-5.4 + Tavily
    evaluator_llm = OpenAILLM(
        api_key=settings.openai_api_key.get_secret_value(),
        model=settings.evaluator_model,
    )
    search = TavilySearch(api_key=settings.tavily_api_key.get_secret_value())
    evaluator = IdeaEvaluatorService(evaluator_llm=evaluator_llm, search=search)

    # Run evaluation
    idea_text = f"{note_row.title}\n{note_row.body}" if note_row.body != note_row.title else note_row.title
    evaluation = await evaluator.evaluate(idea_text)

    # Persist
    uow2 = SQLAlchemyUnitOfWork(sf)
    eval_id = await persist_evaluation(uow2, note_id, evaluation)

    return {
        "evaluation_id": str(eval_id),
        "verdict": evaluation.get("verdict"),
        "difficulty": evaluation.get("difficulty_score"),
        "market_potential": evaluation.get("market_potential"),
        "competition": evaluation.get("competition_level"),
        "summary": evaluation.get("verdict_reasoning", ""),
    }


@router.get("/{note_id}/evaluation", response_model=EvaluationOut | None)
async def get_evaluation(request: Request, note_id: UUID) -> EvaluationOut | None:
    """Get the evaluation for an idea note."""
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        row = (await uow._session.execute(
            select(IdeaEvaluationRow)
            .where(IdeaEvaluationRow.note_id == note_id)
            .order_by(IdeaEvaluationRow.created_at.desc())
            .limit(1)
        )).scalar_one_or_none()

        if not row:
            return None

        note_row = (await uow._session.execute(
            select(NoteRow).where(NoteRow.id == note_id)
        )).scalar_one_or_none()

    return EvaluationOut(
        id=row.id,
        note_id=row.note_id,
        idea_title=note_row.title if note_row else "Unknown",
        idea_type=row.idea_type,
        difficulty_score=row.difficulty_score,
        market_potential=row.market_potential,
        estimated_revenue=row.estimated_revenue,
        competition_level=row.competition_level,
        time_to_mvp=row.time_to_mvp,
        target_audience=row.target_audience,
        strengths=row.strengths,
        risks=row.risks,
        market_data=row.market_data,
        verdict=row.verdict,
        full_analysis=row.full_analysis,
        model_used=row.model_used,
        created_at=row.created_at,
    )


@router.get("/evaluated", response_model=list[EvaluationOut])
async def list_evaluated_ideas(request: Request) -> list[EvaluationOut]:
    """List all evaluated ideas."""
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        rows = (await uow._session.execute(
            select(IdeaEvaluationRow, NoteRow.title)
            .join(NoteRow, NoteRow.id == IdeaEvaluationRow.note_id)
            .order_by(IdeaEvaluationRow.created_at.desc())
            .limit(50)
        )).all()

    return [
        EvaluationOut(
            id=row[0].id,
            note_id=row[0].note_id,
            idea_title=row[1],
            idea_type=row[0].idea_type,
            difficulty_score=row[0].difficulty_score,
            market_potential=row[0].market_potential,
            estimated_revenue=row[0].estimated_revenue,
            competition_level=row[0].competition_level,
            time_to_mvp=row[0].time_to_mvp,
            target_audience=row[0].target_audience,
            strengths=row[0].strengths,
            risks=row[0].risks,
            market_data=row[0].market_data,
            verdict=row[0].verdict,
            full_analysis=row[0].full_analysis,
            model_used=row[0].model_used,
            created_at=row[0].created_at,
        )
        for row in rows
    ]
