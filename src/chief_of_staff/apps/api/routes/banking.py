from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from uuid import UUID

import httpx
import structlog
from fastapi import APIRouter, Request
from pydantic import BaseModel
from sqlalchemy import desc, select, update

from chief_of_staff.domain.models.base import new_id
from chief_of_staff.infra.banking.gocardless import GC_BASE_URL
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
    amount: float
    currency: str
    description: str | None
    merchant: str | None
    transaction_date: datetime
    direction: str
    category: str | None
    status: str


class LinkFintocRequest(BaseModel):
    link_token: str
    institution_name: str  # banco_chile | itau | etc


class CreateGCRequisitionRequest(BaseModel):
    institution_id: str  # e.g. "N26_NTSBDEB1"
    redirect_url: str = "http://localhost:8000/finance.html"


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


# ── GoCardless flow: create requisition, user completes auth, then confirm ──

@router.post("/gocardless/requisition")
async def create_gc_requisition(request: Request, payload: CreateGCRequisitionRequest) -> dict:
    """Create a GoCardless requisition. Returns a link URL for user to authenticate."""
    settings = request.app.state.settings

    # Get token
    from chief_of_staff.infra.banking.gocardless import GoCardlessAdapter
    adapter = GoCardlessAdapter(
        secret_id=settings.gocardless_secret_id.get_secret_value(),
        secret_key=settings.gocardless_secret_key.get_secret_value(),
    )
    token = await adapter._get_token()

    async with httpx.AsyncClient(timeout=30.0) as client:
        # Create end user agreement
        agreement_r = await client.post(
            f"{GC_BASE_URL}/agreements/enduser/",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={
                "institution_id": payload.institution_id,
                "max_historical_days": 90,
                "access_valid_for_days": 90,
                "access_scope": ["balances", "details", "transactions"],
            },
        )
        agreement_r.raise_for_status()
        agreement = agreement_r.json()

        # Create requisition
        req_r = await client.post(
            f"{GC_BASE_URL}/requisitions/",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={
                "redirect": payload.redirect_url,
                "institution_id": payload.institution_id,
                "agreement": agreement["id"],
                "reference": f"cos-{new_id().hex[:8]}",
                "user_language": "EN",
            },
        )
        req_r.raise_for_status()
        req = req_r.json()

    return {
        "requisition_id": req["id"],
        "link": req["link"],
        "agreement_id": agreement["id"],
    }


@router.post("/gocardless/confirm/{requisition_id}")
async def confirm_gc_requisition(request: Request, requisition_id: str) -> dict:
    """After user completes GoCardless auth, confirm and pull accounts."""
    settings = request.app.state.settings
    from chief_of_staff.infra.banking.gocardless import GoCardlessAdapter

    adapter = GoCardlessAdapter(
        secret_id=settings.gocardless_secret_id.get_secret_value(),
        secret_key=settings.gocardless_secret_key.get_secret_value(),
    )

    try:
        accounts = await adapter.list_accounts(requisition_id)
    except Exception as e:
        logger.exception("gc_confirm_failed")
        return {"error": str(e)}

    saved = []
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        for acc in accounts:
            existing = (await uow._session.execute(
                select(BankAccountRow).where(
                    BankAccountRow.provider == "gocardless",
                    BankAccountRow.external_id == acc.external_id,
                )
            )).scalar_one_or_none()
            if existing:
                await uow._session.execute(
                    update(BankAccountRow)
                    .where(BankAccountRow.id == existing.id)
                    .values(credentials_ref=requisition_id, current_balance=acc.current_balance)
                )
                saved.append(str(existing.id))
            else:
                acc_id = new_id()
                uow._session.add(BankAccountRow(
                    id=acc_id,
                    provider="gocardless",
                    external_id=acc.external_id,
                    institution=acc.institution or "N26",
                    account_name=acc.account_name,
                    account_type=acc.account_type,
                    currency=acc.currency,
                    current_balance=acc.current_balance,
                    credentials_ref=requisition_id,
                ))
                saved.append(str(acc_id))
        await uow.commit()

    return {"linked": saved, "count": len(saved)}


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
) -> list[TransactionOut]:
    uow = SQLAlchemyUnitOfWork(request.app.state.session_factory)
    async with uow:
        stmt = select(BankTransactionRow).order_by(desc(BankTransactionRow.transaction_date)).limit(limit)
        if status:
            stmt = stmt.where(BankTransactionRow.status == status)
        rows = (await uow._session.execute(stmt)).scalars().all()
    return [
        TransactionOut(
            id=r.id, account_id=r.account_id,
            amount=float(r.amount), currency=r.currency,
            description=r.description, merchant=r.merchant,
            transaction_date=r.transaction_date, direction=r.direction,
            category=r.category, status=r.status,
        )
        for r in rows
    ]


@router.patch("/transactions/{tx_id}/approve")
async def approve_tx(request: Request, tx_id: UUID) -> dict:
    bank_sync = request.app.state.bank_sync
    return await bank_sync.approve_transaction(tx_id)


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
