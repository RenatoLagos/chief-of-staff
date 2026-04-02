from __future__ import annotations

from fastapi import APIRouter, Request

from chief_of_staff.domain.services.classifier import ClassifierService
from chief_of_staff.domain.services.orchestrator import OrchestratorService
from chief_of_staff.domain.models.intent import Action, Category, Intent
from chief_of_staff.infra.database.repositories.unit_of_work import SQLAlchemyUnitOfWork

router = APIRouter(prefix="/api/reviews", tags=["reviews"])

REVIEW_SYSTEM = """\
You are a personal chief of staff generating a review summary. Be concise, actionable, and warm.
Always respond in ENGLISH.

Format your response as clean sections with headers. Use these sections as appropriate:
- **Open Tasks**: tasks that need attention
- **Recent Ideas**: ideas captured recently
- **Active Projects**: project updates
- **Financial Notes**: expense/budget items
- **Fitness Log**: workout entries
- **Reflections**: journal entries
- **Uncategorized**: items to review and classify

Keep each item to ONE line. Use bullet points. Skip sections with no items.
End with a brief motivational note.
"""


@router.get("/daily")
async def daily_review(request: Request) -> dict:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        notes = await uow.notes.get_recent(limit=30)

    if not notes:
        return {"review": "No notes yet. Start capturing your thoughts!", "note_count": 0}

    notes_text = _format_notes(notes)
    orchestrator: OrchestratorService = request.app.state.orchestrator

    prompt = (
        f"Generate a DAILY review based on these recent notes:\n\n"
        f"{notes_text}\n\n"
        f"Focus on what needs attention TODAY. Be brief."
    )

    intent = Intent(action=Action.QUERY, category=Category.UNCATEGORIZED, confidence=1.0, reasoning="daily review")
    result = await orchestrator.respond(prompt, intent)

    return {
        "review": result.text,
        "note_count": len(notes),
        "model": result.model,
    }


@router.get("/weekly")
async def weekly_review(request: Request) -> dict:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        notes = await uow.notes.get_recent(limit=100)

    if not notes:
        return {"review": "No notes yet. Start capturing your thoughts!", "note_count": 0}

    notes_text = _format_notes(notes)
    orchestrator: OrchestratorService = request.app.state.orchestrator

    prompt = (
        f"Generate a WEEKLY review based on these notes:\n\n"
        f"{notes_text}\n\n"
        f"Identify patterns, open loops, and priorities for next week. Be thorough but concise."
    )

    intent = Intent(action=Action.QUERY, category=Category.UNCATEGORIZED, confidence=1.0, reasoning="weekly review")
    result = await orchestrator.respond(prompt, intent)

    return {
        "review": result.text,
        "note_count": len(notes),
        "model": result.model,
    }


def _format_notes(notes) -> str:
    lines = []
    for n in notes:
        date = n.created_at.strftime("%Y-%m-%d %H:%M")
        lines.append(f"[{n.note_type.value}] {date} — {n.title}")
        if n.body != n.title:
            body_preview = n.body[:200].replace("\n", " ")
            lines.append(f"  {body_preview}")
    return "\n".join(lines)
