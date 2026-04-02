from __future__ import annotations

from typing import Protocol, Self

from chief_of_staff.domain.ports.event_store import EventStore
from chief_of_staff.domain.ports.message_repo import MessageRepository


class UnitOfWork(Protocol):
    events: EventStore
    messages: MessageRepository

    async def __aenter__(self) -> Self: ...

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: object,
    ) -> None: ...

    async def commit(self) -> None: ...

    async def rollback(self) -> None: ...
