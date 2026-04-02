from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel
from sqlalchemy import func, select

from chief_of_staff.infra.database.orm import ExpenseRow
from chief_of_staff.infra.database.repositories.unit_of_work import SQLAlchemyUnitOfWork

router = APIRouter(prefix="/api/expenses", tags=["expenses"])


class ExpenseOut(BaseModel):
    id: UUID
    note_id: UUID
    amount: float
    currency: str
    expense_category: str
    description: str | None
    created_at: datetime


class ExpenseSummary(BaseModel):
    total: float
    currency: str
    by_category: dict[str, float]
    count: int


@router.get("", response_model=list[ExpenseOut])
async def list_expenses(request: Request, limit: int = 50) -> list[ExpenseOut]:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        stmt = select(ExpenseRow).order_by(ExpenseRow.created_at.desc()).limit(limit)
        rows = (await uow._session.execute(stmt)).scalars().all()

    return [
        ExpenseOut(
            id=r.id, note_id=r.note_id, amount=float(r.amount),
            currency=r.currency, expense_category=r.expense_category,
            description=r.description, created_at=r.created_at,
        )
        for r in rows
    ]


@router.get("/summary", response_model=ExpenseSummary)
async def expense_summary(request: Request) -> ExpenseSummary:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        # Total
        total_stmt = select(func.sum(ExpenseRow.amount), func.count(ExpenseRow.id))
        result = (await uow._session.execute(total_stmt)).one()
        total = float(result[0] or 0)
        count = result[1] or 0

        # By category
        cat_stmt = select(
            ExpenseRow.expense_category,
            func.sum(ExpenseRow.amount),
        ).group_by(ExpenseRow.expense_category)
        cat_rows = (await uow._session.execute(cat_stmt)).all()

    by_category = {row[0]: float(row[1]) for row in cat_rows}

    return ExpenseSummary(
        total=total,
        currency="USD",
        by_category=by_category,
        count=count,
    )
