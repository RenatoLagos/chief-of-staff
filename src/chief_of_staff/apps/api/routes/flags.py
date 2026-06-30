"""Feature flag toggles. Persisted in DB so they survive restarts."""
from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel
from sqlalchemy import select, update

from chief_of_staff.infra.database.orm import FeatureFlagRow
from chief_of_staff.infra.database.repositories.unit_of_work import SQLAlchemyUnitOfWork

router = APIRouter(prefix="/api/flags", tags=["flags"])


class FlagOut(BaseModel):
    key: str
    enabled: bool


class FlagPatch(BaseModel):
    enabled: bool


@router.get("", response_model=list[FlagOut])
async def list_flags(request: Request) -> list[FlagOut]:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        rows = (await uow._session.execute(select(FeatureFlagRow))).scalars().all()
    return [FlagOut(key=r.key, enabled=r.enabled) for r in rows]


@router.get("/{key}", response_model=FlagOut)
async def get_flag(request: Request, key: str) -> FlagOut:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        row = (await uow._session.execute(
            select(FeatureFlagRow).where(FeatureFlagRow.key == key)
        )).scalar_one_or_none()
    if row is None:
        return FlagOut(key=key, enabled=True)  # default ON when unknown
    return FlagOut(key=row.key, enabled=row.enabled)


@router.patch("/{key}", response_model=FlagOut)
async def set_flag(request: Request, key: str, patch: FlagPatch) -> FlagOut:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        existing = (await uow._session.execute(
            select(FeatureFlagRow).where(FeatureFlagRow.key == key)
        )).scalar_one_or_none()
        if existing:
            await uow._session.execute(
                update(FeatureFlagRow)
                .where(FeatureFlagRow.key == key)
                .values(enabled=patch.enabled)
            )
        else:
            uow._session.add(FeatureFlagRow(key=key, enabled=patch.enabled))
        await uow.commit()
    return FlagOut(key=key, enabled=patch.enabled)


async def is_enabled(session_factory, key: str, default: bool = True) -> bool:
    """Helper for backend code paths to gate themselves on a flag."""
    uow = SQLAlchemyUnitOfWork(session_factory)
    async with uow:
        row = (await uow._session.execute(
            select(FeatureFlagRow).where(FeatureFlagRow.key == key)
        )).scalar_one_or_none()
    return row.enabled if row else default
