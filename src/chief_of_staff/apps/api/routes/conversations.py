from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel
from sqlalchemy import select, update, func

from chief_of_staff.domain.models.base import new_id
from chief_of_staff.infra.database.orm import ConversationMessageRow, ConversationRow
from chief_of_staff.infra.database.repositories.unit_of_work import SQLAlchemyUnitOfWork

router = APIRouter(prefix="/api/conversations", tags=["conversations"])


class ConversationOut(BaseModel):
    id: UUID
    title: str | None
    status: str
    created_at: datetime
    updated_at: datetime
    message_count: int


class MessageOut(BaseModel):
    id: UUID
    role: str
    content: str
    created_at: datetime


class ConversationDetail(BaseModel):
    id: UUID
    title: str | None
    messages: list[MessageOut]


@router.get("", response_model=list[ConversationOut])
async def list_conversations(request: Request, limit: int = 30) -> list[ConversationOut]:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        # Get conversations with message count
        stmt = (
            select(
                ConversationRow,
                func.count(ConversationMessageRow.id).label("msg_count"),
            )
            .outerjoin(ConversationMessageRow, ConversationMessageRow.conversation_id == ConversationRow.id)
            .where(ConversationRow.status == "active")
            .group_by(ConversationRow.id)
            .having(func.count(ConversationMessageRow.id) > 0)
            .order_by(ConversationRow.updated_at.desc())
            .limit(limit)
        )
        rows = (await uow._session.execute(stmt)).all()

    return [
        ConversationOut(
            id=r[0].id,
            title=r[0].title,
            status=r[0].status,
            created_at=r[0].created_at,
            updated_at=r[0].updated_at,
            message_count=r[1],
        )
        for r in rows
    ]


@router.post("", response_model=ConversationOut)
async def create_conversation(request: Request) -> ConversationOut:
    conv_id = new_id()
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        row = ConversationRow(id=conv_id)
        uow._session.add(row)
        await uow.commit()
    return ConversationOut(
        id=conv_id, title=None, status="active",
        created_at=datetime.now(UTC), updated_at=datetime.now(UTC), message_count=0,
    )


@router.get("/{conv_id}", response_model=ConversationDetail)
async def get_conversation(request: Request, conv_id: UUID) -> ConversationDetail:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        conv = (await uow._session.execute(
            select(ConversationRow).where(ConversationRow.id == conv_id)
        )).scalar_one_or_none()
        if not conv:
            return ConversationDetail(id=conv_id, title=None, messages=[])

        msgs = (await uow._session.execute(
            select(ConversationMessageRow)
            .where(ConversationMessageRow.conversation_id == conv_id)
            .order_by(ConversationMessageRow.created_at.asc())
        )).scalars().all()

    return ConversationDetail(
        id=conv.id,
        title=conv.title,
        messages=[
            MessageOut(id=m.id, role=m.role, content=m.content, created_at=m.created_at)
            for m in msgs
        ],
    )


@router.delete("/{conv_id}")
async def delete_conversation(request: Request, conv_id: UUID) -> dict:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        await uow._session.execute(
            update(ConversationRow).where(ConversationRow.id == conv_id).values(status="deleted")
        )
        await uow.commit()
    return {"status": "deleted"}


async def save_message(session_factory, conv_id: UUID, role: str, content: str) -> None:
    """Save a message to a conversation."""
    uow = SQLAlchemyUnitOfWork(session_factory)
    async with uow:
        uow._session.add(ConversationMessageRow(
            id=new_id(), conversation_id=conv_id, role=role, content=content,
        ))
        await uow._session.execute(
            update(ConversationRow)
            .where(ConversationRow.id == conv_id)
            .values(updated_at=datetime.now(UTC))
        )
        await uow.commit()


async def auto_title(session_factory, conv_id: UUID, llm, first_message: str) -> str:
    """Generate a title for a conversation from the first message."""
    from chief_of_staff.domain.ports.llm import LLMResponse
    response: LLMResponse = await llm.generate(
        prompt=f"Generate a short title (max 6 words) for a conversation that starts with: \"{first_message[:200]}\"",
        system="You generate concise conversation titles. Respond with ONLY the title, no quotes, no punctuation at the end.",
        max_tokens=30,
        temperature=0.3,
    )
    title = response.content.strip().strip('"').strip("'")[:200]

    uow = SQLAlchemyUnitOfWork(session_factory)
    async with uow:
        await uow._session.execute(
            update(ConversationRow).where(ConversationRow.id == conv_id).values(title=title)
        )
        await uow.commit()
    return title


async def load_history_from_db(session_factory, conv_id: UUID) -> list[dict]:
    """Load conversation messages from DB for context."""
    uow = SQLAlchemyUnitOfWork(session_factory)
    async with uow:
        msgs = (await uow._session.execute(
            select(ConversationMessageRow)
            .where(ConversationMessageRow.conversation_id == conv_id)
            .order_by(ConversationMessageRow.created_at.asc())
        )).scalars().all()
    return [{"role": m.role, "content": m.content} for m in msgs]
