from __future__ import annotations

import structlog
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties

from chief_of_staff.domain.services.ingest import IngestService
from chief_of_staff.infra.telegram.handlers import router
from chief_of_staff.infra.telegram.middleware import AuthMiddleware

logger = structlog.get_logger()


def create_dispatcher(
    *,
    authorized_user_id: int,
    ingest: IngestService,
) -> Dispatcher:
    dp = Dispatcher()
    dp.message.middleware(AuthMiddleware(authorized_user_id))
    dp.include_router(router)
    dp["ingest"] = ingest
    return dp


async def run_polling(
    *,
    bot_token: str,
    authorized_user_id: int,
    ingest: IngestService,
) -> None:
    bot = Bot(token=bot_token, default=DefaultBotProperties(parse_mode=None))
    dp = create_dispatcher(authorized_user_id=authorized_user_id, ingest=ingest)

    logger.info("telegram_bot_starting")
    try:
        await dp.start_polling(bot)
    finally:
        await bot.session.close()
