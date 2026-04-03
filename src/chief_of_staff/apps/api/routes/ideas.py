from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel
from sqlalchemy import select

from chief_of_staff.domain.services.idea_evaluator import IdeaEvaluatorService, persist_evaluation
from chief_of_staff.infra.database.orm import IdeaEvaluationRow, NoteRow
from chief_of_staff.infra.database.repositories.unit_of_work import SQLAlchemyUnitOfWork
from chief_of_staff.infra.llm.openai_chat import OpenAILLM
from chief_of_staff.infra.search.tavily import TavilySearch

router = APIRouter(prefix="/api/ideas", tags=["ideas"])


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
