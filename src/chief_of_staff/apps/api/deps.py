from __future__ import annotations

from typing import AsyncGenerator

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from chief_of_staff.domain.services.ingest import IngestService
from chief_of_staff.infra.database.repositories.unit_of_work import SQLAlchemyUnitOfWork
from chief_of_staff.infra.storage.filesystem import LocalAudioStore


def get_session_factory(request: Request) -> async_sessionmaker[AsyncSession]:
    return request.app.state.session_factory


def get_audio_store(request: Request) -> LocalAudioStore:
    return request.app.state.audio_store


async def get_uow(
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
) -> AsyncGenerator[SQLAlchemyUnitOfWork, None]:
    yield SQLAlchemyUnitOfWork(session_factory)


async def get_ingest_service(
    uow: SQLAlchemyUnitOfWork = Depends(get_uow),
    audio_store: LocalAudioStore = Depends(get_audio_store),
) -> AsyncGenerator[IngestService, None]:
    yield IngestService(uow=uow, audio_store=audio_store)
