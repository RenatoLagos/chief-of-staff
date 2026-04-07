from __future__ import annotations

import structlog

from chief_of_staff.domain.models.base import EntityId
from chief_of_staff.domain.models.intent import Category, Intent
from chief_of_staff.domain.models.note import Note, NoteType
from chief_of_staff.domain.ports.embeddings import EmbeddingPort
from chief_of_staff.domain.ports.memory import MemoryMatch
from chief_of_staff.domain.ports.unit_of_work import UnitOfWork

logger = structlog.get_logger()

# Map intent categories to note types
_CATEGORY_TO_NOTE_TYPE: dict[Category, NoteType] = {
    Category.TASK: NoteType.TASK,
    Category.IDEA: NoteType.IDEA,
    Category.PROJECT: NoteType.PROJECT,
    Category.EXPENSE: NoteType.EXPENSE,
    Category.WORKOUT: NoteType.WORKOUT,
    Category.JOURNAL: NoteType.JOURNAL,
    Category.REMINDER: NoteType.REMINDER,
    Category.REFERENCE: NoteType.REFERENCE,
    Category.UNCATEGORIZED: NoteType.UNCATEGORIZED,
}


class MemoryService:
    def __init__(self, uow: UnitOfWork, embeddings: EmbeddingPort) -> None:
        self._uow = uow
        self._embeddings = embeddings

    async def store(
        self,
        *,
        text: str,
        intent: Intent,
        source_message_id: EntityId | None = None,
    ) -> Note:
        """Create a note from user input, generate embedding, store both."""
        note_type = _CATEGORY_TO_NOTE_TYPE.get(intent.category, NoteType.UNCATEGORIZED)

        # Prefer classifier-extracted title/description when available
        extracted = intent.extracted or {}
        title = (extracted.get("title") or "").strip()
        body = (extracted.get("description") or "").strip()

        if not title:
            lines = text.strip().split("\n")
            title = lines[0][:500]
        if not body:
            body = text

        note = Note(
            title=title,
            body=body,
            note_type=note_type,
            source_message_id=source_message_id,
        )

        async with self._uow:
            await self._uow.notes.save(note)

            # Generate and store embedding
            try:
                embedding = await self._embeddings.embed(text)
                await self._uow.memory.store_embedding(
                    object_type="note",
                    object_id=note.id,
                    embedding=embedding,
                    model="text-embedding-3-small",
                )
            except Exception:
                logger.exception("embedding_failed", note_id=str(note.id))

            await self._uow.commit()

        logger.info(
            "note_stored",
            note_id=str(note.id),
            note_type=note_type,
            title=title[:80],
        )
        return note

    async def search(self, query: str, limit: int = 5) -> list[MemoryMatch]:
        """Semantic search across stored notes."""
        try:
            query_embedding = await self._embeddings.embed(query)
        except Exception:
            logger.exception("query_embedding_failed")
            return []

        async with self._uow:
            matches = await self._uow.memory.search(query_embedding, limit=limit)

        logger.info(
            "memory_search",
            query=query[:80],
            results=len(matches),
            top_similarity=round(matches[0].similarity, 3) if matches else 0,
        )
        return matches
