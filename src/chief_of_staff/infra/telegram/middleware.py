from __future__ import annotations

from typing import Any, Awaitable, Callable

import structlog
from aiogram import BaseMiddleware
from aiogram.types import Message

logger = structlog.get_logger()


class AuthMiddleware(BaseMiddleware):
    """Reject messages from unauthorized users."""

    def __init__(self, authorized_user_id: int) -> None:
        self._authorized_user_id = authorized_user_id

    async def __call__(
        self,
        handler: Callable[[Message, dict[str, Any]], Awaitable[Any]],
        event: Message,
        data: dict[str, Any],
    ) -> Any:
        if not event.from_user or event.from_user.id != self._authorized_user_id:
            logger.warning(
                "unauthorized_message",
                user_id=event.from_user.id if event.from_user else None,
            )
            return None
        return await handler(event, data)
