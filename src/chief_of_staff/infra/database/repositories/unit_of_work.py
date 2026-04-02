from __future__ import annotations

from typing import Self

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from chief_of_staff.infra.database.repositories.event_store import PostgresEventStore
from chief_of_staff.infra.database.repositories.memory_store import PostgresMemoryStore
from chief_of_staff.infra.database.repositories.message_repo import PostgresMessageRepo
from chief_of_staff.infra.database.repositories.note_repo import PostgresNoteRepo


class SQLAlchemyUnitOfWork:
    events: PostgresEventStore
    messages: PostgresMessageRepo
    notes: PostgresNoteRepo
    memory: PostgresMemoryStore

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def __aenter__(self) -> Self:
        self._session = self._session_factory()
        self.events = PostgresEventStore(self._session)
        self.messages = PostgresMessageRepo(self._session)
        self.notes = PostgresNoteRepo(self._session)
        self.memory = PostgresMemoryStore(self._session)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: object,
    ) -> None:
        if exc_type is not None:
            await self.rollback()
        await self._session.close()

    async def commit(self) -> None:
        await self._session.commit()

    async def rollback(self) -> None:
        await self._session.rollback()
