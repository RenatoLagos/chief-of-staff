from __future__ import annotations

import json
from typing import Any

import structlog
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from chief_of_staff.domain.models.base import EntityId, new_id
from chief_of_staff.domain.ports.llm import LLMResponse
from chief_of_staff.infra.database.orm import EntityRelationRow, EntityRow
from chief_of_staff.infra.database.repositories.unit_of_work import SQLAlchemyUnitOfWork

logger = structlog.get_logger()

EXTRACTOR_SYSTEM = """\
You are an entity extractor for a personal knowledge graph. Extract named entities and relationships from the user's note.

Entity types:
- person: people, contacts, colleagues (e.g. "Juan", "Dr. Smith")
- company: businesses, brands, organizations (e.g. "Google", "Local Gym")
- project: project names mentioned (e.g. "Project Apolo", "Second Brain")
- topic: subject matter or themes (e.g. "habit tracking", "AI agents")
- place: locations, venues (e.g. "Santiago", "office")
- product: specific products or tools (e.g. "ChatGPT", "MacBook")

Relationship types:
- mentioned: entity simply appears in the text (default)
- works_on: person works on project/topic
- owns: person owns product/company
- owes: person owes something
- located_at: person/thing is at place
- related_to: generic connection
- discussed_with: person discussed something with another

Return ONLY valid JSON:
{
  "entities": [
    {"name": "Juan", "type": "person"},
    {"name": "Apolo", "type": "project"}
  ],
  "relations": [
    {"from": "Juan", "to": "Apolo", "type": "works_on"}
  ]
}

Rules:
- Only extract clearly identifiable entities (proper nouns, named things)
- Skip generic words like "task", "idea", "meeting" unless they're a specific named thing
- Use the canonical shortest form as name (e.g. "Juan" not "my friend Juan")
- If no entities found, return empty arrays
- Maximum 8 entities per note
"""


class EntityExtractor:
    """Extracts entities and relationships from notes using LLM."""

    def __init__(self, llm: object, session_factory: async_sessionmaker) -> None:
        self._llm = llm
        self._sf = session_factory

    async def extract(self, text: str) -> dict[str, list]:
        """Extract entities and relations from text."""
        try:
            response: LLMResponse = await self._llm.generate(
                prompt=text[:2000],
                system=EXTRACTOR_SYSTEM,
                max_tokens=500,
                temperature=0.0,
            )
        except Exception:
            logger.exception("entity_extract_llm_failed")
            return {"entities": [], "relations": []}

        content = response.content.strip()
        if content.startswith("```"):
            content = content.split("\n", 1)[1].rsplit("```", 1)[0].strip()

        try:
            parsed = json.loads(content)
        except json.JSONDecodeError:
            logger.warning("entity_extract_parse_failed", raw=content[:200])
            return {"entities": [], "relations": []}

        return {
            "entities": parsed.get("entities", []) if isinstance(parsed.get("entities"), list) else [],
            "relations": parsed.get("relations", []) if isinstance(parsed.get("relations"), list) else [],
        }

    async def resolve_or_create(
        self, name: str, entity_type: str
    ) -> EntityId:
        """Find existing entity by canonical name or create new one."""
        canonical = _canonicalize(name)

        async with SQLAlchemyUnitOfWork(self._sf) as uow:
            existing = (await uow._session.execute(
                select(EntityRow).where(
                    EntityRow.entity_type == entity_type,
                    EntityRow.canonical_name == canonical,
                )
            )).scalar_one_or_none()

            if existing:
                # Increment mention count
                await uow._session.execute(
                    update(EntityRow)
                    .where(EntityRow.id == existing.id)
                    .values(mention_count=EntityRow.mention_count + 1)
                )
                await uow.commit()
                return existing.id

            # Create new entity
            entity_id = new_id()
            uow._session.add(EntityRow(
                id=entity_id,
                entity_type=entity_type,
                name=name,
                canonical_name=canonical,
                aliases=[],
            ))
            await uow.commit()
            logger.info("entity_created", name=name, type=entity_type)
            return entity_id

    async def process_note(self, note_id: EntityId, note_text: str) -> dict[str, int]:
        """Full pipeline: extract entities, resolve, create relations linked to note."""
        extracted = await self.extract(note_text)
        entities = extracted["entities"]
        relations = extracted["relations"]

        if not entities:
            return {"entities": 0, "relations": 0}

        # Resolve all entities to IDs
        entity_map: dict[str, EntityId] = {}
        for ent in entities:
            name = ent.get("name", "").strip()
            etype = ent.get("type", "topic")
            if not name:
                continue
            eid = await self.resolve_or_create(name, etype)
            entity_map[name.lower()] = eid

        # Link each entity to this note (mentioned relation)
        async with SQLAlchemyUnitOfWork(self._sf) as uow:
            for name, eid in entity_map.items():
                uow._session.add(EntityRelationRow(
                    id=new_id(),
                    from_entity_id=eid,
                    to_object_type="note",
                    to_object_id=note_id,
                    relation_type="mentioned_in",
                    source_note_id=note_id,
                ))

            # Create entity-to-entity relations
            for rel in relations:
                from_name = rel.get("from", "").lower().strip()
                to_name = rel.get("to", "").lower().strip()
                rel_type = rel.get("type", "related_to")
                if from_name in entity_map and to_name in entity_map:
                    uow._session.add(EntityRelationRow(
                        id=new_id(),
                        from_entity_id=entity_map[from_name],
                        to_entity_id=entity_map[to_name],
                        relation_type=rel_type,
                        source_note_id=note_id,
                    ))

            await uow.commit()

        logger.info(
            "entities_linked",
            note_id=str(note_id),
            entities=len(entity_map),
            relations=len(relations),
        )
        return {"entities": len(entity_map), "relations": len(relations)}


def _canonicalize(name: str) -> str:
    """Normalize entity name for matching: lowercase, strip, collapse whitespace."""
    return " ".join(name.lower().strip().split())
