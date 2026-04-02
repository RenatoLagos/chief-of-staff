from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from chief_of_staff.domain.models.base import EntityId, new_id
from chief_of_staff.domain.ports.memory import MemoryMatch


class PostgresMemoryStore:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def store_embedding(
        self, object_type: str, object_id: EntityId, embedding: list[float], model: str
    ) -> None:
        embedding_id = new_id()
        vec_str = "[" + ",".join(str(f) for f in embedding) + "]"
        await self._session.execute(
            text(
                "INSERT INTO embeddings (id, object_type, object_id, embedding, embedding_model) "
                "VALUES (:id, :object_type, :object_id, CAST(:embedding AS vector), :model)"
            ),
            {
                "id": embedding_id,
                "object_type": object_type,
                "object_id": object_id,
                "embedding": vec_str,
                "model": model,
            },
        )
        await self._session.flush()

    async def search(
        self, query_embedding: list[float], limit: int = 5
    ) -> list[MemoryMatch]:
        vec_str = "[" + ",".join(str(f) for f in query_embedding) + "]"
        result = await self._session.execute(
            text(
                "SELECT "
                "  e.object_id as note_id, "
                "  n.title, "
                "  n.body, "
                "  n.note_type, "
                "  1 - (e.embedding <=> CAST(:query AS vector)) as similarity, "
                "  CAST(n.created_at AS text) as created_at "
                "FROM embeddings e "
                "JOIN notes n ON n.id = e.object_id AND e.object_type = 'note' "
                "WHERE n.status = 'active' "
                "ORDER BY e.embedding <=> CAST(:query AS vector) "
                "LIMIT :limit"
            ),
            {"query": vec_str, "limit": limit},
        )
        rows = result.fetchall()
        return [
            MemoryMatch(
                note_id=row.note_id,
                title=row.title,
                body=row.body,
                note_type=row.note_type,
                similarity=float(row.similarity),
                created_at=row.created_at,
            )
            for row in rows
        ]
