from __future__ import annotations

import calendar
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel
from sqlalchemy import and_, func, select, update

from chief_of_staff.domain.models.base import new_id
from chief_of_staff.infra.database.orm import (
    BankTransactionRow,
    BudgetTargetRow,
    DebtRow,
    ExpenseRow,
    IncomeRow,
    InvestmentRow,
    NoteRow,
    SubscriptionRow,
)
from chief_of_staff.infra.database.repositories.unit_of_work import SQLAlchemyUnitOfWork

router = APIRouter(prefix="/api/finance", tags=["finance"])


# --- Schemas ---

class DebtIn(BaseModel):
    creditor: str
    description: str | None = None
    total_amount: float
    remaining_amount: float
    currency: str = "USD"
    interest_rate: float | None = None
    monthly_payment: float | None = None
    due_day: int | None = None


class DebtOut(BaseModel):
    id: UUID
    creditor: str
    description: str | None
    total_amount: float
    remaining_amount: float
    currency: str
    interest_rate: float | None
    monthly_payment: float | None
    due_day: int | None
    status: str
    created_at: datetime


class InvestmentIn(BaseModel):
    name: str
    investment_type: str = "other"
    initial_amount: float
    current_value: float
    currency: str = "USD"
    platform: str | None = None
    notes: str | None = None


class InvestmentOut(BaseModel):
    id: UUID
    name: str
    investment_type: str
    initial_amount: float
    current_value: float
    currency: str
    platform: str | None
    notes: str | None
    status: str
    roi_percent: float
    created_at: datetime


class SubscriptionIn(BaseModel):
    name: str
    description: str | None = None
    amount: float
    currency: str = "CLP"
    billing_cycle: str = "monthly"
    next_billing_date: str | None = None
    category: str | None = None


class SubscriptionOut(BaseModel):
    id: UUID
    name: str
    description: str | None
    amount: float
    currency: str
    billing_cycle: str
    next_billing_date: datetime | None
    category: str | None
    status: str
    created_at: datetime


class BudgetTargetIn(BaseModel):
    category: str
    monthly_limit: float
    currency: str = "CLP"


class BudgetTargetOut(BaseModel):
    id: UUID
    category: str
    monthly_limit: float
    currency: str


class FinancialOverview(BaseModel):
    total_expenses: float
    expenses_by_category: dict[str, float]
    total_incomes: float
    incomes_by_category: dict[str, float]
    net_cashflow: float
    total_debt: float
    total_debt_remaining: float
    monthly_debt_payments: float
    total_subscriptions_monthly: float
    total_invested: float
    total_investment_value: float
    investment_roi_percent: float
    net_worth_estimate: float
    budgets: dict[str, float]  # category → monthly_limit


# Categories excluded from expense totals — tracked in their own modules
# or represent internal movements (user → user).
_EXCLUDED_EXPENSE_CATS = {"transfer_out", "debt_payment", "subscriptions", "housing"}
_TRANSFER_INCOME_CATS = {"transfer_in"}


# --- Debts CRUD ---

@router.get("/debts", response_model=list[DebtOut])
async def list_debts(request: Request, status: str = "active") -> list[DebtOut]:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        rows = (await uow._session.execute(
            select(DebtRow).where(DebtRow.status == status).order_by(DebtRow.created_at.desc())
        )).scalars().all()
    return [
        DebtOut(
            id=r.id, creditor=r.creditor, description=r.description,
            total_amount=float(r.total_amount), remaining_amount=float(r.remaining_amount),
            currency=r.currency, interest_rate=float(r.interest_rate) if r.interest_rate else None,
            monthly_payment=float(r.monthly_payment) if r.monthly_payment else None,
            due_day=r.due_day, status=r.status, created_at=r.created_at,
        )
        for r in rows
    ]


@router.post("/debts", response_model=DebtOut)
async def create_debt(request: Request, debt: DebtIn) -> DebtOut:
    debt_id = new_id()
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        row = DebtRow(
            id=debt_id, creditor=debt.creditor, description=debt.description,
            total_amount=Decimal(str(debt.total_amount)),
            remaining_amount=Decimal(str(debt.remaining_amount)),
            currency=debt.currency,
            interest_rate=Decimal(str(debt.interest_rate)) if debt.interest_rate else None,
            monthly_payment=Decimal(str(debt.monthly_payment)) if debt.monthly_payment else None,
            due_day=debt.due_day,
        )
        uow._session.add(row)
        await uow.commit()
    return DebtOut(
        id=debt_id, creditor=debt.creditor, description=debt.description,
        total_amount=debt.total_amount, remaining_amount=debt.remaining_amount,
        currency=debt.currency, interest_rate=debt.interest_rate,
        monthly_payment=debt.monthly_payment, due_day=debt.due_day,
        status="active", created_at=datetime.now(UTC),
    )


@router.patch("/debts/{debt_id}/payment")
async def record_payment(request: Request, debt_id: UUID, amount: float) -> dict:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        row = (await uow._session.execute(
            select(DebtRow).where(DebtRow.id == debt_id)
        )).scalar_one_or_none()
        if not row:
            return {"error": "Debt not found"}
        new_remaining = max(float(row.remaining_amount) - amount, 0)
        values = {"remaining_amount": Decimal(str(new_remaining))}
        if new_remaining == 0:
            values["status"] = "paid"
            values["paid_at"] = datetime.now(UTC)
        await uow._session.execute(
            update(DebtRow).where(DebtRow.id == debt_id).values(**values)
        )
        await uow.commit()
    return {"remaining": new_remaining, "status": "paid" if new_remaining == 0 else "active"}


@router.delete("/debts/{debt_id}")
async def delete_debt(request: Request, debt_id: UUID) -> dict:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        await uow._session.execute(
            update(DebtRow).where(DebtRow.id == debt_id).values(status="deleted")
        )
        await uow.commit()
    return {"status": "deleted"}


# --- Subscriptions CRUD ---

@router.get("/subscriptions", response_model=list[SubscriptionOut])
async def list_subscriptions(request: Request, status: str = "active") -> list[SubscriptionOut]:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        rows = (await uow._session.execute(
            select(SubscriptionRow).where(SubscriptionRow.status == status).order_by(SubscriptionRow.created_at.desc())
        )).scalars().all()
    return [
        SubscriptionOut(
            id=r.id, name=r.name, description=r.description, amount=float(r.amount),
            currency=r.currency, billing_cycle=r.billing_cycle,
            next_billing_date=r.next_billing_date, category=r.category,
            status=r.status, created_at=r.created_at,
        )
        for r in rows
    ]


@router.post("/subscriptions", response_model=SubscriptionOut)
async def create_subscription(request: Request, sub: SubscriptionIn) -> SubscriptionOut:
    sub_id = new_id()
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    next_date = None
    if sub.next_billing_date:
        try:
            next_date = datetime.fromisoformat(sub.next_billing_date).replace(tzinfo=UTC)
        except (ValueError, TypeError):
            pass
    async with uow:
        row = SubscriptionRow(
            id=sub_id, name=sub.name, description=sub.description,
            amount=Decimal(str(sub.amount)), currency=sub.currency,
            billing_cycle=sub.billing_cycle, next_billing_date=next_date,
            category=sub.category,
        )
        uow._session.add(row)
        await uow.commit()
    return SubscriptionOut(
        id=sub_id, name=sub.name, description=sub.description,
        amount=sub.amount, currency=sub.currency, billing_cycle=sub.billing_cycle,
        next_billing_date=next_date, category=sub.category,
        status="active", created_at=datetime.now(UTC),
    )


@router.patch("/subscriptions/{sub_id}")
async def update_subscription(request: Request, sub_id: UUID, sub: SubscriptionIn) -> dict:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    next_date = None
    if sub.next_billing_date:
        try:
            next_date = datetime.fromisoformat(sub.next_billing_date).replace(tzinfo=UTC)
        except (ValueError, TypeError):
            pass
    async with uow:
        await uow._session.execute(
            update(SubscriptionRow).where(SubscriptionRow.id == sub_id).values(
                name=sub.name, description=sub.description,
                amount=Decimal(str(sub.amount)), currency=sub.currency,
                billing_cycle=sub.billing_cycle, next_billing_date=next_date,
                category=sub.category,
            )
        )
        await uow.commit()
    return {"status": "updated"}


@router.delete("/subscriptions/{sub_id}")
async def delete_subscription(request: Request, sub_id: UUID) -> dict:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        await uow._session.execute(
            update(SubscriptionRow).where(SubscriptionRow.id == sub_id).values(status="deleted")
        )
        await uow.commit()
    return {"status": "deleted"}


# --- Investments CRUD ---

@router.get("/investments", response_model=list[InvestmentOut])
async def list_investments(request: Request) -> list[InvestmentOut]:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        rows = (await uow._session.execute(
            select(InvestmentRow).where(InvestmentRow.status == "active").order_by(InvestmentRow.created_at.desc())
        )).scalars().all()
    return [
        InvestmentOut(
            id=r.id, name=r.name, investment_type=r.investment_type,
            initial_amount=float(r.initial_amount), current_value=float(r.current_value),
            currency=r.currency, platform=r.platform, notes=r.notes,
            status=r.status,
            roi_percent=round((float(r.current_value) - float(r.initial_amount)) / float(r.initial_amount) * 100, 2) if float(r.initial_amount) > 0 else 0,
            created_at=r.created_at,
        )
        for r in rows
    ]


@router.post("/investments", response_model=InvestmentOut)
async def create_investment(request: Request, inv: InvestmentIn) -> InvestmentOut:
    inv_id = new_id()
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        row = InvestmentRow(
            id=inv_id, name=inv.name, investment_type=inv.investment_type,
            initial_amount=Decimal(str(inv.initial_amount)),
            current_value=Decimal(str(inv.current_value)),
            currency=inv.currency, platform=inv.platform, notes=inv.notes,
        )
        uow._session.add(row)
        await uow.commit()
    roi = round((inv.current_value - inv.initial_amount) / inv.initial_amount * 100, 2) if inv.initial_amount > 0 else 0
    return InvestmentOut(
        id=inv_id, name=inv.name, investment_type=inv.investment_type,
        initial_amount=inv.initial_amount, current_value=inv.current_value,
        currency=inv.currency, platform=inv.platform, notes=inv.notes,
        status="active", roi_percent=roi, created_at=datetime.now(UTC),
    )


@router.patch("/investments/{inv_id}/update-value")
async def update_investment_value(request: Request, inv_id: UUID, current_value: float) -> dict:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        await uow._session.execute(
            update(InvestmentRow).where(InvestmentRow.id == inv_id).values(
                current_value=Decimal(str(current_value)), last_updated=datetime.now(UTC)
            )
        )
        await uow.commit()
    return {"current_value": current_value}


@router.delete("/investments/{inv_id}")
async def delete_investment(request: Request, inv_id: UUID) -> dict:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        await uow._session.execute(
            update(InvestmentRow).where(InvestmentRow.id == inv_id).values(status="deleted")
        )
        await uow.commit()
    return {"status": "deleted"}


# --- Budget Targets ---

@router.get("/budgets", response_model=list[BudgetTargetOut])
async def list_budgets(request: Request) -> list[BudgetTargetOut]:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        rows = (await uow._session.execute(select(BudgetTargetRow))).scalars().all()
    return [BudgetTargetOut(id=r.id, category=r.category, monthly_limit=float(r.monthly_limit), currency=r.currency) for r in rows]


@router.post("/budgets", response_model=BudgetTargetOut)
async def set_budget(request: Request, payload: BudgetTargetIn) -> BudgetTargetOut:
    """Set or update a monthly budget for a category."""
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        existing = (await uow._session.execute(
            select(BudgetTargetRow).where(BudgetTargetRow.category == payload.category)
        )).scalar_one_or_none()
        if existing:
            await uow._session.execute(
                update(BudgetTargetRow).where(BudgetTargetRow.id == existing.id)
                .values(monthly_limit=Decimal(str(payload.monthly_limit)), currency=payload.currency)
            )
            await uow.commit()
            return BudgetTargetOut(id=existing.id, category=payload.category, monthly_limit=payload.monthly_limit, currency=payload.currency)
        bid = new_id()
        uow._session.add(BudgetTargetRow(
            id=bid, category=payload.category,
            monthly_limit=Decimal(str(payload.monthly_limit)), currency=payload.currency,
        ))
        await uow.commit()
    return BudgetTargetOut(id=bid, category=payload.category, monthly_limit=payload.monthly_limit, currency=payload.currency)


@router.delete("/budgets/{category}")
async def delete_budget(request: Request, category: str) -> dict:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        await uow._session.execute(
            update(BudgetTargetRow).where(BudgetTargetRow.category == category)
        )
        from sqlalchemy import delete as sa_delete
        await uow._session.execute(
            sa_delete(BudgetTargetRow).where(BudgetTargetRow.category == category)
        )
        await uow.commit()
    return {"status": "deleted"}


# --- Manual Entry (cash income/expense) ---

class ManualEntryRequest(BaseModel):
    direction: str  # "income" or "expense"
    amount: float
    currency: str = "CLP"
    category: str = "other"
    description: str
    date: str | None = None  # ISO date, defaults to today


@router.post("/manual-entry")
async def create_manual_entry(request: Request, payload: ManualEntryRequest) -> dict:
    """Create an income or expense manually (e.g. cash payments)."""
    entry_date = datetime.now(UTC)
    if payload.date:
        try:
            entry_date = datetime.fromisoformat(payload.date).replace(tzinfo=UTC)
        except ValueError:
            pass

    note_id = new_id()
    entry_id = new_id()

    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        note_type = "income" if payload.direction == "income" else "expense"
        uow._session.add(NoteRow(
            id=note_id,
            title=f"{payload.description} — {payload.amount} {payload.currency}",
            body=f"Manual {note_type} entry",
            note_type=note_type,
            status="active",
        ))
        await uow._session.flush()

        if payload.direction == "income":
            uow._session.add(IncomeRow(
                id=entry_id,
                note_id=note_id,
                amount=Decimal(str(payload.amount)),
                currency=payload.currency,
                income_category=payload.category,
                description=payload.description,
                source=payload.description,
                received_at=entry_date,
            ))
        else:
            uow._session.add(ExpenseRow(
                id=entry_id,
                note_id=note_id,
                amount=Decimal(str(payload.amount)),
                currency=payload.currency,
                expense_category=payload.category,
                description=payload.description,
            ))
        await uow.commit()

    return {"id": str(entry_id), "kind": note_type, "status": "created"}


# --- Payment Reminders ---

class PaymentReminder(BaseModel):
    debt_id: UUID
    creditor: str
    description: str | None
    amount: float
    currency: str
    due_day: int
    due_date: str  # ISO date of the next due date
    days_until: int
    status: str  # "overdue", "due_today", "upcoming"


@router.get("/reminders", response_model=list[PaymentReminder])
async def payment_reminders(request: Request, days_ahead: int = 7) -> list[PaymentReminder]:
    """Return active debts with payments due within the next N days."""
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        rows = (await uow._session.execute(
            select(DebtRow).where(
                DebtRow.status == "active",
                DebtRow.due_day.isnot(None),
                DebtRow.monthly_payment.isnot(None),
            )
        )).scalars().all()

    today = datetime.now(UTC).date()
    reminders = []
    for d in rows:
        # Calculate next due date
        due_this_month = today.replace(day=min(d.due_day, 28))
        if due_this_month < today:
            # Already passed this month — check if it was recent (overdue window: 3 days)
            days_since = (today - due_this_month).days
            if days_since <= 3:
                reminders.append(PaymentReminder(
                    debt_id=d.id, creditor=d.creditor, description=d.description,
                    amount=float(d.monthly_payment), currency=d.currency,
                    due_day=d.due_day,
                    due_date=due_this_month.isoformat(),
                    days_until=-days_since,
                    status="overdue",
                ))
            # Also show next month
            next_month = today.month + 1
            next_year = today.year
            if next_month > 12:
                next_month = 1
                next_year += 1
            next_due = today.replace(year=next_year, month=next_month, day=min(d.due_day, 28))
            days_until = (next_due - today).days
            if days_until <= days_ahead:
                reminders.append(PaymentReminder(
                    debt_id=d.id, creditor=d.creditor, description=d.description,
                    amount=float(d.monthly_payment), currency=d.currency,
                    due_day=d.due_day,
                    due_date=next_due.isoformat(),
                    days_until=days_until,
                    status="upcoming",
                ))
        else:
            days_until = (due_this_month - today).days
            if days_until <= days_ahead:
                status = "due_today" if days_until == 0 else "upcoming"
                reminders.append(PaymentReminder(
                    debt_id=d.id, creditor=d.creditor, description=d.description,
                    amount=float(d.monthly_payment), currency=d.currency,
                    due_day=d.due_day,
                    due_date=due_this_month.isoformat(),
                    days_until=days_until,
                    status=status,
                ))

    reminders.sort(key=lambda r: r.days_until)
    return reminders


# --- Financial Insights ---

class InsightQuestion(BaseModel):
    question: str
    deep: bool = False


@router.post("/insights")
async def ask_finance(request: Request, payload: InsightQuestion) -> dict:
    """Ask a natural language question about your finances.

    Set deep=true for detailed financial plans using gpt-5.4.
    """
    insights = request.app.state.finance_insights
    return await insights.ask(payload.question, deep=payload.deep)


# --- Financial Overview ---

@router.get("/overview", response_model=FinancialOverview)
async def financial_overview(
    request: Request,
    year: int | None = None,
    month: int | None = None,
) -> FinancialOverview:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        has_month_filter = year is not None and month is not None

        if has_month_filter:
            # Monthly view: query bank_transactions by transaction_date (the
            # real date from the bank), not ExpenseRow.created_at (approve date).
            _, last_day = calendar.monthrange(year, month)
            start = datetime(year, month, 1, tzinfo=UTC)
            end = datetime(year, month, last_day, 23, 59, 59, tzinfo=UTC)
            date_filter = and_(
                BankTransactionRow.transaction_date >= start,
                BankTransactionRow.transaction_date <= end,
                BankTransactionRow.status == "approved",
            )

            # Expenses (debits)
            exp_rows = (await uow._session.execute(
                select(BankTransactionRow.category, func.sum(BankTransactionRow.amount))
                .where(date_filter, BankTransactionRow.direction == "debit")
                .group_by(BankTransactionRow.category)
            )).all()
            expenses_by_category = {(r[0] or "other"): float(r[1]) for r in exp_rows}

            # Incomes (credits)
            inc_rows = (await uow._session.execute(
                select(BankTransactionRow.category, func.sum(BankTransactionRow.amount))
                .where(date_filter, BankTransactionRow.direction == "credit")
                .group_by(BankTransactionRow.category)
            )).all()
            incomes_by_category = {(r[0] or "other"): float(r[1]) for r in inc_rows}

            # Also include manual entries (no bank tx) by created_at
            manual_exp_rows = (await uow._session.execute(
                select(ExpenseRow.expense_category, func.sum(ExpenseRow.amount))
                .where(
                    ExpenseRow.created_at >= start,
                    ExpenseRow.created_at <= end,
                    ~ExpenseRow.id.in_(
                        select(BankTransactionRow.expense_id)
                        .where(BankTransactionRow.expense_id.isnot(None))
                    ),
                )
                .group_by(ExpenseRow.expense_category)
            )).all()
            for cat, amt in manual_exp_rows:
                expenses_by_category[cat] = expenses_by_category.get(cat, 0) + float(amt)

            manual_inc_rows = (await uow._session.execute(
                select(IncomeRow.income_category, func.sum(IncomeRow.amount))
                .where(
                    IncomeRow.created_at >= start,
                    IncomeRow.created_at <= end,
                    ~IncomeRow.id.in_(
                        select(BankTransactionRow.income_id)
                        .where(BankTransactionRow.income_id.isnot(None))
                    ),
                )
                .group_by(IncomeRow.income_category)
            )).all()
            for cat, amt in manual_inc_rows:
                incomes_by_category[cat] = incomes_by_category.get(cat, 0) + float(amt)

        else:
            # All-time view: use materialized ExpenseRow/IncomeRow tables
            exp_cat_rows = (await uow._session.execute(
                select(ExpenseRow.expense_category, func.sum(ExpenseRow.amount))
                .group_by(ExpenseRow.expense_category)
            )).all()
            expenses_by_category = {r[0]: float(r[1]) for r in exp_cat_rows}

            inc_cat_rows = (await uow._session.execute(
                select(IncomeRow.income_category, func.sum(IncomeRow.amount))
                .group_by(IncomeRow.income_category)
            )).all()
            incomes_by_category = {r[0]: float(r[1]) for r in inc_cat_rows}

        total_expenses = sum(
            v for k, v in expenses_by_category.items() if k not in _EXCLUDED_EXPENSE_CATS
        )
        total_incomes = sum(
            v for k, v in incomes_by_category.items() if k not in _TRANSFER_INCOME_CATS
        )

        net_cashflow = total_incomes - total_expenses

        # Debts
        debt_rows = (await uow._session.execute(
            select(DebtRow).where(DebtRow.status == "active")
        )).scalars().all()
        total_debt = sum(float(d.total_amount) for d in debt_rows)
        total_remaining = sum(float(d.remaining_amount) for d in debt_rows)
        monthly_payments = sum(float(d.monthly_payment or 0) for d in debt_rows)

        # Subscriptions (normalize to monthly)
        sub_rows = (await uow._session.execute(
            select(SubscriptionRow).where(SubscriptionRow.status == "active")
        )).scalars().all()
        total_subs_monthly = sum(
            float(s.amount) / 12 if s.billing_cycle == "yearly"
            else float(s.amount) * 4.33 if s.billing_cycle == "weekly"
            else float(s.amount)
            for s in sub_rows
        )

        # Investments
        inv_rows = (await uow._session.execute(
            select(InvestmentRow).where(InvestmentRow.status == "active")
        )).scalars().all()
        total_invested = sum(float(i.initial_amount) for i in inv_rows)
        total_value = sum(float(i.current_value) for i in inv_rows)
        roi = round((total_value - total_invested) / total_invested * 100, 2) if total_invested > 0 else 0

        # Budget targets
        budget_rows = (await uow._session.execute(
            select(BudgetTargetRow)
        )).scalars().all()
        budgets = {r.category: float(r.monthly_limit) for r in budget_rows}

    return FinancialOverview(
        total_expenses=total_expenses,
        expenses_by_category=expenses_by_category,
        total_incomes=total_incomes,
        incomes_by_category=incomes_by_category,
        net_cashflow=net_cashflow,
        total_debt=total_debt,
        total_debt_remaining=total_remaining,
        monthly_debt_payments=monthly_payments,
        total_subscriptions_monthly=round(total_subs_monthly, 2),
        total_invested=total_invested,
        total_investment_value=total_value,
        investment_roi_percent=roi,
        net_worth_estimate=total_value - total_remaining,
        budgets=budgets,
    )
