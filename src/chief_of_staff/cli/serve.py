from __future__ import annotations

import asyncio
import logging

import structlog
import uvicorn

from chief_of_staff.apps.api.main import create_app
from chief_of_staff.settings import Settings

_NAME_TO_LEVEL: dict[str, int] = {
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "warning": logging.WARNING,
    "error": logging.ERROR,
    "critical": logging.CRITICAL,
}

logger = structlog.get_logger()


async def _run() -> None:
    settings = Settings()

    structlog.configure(
        wrapper_class=structlog.make_filtering_bound_logger(
            _NAME_TO_LEVEL.get(settings.log_level.lower(), logging.INFO)
        ),
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.dev.ConsoleRenderer()
            if settings.log_format == "console"
            else structlog.processors.JSONRenderer(),
        ],
    )

    app = create_app(settings)
    config = uvicorn.Config(
        app,
        host=settings.api_host,
        port=settings.api_port,
        log_level=settings.log_level.lower(),
        ws_max_size=50 * 1024 * 1024,  # 50MB for long audio messages
    )
    server = uvicorn.Server(config)

    logger.info("starting_server", host=settings.api_host, port=settings.api_port)

    # Create session factory for the background worker (independent of lifespan)
    from chief_of_staff.infra.database.engine import build_engine, build_session_factory
    from chief_of_staff.domain.services.notifications import background_worker

    worker_engine = build_engine(settings.database_url, pool_size=2)
    worker_sf = build_session_factory(worker_engine)
    worker_task = asyncio.create_task(background_worker(worker_sf))

    try:
        await server.serve()
    finally:
        worker_task.cancel()
        try:
            await worker_task
        except asyncio.CancelledError:
            pass
        await worker_engine.dispose()


def main() -> None:
    asyncio.run(_run())


if __name__ == "__main__":
    main()
