from __future__ import annotations

import calendar
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import structlog
from fastapi import APIRouter, Request, UploadFile
from pydantic import BaseModel
from sqlalchemy import and_, desc, select, update

from chief_of_staff.domain.models.base import new_id
from chief_of_staff.domain.services.bank_sync import EXPENSE_CATEGORIES, INCOME_CATEGORIES
from chief_of_staff.infra.banking.n26_csv import parse_n26_csv
from chief_of_staff.infra.database.orm import BankAccountRow, BankTransactionRow
from chief_of_staff.infra.database.repositories.unit_of_work import SQLAlchemyUnitOfWork

logger = structlog.get_logger()

router = APIRouter(prefix="/api/banking", tags=["banking"])


# ── Schemas ──────────────────────────────────────────────────────────────

class AccountOut(BaseModel):
    id: UUID
    provider: str
    institution: str
    account_name: str
    currency: str
    current_balance: float | None
    status: str
    last_synced_at: datetime | None


class TransactionOut(BaseModel):
    id: UUID
    account_id: UUID
    account_institution: str
    account_name: str
    amount: float
    currency: str
    description: str | None
    merchant: str | None
    transaction_date: datetime
    direction: str
    category: str | None
    status: str
    raw_payload: dict | None


class LinkFintocRequest(BaseModel):
    link_token: str
    institution_name: str  # banco_chile | itau | etc


class CreateManualAccountRequest(BaseModel):
    institution: str
    account_name: str
    currency: str = "EUR"


class ApproveTransactionRequest(BaseModel):
    category: str | None = None


# ── Taxonomy ──────────────────────────────────────────────────────────────

@router.get("/categories")
async def list_categories() -> dict:
    """Return the expense + income taxonomies for the pending-review UI."""
    return {"expense": list(EXPENSE_CATEGORIES), "income": list(INCOME_CATEGORIES)}


# ── List accounts ──────────────────────────────────────────────────────────

@router.get("/accounts", response_model=list[AccountOut])
async def list_accounts(request: Request) -> list[AccountOut]:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        rows = (await uow._session.execute(
            select(BankAccountRow).where(BankAccountRow.status == "active")
            .order_by(desc(BankAccountRow.created_at))
        )).scalars().all()
    return [
        AccountOut(
            id=r.id, provider=r.provider, institution=r.institution,
            account_name=r.account_name, currency=r.currency,
            current_balance=float(r.current_balance) if r.current_balance else None,
            status=r.status, last_synced_at=r.last_synced_at,
        )
        for r in rows
    ]


# ── Fintoc link: user creates link_token via Fintoc widget, passes it here ──

@router.post("/fintoc/link")
async def link_fintoc(request: Request, payload: LinkFintocRequest) -> dict:
    """Link a Fintoc account. User obtains link_token from Fintoc Connect widget."""
    settings = request.app.state.settings
    from chief_of_staff.infra.banking.fintoc import FintocAdapter

    adapter = FintocAdapter(api_key=settings.fintoc_api_key.get_secret_value())

    try:
        accounts = await adapter.list_accounts(payload.link_token)
    except Exception as e:
        logger.exception("fintoc_link_failed")
        return {"error": str(e)}

    saved = []
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        for acc in accounts:
            # Upsert: check if already exists
            existing = (await uow._session.execute(
                select(BankAccountRow).where(
                    BankAccountRow.provider == "fintoc",
                    BankAccountRow.external_id == acc.external_id,
                )
            )).scalar_one_or_none()
            if existing:
                await uow._session.execute(
                    update(BankAccountRow)
                    .where(BankAccountRow.id == existing.id)
                    .values(credentials_ref=payload.link_token, current_balance=acc.current_balance)
                )
                saved.append(str(existing.id))
            else:
                acc_id = new_id()
                uow._session.add(BankAccountRow(
                    id=acc_id,
                    provider="fintoc",
                    external_id=acc.external_id,
                    institution=acc.institution or payload.institution_name,
                    account_name=acc.account_name,
                    account_type=acc.account_type,
                    currency=acc.currency,
                    current_balance=acc.current_balance,
                    credentials_ref=payload.link_token,
                ))
                saved.append(str(acc_id))
        await uow.commit()

    return {"linked": saved, "count": len(saved)}


# ── N26 Email link: auto-create account backed by Gmail email parser ──────

@router.post("/n26-email/link")
async def link_n26_email(request: Request) -> dict:
    """Create (or reactivate) the N26 Email account.

    No user input needed — Gmail credentials come from .env.
    The adapter reads noreply@n26.com emails automatically on sync.
    """
    gmail_client = getattr(request.app.state, "gmail_client", None)
    if not gmail_client:
        return {"error": "Gmail credentials not configured. Add GMAIL_CLIENT_ID, GMAIL_CLIENT_SECRET, and GMAIL_REFRESH_TOKEN to .env"}

    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        # Check if already exists (even if inactive — reactivate it)
        existing = (await uow._session.execute(
            select(BankAccountRow).where(
                BankAccountRow.provider == "n26_email",
                BankAccountRow.external_id == "n26-email-primary",
            )
        )).scalar_one_or_none()

        if existing:
            if existing.status == "inactive":
                await uow._session.execute(
                    update(BankAccountRow)
                    .where(BankAccountRow.id == existing.id)
                    .values(status="active")
                )
                await uow.commit()
                return {"id": str(existing.id), "status": "reactivated"}
            return {"id": str(existing.id), "status": "already_linked"}

        acc_id = new_id()
        uow._session.add(BankAccountRow(
            id=acc_id,
            provider="n26_email",
            external_id="n26-email-primary",
            institution="N26",
            account_name="N26 (Email)",
            account_type="checking",
            currency="EUR",
            current_balance=None,
            credentials_ref="gmail-oauth",
        ))
        await uow.commit()

    # Trigger initial sync
    try:
        result = await request.app.state.bank_sync.sync_account(acc_id)
        logger.info("n26_email_initial_sync", account_id=str(acc_id), **result)
        return {"id": str(acc_id), "status": "linked", "initial_sync": result}
    except Exception:
        logger.exception("n26_email_initial_sync_failed")
        return {"id": str(acc_id), "status": "linked", "initial_sync": {"error": "sync failed, will retry on next auto-sync"}}


# ── Manual accounts (CSV import flow) ─────────────────────────────────────

@router.post("/accounts/manual")
async def create_manual_account(request: Request, payload: CreateManualAccountRequest) -> dict:
    """Create a manual account for CSV imports (e.g. N26).

    No provider API is called. The account is a container the user uploads
    CSV exports against.
    """
    acc_id = new_id()
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        uow._session.add(BankAccountRow(
            id=acc_id,
            provider="csv",
            external_id=f"manual-{acc_id.hex[:12]}",
            institution=payload.institution,
            account_name=payload.account_name,
            account_type=None,
            currency=payload.currency,
            current_balance=None,
            credentials_ref=None,
        ))
        await uow.commit()
    return {"id": str(acc_id), "status": "created"}


@router.post("/accounts/{account_id}/import-csv")
async def import_csv(request: Request, account_id: UUID, file: UploadFile) -> dict:
    """Upload a CSV export and import its transactions into the given account.

    Currently supports N26 CSV format. Dedup is handled by the service layer
    via deterministic hashes, so re-uploading the same file is a no-op.
    """
    content = await file.read()
    try:
        transactions = parse_n26_csv(content, account_id)
    except ValueError as e:
        logger.warning("csv_parse_failed", account_id=str(account_id), error=str(e))
        return {"error": str(e)}
    except Exception as e:
        logger.exception("csv_parse_error", account_id=str(account_id))
        return {"error": f"failed to parse CSV: {e}"}

    if not transactions:
        return {"new": 0, "skipped": 0, "parsed": 0}

    bank_sync = request.app.state.bank_sync
    result = await bank_sync.import_transactions(account_id, transactions)
    return {"parsed": len(transactions), **result}


# ── Sync ──────────────────────────────────────────────────────────────────

@router.post("/accounts/{account_id}/sync")
async def sync_account(request: Request, account_id: UUID) -> dict:
    bank_sync = request.app.state.bank_sync
    return await bank_sync.sync_account(account_id)


@router.post("/sync-all")
async def sync_all(request: Request) -> dict:
    """Sync all active accounts."""
    bank_sync = request.app.state.bank_sync
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        rows = (await uow._session.execute(
            select(BankAccountRow).where(BankAccountRow.status == "active")
        )).scalars().all()
        account_ids = [r.id for r in rows]

    results = {}
    for acc_id in account_ids:
        results[str(acc_id)] = await bank_sync.sync_account(acc_id)
    return {"synced": len(account_ids), "results": results}


# ── Rename account ────────────────────────────────────────────────────────

class RenameAccountRequest(BaseModel):
    institution: str | None = None
    account_name: str | None = None


@router.patch("/accounts/{account_id}/rename")
async def rename_account(request: Request, account_id: UUID, payload: RenameAccountRequest) -> dict:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        values: dict = {}
        if payload.institution:
            values["institution"] = payload.institution
        if payload.account_name:
            values["account_name"] = payload.account_name
        if not values:
            return {"error": "nothing to update"}
        await uow._session.execute(
            update(BankAccountRow).where(BankAccountRow.id == account_id).values(**values)
        )
        await uow.commit()
    return {"status": "updated", **values}


# ── Transactions ──────────────────────────────────────────────────────────

@router.get("/transactions", response_model=list[TransactionOut])
async def list_transactions(
    request: Request,
    status: str | None = "pending_review",
    limit: int = 100,
    year: int | None = None,
    month: int | None = None,
) -> list[TransactionOut]:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        stmt = (
            select(BankTransactionRow, BankAccountRow)
            .join(BankAccountRow, BankAccountRow.id == BankTransactionRow.account_id)
            .order_by(desc(BankTransactionRow.transaction_date))
            .limit(limit)
        )
        if status:
            stmt = stmt.where(BankTransactionRow.status == status)
        if year and month:
            _, last_day = calendar.monthrange(year, month)
            start = datetime(year, month, 1, tzinfo=UTC)
            end = datetime(year, month, last_day, 23, 59, 59, tzinfo=UTC)
            stmt = stmt.where(and_(
                BankTransactionRow.transaction_date >= start,
                BankTransactionRow.transaction_date <= end,
            ))
        rows = (await uow._session.execute(stmt)).all()
    return [
        TransactionOut(
            id=tx.id, account_id=tx.account_id,
            account_institution=acc.institution, account_name=acc.account_name,
            amount=float(tx.amount), currency=tx.currency,
            description=tx.description, merchant=tx.merchant,
            transaction_date=tx.transaction_date, direction=tx.direction,
            category=tx.category, status=tx.status,
            raw_payload=tx.raw_payload,
        )
        for tx, acc in rows
    ]


@router.patch("/transactions/{tx_id}/approve")
async def approve_tx(request: Request, tx_id: UUID) -> dict:
    bank_sync = request.app.state.bank_sync
    category_override = None
    try:
        body = await request.json()
        category_override = body.get("category") if isinstance(body, dict) else None
    except Exception:
        pass
    return await bank_sync.approve_transaction(tx_id, category_override=category_override)


@router.patch("/transactions/{tx_id}/revert")
async def revert_tx(request: Request, tx_id: UUID) -> dict:
    """Undo an approval: delete linked Expense/Income, return to pending_review."""
    bank_sync = request.app.state.bank_sync
    return await bank_sync.revert_transaction(tx_id)


@router.patch("/transactions/{tx_id}/reject")
async def reject_tx(request: Request, tx_id: UUID) -> dict:
    bank_sync = request.app.state.bank_sync
    return await bank_sync.reject_transaction(tx_id)


@router.delete("/accounts/{account_id}")
async def delete_account(request: Request, account_id: UUID) -> dict:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        await uow._session.execute(
            update(BankAccountRow).where(BankAccountRow.id == account_id).values(status="inactive")
        )
        await uow.commit()
    return {"status": "inactive"}
