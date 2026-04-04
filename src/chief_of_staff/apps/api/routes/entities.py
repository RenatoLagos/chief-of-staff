from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel
from sqlalchemy import desc, func, or_, select

from chief_of_staff.infra.database.orm import (
    EntityRelationRow,
    EntityRow,
    NoteRow,
)
from chief_of_staff.infra.database.repositories.unit_of_work import SQLAlchemyUnitOfWork

router = APIRouter(prefix="/api/entities", tags=["entities"])


class EntityOut(BaseModel):
    id: UUID
    entity_type: str
    name: str
    canonical_name: str
    mention_count: int
    created_at: datetime


class ConnectionOut(BaseModel):
    relation_type: str
    target_type: str  # "entity" or "note"
    target_id: UUID
    target_name: str
    target_detail: str | None = None
    source_note_id: UUID | None = None


class EntityDetail(BaseModel):
    entity: EntityOut
    connections: list[ConnectionOut]
    related_notes: list[dict]


@router.get("", response_model=list[EntityOut])
async def list_entities(request: Request, entity_type: str | None = None, limit: int = 50) -> list[EntityOut]:
    """List all entities, sorted by mention count."""
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        stmt = select(EntityRow).order_by(desc(EntityRow.mention_count)).limit(limit)
        if entity_type:
            stmt = stmt.where(EntityRow.entity_type == entity_type)
        rows = (await uow._session.execute(stmt)).scalars().all()
    return [
        EntityOut(
            id=r.id, entity_type=r.entity_type, name=r.name,
            canonical_name=r.canonical_name, mention_count=r.mention_count,
            created_at=r.created_at,
        )
        for r in rows
    ]


@router.get("/search/{query}", response_model=list[EntityOut])
async def search_entities(request: Request, query: str) -> list[EntityOut]:
    """Fuzzy search entities by name."""
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    canonical = query.lower().strip()
    async with uow:
        rows = (await uow._session.execute(
            select(EntityRow)
            .where(EntityRow.canonical_name.like(f"%{canonical}%"))
            .order_by(desc(EntityRow.mention_count))
            .limit(20)
        )).scalars().all()
    return [
        EntityOut(
            id=r.id, entity_type=r.entity_type, name=r.name,
            canonical_name=r.canonical_name, mention_count=r.mention_count,
            created_at=r.created_at,
        )
        for r in rows
    ]


@router.get("/{entity_id}", response_model=EntityDetail)
async def get_entity(request: Request, entity_id: UUID) -> EntityDetail:
    """Get full detail: entity + all its connections + notes mentioning it."""
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        entity = (await uow._session.execute(
            select(EntityRow).where(EntityRow.id == entity_id)
        )).scalar_one_or_none()
        if not entity:
            return EntityDetail(
                entity=EntityOut(
                    id=entity_id, entity_type="unknown", name="Not found",
                    canonical_name="", mention_count=0, created_at=datetime.now(),
                ),
                connections=[], related_notes=[],
            )

        # Outgoing relations FROM this entity
        out_rels = (await uow._session.execute(
            select(EntityRelationRow).where(EntityRelationRow.from_entity_id == entity_id)
        )).scalars().all()

        # Incoming relations TO this entity
        in_rels = (await uow._session.execute(
            select(EntityRelationRow).where(EntityRelationRow.to_entity_id == entity_id)
        )).scalars().all()

        connections: list[ConnectionOut] = []
        note_ids: set = set()

        for rel in out_rels:
            if rel.to_entity_id:
                target = (await uow._session.execute(
                    select(EntityRow).where(EntityRow.id == rel.to_entity_id)
                )).scalar_one_or_none()
                if target:
                    connections.append(ConnectionOut(
                        relation_type=rel.relation_type,
                        target_type="entity",
                        target_id=target.id,
                        target_name=target.name,
                        target_detail=target.entity_type,
                        source_note_id=rel.source_note_id,
                    ))
            elif rel.to_object_type == "note" and rel.to_object_id:
                note_ids.add(rel.to_object_id)

        for rel in in_rels:
            source = (await uow._session.execute(
                select(EntityRow).where(EntityRow.id == rel.from_entity_id)
            )).scalar_one_or_none()
            if source:
                connections.append(ConnectionOut(
                    relation_type=f"←{rel.relation_type}",
                    target_type="entity",
                    target_id=source.id,
                    target_name=source.name,
                    target_detail=source.entity_type,
                    source_note_id=rel.source_note_id,
                ))

        # Fetch related notes
        related_notes = []
        if note_ids:
            notes = (await uow._session.execute(
                select(NoteRow).where(
                    NoteRow.id.in_(note_ids),
                    NoteRow.status.in_(["active", "done"]),
                ).order_by(desc(NoteRow.created_at)).limit(20)
            )).scalars().all()
            related_notes = [
                {
                    "id": str(n.id),
                    "title": n.title,
                    "body": n.body[:200],
                    "note_type": n.note_type,
                    "created_at": n.created_at.isoformat(),
                }
                for n in notes
            ]

    return EntityDetail(
        entity=EntityOut(
            id=entity.id, entity_type=entity.entity_type, name=entity.name,
            canonical_name=entity.canonical_name, mention_count=entity.mention_count,
            created_at=entity.created_at,
        ),
        connections=connections,
        related_notes=related_notes,
    )


@router.get("/by-name/{name}")
async def get_by_name(request: Request, name: str) -> dict:
    """Get entity detail by name (useful for chat 'what do you know about X')."""
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    canonical = name.lower().strip()
    async with uow:
        entity = (await uow._session.execute(
            select(EntityRow)
            .where(EntityRow.canonical_name == canonical)
            .limit(1)
        )).scalar_one_or_none()
        if not entity:
            # Try LIKE search
            entity = (await uow._session.execute(
                select(EntityRow)
                .where(EntityRow.canonical_name.like(f"%{canonical}%"))
                .order_by(desc(EntityRow.mention_count))
                .limit(1)
            )).scalar_one_or_none()
        if not entity:
            return {"found": False}

    detail = await get_entity(request, entity.id)
    return {"found": True, "detail": detail.model_dump(mode="json")}
