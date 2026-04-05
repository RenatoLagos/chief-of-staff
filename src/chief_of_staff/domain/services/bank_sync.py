"""BankSyncService — orchestrates pulling transactions, dedup, auto-categorization."""
from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import structlog
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from chief_of_staff.domain.models.base import EntityId, new_id
from chief_of_staff.domain.models.transaction import BankTransaction
from chief_of_staff.domain.ports.llm import LLMResponse
from chief_of_staff.infra.database.orm import (
    BankAccountRow,
    BankTransactionRow,
    ExpenseRow,
)
from chief_of_staff.infra.database.repositories.unit_of_work import SQLAlchemyUnitOfWork

logger = structlog.get_logger()


CATEGORIZER_SYSTEM = """\
You are an expense categorizer. Given a bank transaction (merchant + description + amount), categorize it.

Categories:
- food: restaurants, groceries, cafes, delivery
- transport: uber, gas, public transport, parking
- rent: rent, housing payments
- health: medical, pharmacy, gym, fitness
- entertainment: movies, concerts, games, subscriptions like Netflix/Spotify
- subscriptions: SaaS, cloud services, software
- utilities: electricity, internet, water, gas, phone
- shopping: clothes, amazon, retail
- income: salary, refunds, transfers IN
- transfer: internal transfers, payments between own accounts
- other: anything else

Respond ONLY with JSON:
{"category": "...", "confidence": 0.0-1.0, "clean_merchant": "normalized merchant name"}
"""


class BankSyncService:
    """Coordinates bank data providers, dedup, and auto-categorization."""

    def __init__(
        self,
        session_factory: async_sessionmaker,
        providers: dict[str, Any],
        categorizer_llm: Any,
    ) -> None:
        self._sf = session_factory
        self._providers = providers
        self._llm = categorizer_llm

    async def sync_account(self, account_id: EntityId) -> dict[str, int]:
        """Sync transactions for a bank account. Returns counts."""
        async with SQLAlchemyUnitOfWork(self._sf) as uow:
            acc = (await uow._session.execute(
                select(BankAccountRow).where(BankAccountRow.id == account_id)
            )).scalar_one_or_none()
            if not acc:
                return {"error": "account not found"}

        provider = self._providers.get(acc.provider)
        if not provider:
            logger.warning("provider_not_configured", provider=acc.provider)
            return {"error": f"provider {acc.provider} not configured"}

        # Determine since date (last sync or 30 days back)
        since = None
        if acc.last_synced_at:
            since = acc.last_synced_at.isoformat()

        try:
            transactions = await provider.fetch_transactions(
                credentials_ref=acc.credentials_ref,
                account_external_id=acc.external_id,
                since=since,
            )
        except Exception:
            logger.exception("fetch_transactions_failed", account_id=str(account_id))
            return {"error": "fetch failed"}

        logger.info("fetched_transactions", account_id=str(account_id), count=len(transactions))

        result = await self._persist_new_transactions(account_id, transactions)

        # Update last_synced_at
        async with SQLAlchemyUnitOfWork(self._sf) as uow:
            await uow._session.execute(
                update(BankAccountRow)
                .where(BankAccountRow.id == account_id)
                .values(last_synced_at=datetime.now(UTC))
            )
            await uow.commit()

        logger.info("sync_complete", account_id=str(account_id), **result)
        return result

    async def import_transactions(
        self, account_id: EntityId, transactions: list[BankTransaction]
    ) -> dict[str, int]:
        """Import pre-parsed transactions (e.g. from CSV) with dedup + categorization.

        Unlike sync_account this does not call a provider — transactions are supplied
        by the caller. Updates last_synced_at on success.
        """
        async with SQLAlchemyUnitOfWork(self._sf) as uow:
            acc = (await uow._session.execute(
                select(BankAccountRow).where(BankAccountRow.id == account_id)
            )).scalar_one_or_none()
            if not acc:
                return {"error": "account not found"}

        result = await self._persist_new_transactions(account_id, transactions)

        async with SQLAlchemyUnitOfWork(self._sf) as uow:
            await uow._session.execute(
                update(BankAccountRow)
                .where(BankAccountRow.id == account_id)
                .values(last_synced_at=datetime.now(UTC))
            )
            await uow.commit()

        logger.info("import_complete", account_id=str(account_id), **result)
        return result

    async def _persist_new_transactions(
        self, account_id: EntityId, transactions: list[BankTransaction]
    ) -> dict[str, int]:
        """Dedup by (account_id, external_id), categorize via LLM, insert new rows."""
        new_count = 0
        skipped_count = 0

        for tx in transactions:
            async with SQLAlchemyUnitOfWork(self._sf) as uow:
                existing = (await uow._session.execute(
                    select(BankTransactionRow).where(
                        BankTransactionRow.account_id == account_id,
                        BankTransactionRow.external_id == tx.external_id,
                    )
                )).scalar_one_or_none()
                if existing:
                    skipped_count += 1
                    continue

                category, clean_merchant = await self._categorize(tx)

                uow._session.add(BankTransactionRow(
                    id=new_id(),
                    account_id=account_id,
                    external_id=tx.external_id,
                    amount=tx.amount,
                    currency=tx.currency,
                    description=tx.description,
                    merchant=clean_merchant or tx.merchant,
                    transaction_date=tx.transaction_date,
                    direction=tx.direction.value,
                    raw_payload=tx.raw_payload,
                    category=category,
                    status="pending_review",
                ))
                await uow.commit()
                new_count += 1

        return {"new": new_count, "skipped": skipped_count}

    async def _categorize(self, tx: BankTransaction) -> tuple[str, str | None]:
        """Categorize a transaction using the LLM. Returns (category, clean_merchant).

        clean_merchant is returned as None when the LLM can't identify one — we
        strip out sentinel values like "unknown"/"n/a" so the caller's fallback
        chain (clean_merchant -> tx.merchant -> tx.description) actually works.
        """
        prompt = (
            f"Merchant: {tx.merchant or 'unknown'}\n"
            f"Description: {tx.description or ''}\n"
            f"Amount: {tx.amount} {tx.currency}\n"
            f"Direction: {tx.direction.value}"
        )

        try:
            response: LLMResponse = await self._llm.generate(
                prompt=prompt,
                system=CATEGORIZER_SYSTEM,
                max_tokens=100,
                temperature=0.0,
            )
            content = response.content.strip()
            if content.startswith("```"):
                content = content.split("\n", 1)[1].rsplit("```", 1)[0].strip()
            parsed = json.loads(content)
            clean_merchant = parsed.get("clean_merchant")
            if isinstance(clean_merchant, str):
                normalized = clean_merchant.strip().lower()
                if normalized in ("", "unknown", "n/a", "na", "none", "null", "transaction"):
                    clean_merchant = None
                else:
                    clean_merchant = clean_merchant.strip()
            else:
                clean_merchant = None
            return parsed.get("category", "other"), clean_merchant
        except Exception:
            logger.exception("categorize_failed")
            return "other", None

    async def approve_transaction(self, tx_id: EntityId) -> dict:
        """Approve a bank transaction and create a corresponding expense."""
        async with SQLAlchemyUnitOfWork(self._sf) as uow:
            tx = (await uow._session.execute(
                select(BankTransactionRow).where(BankTransactionRow.id == tx_id)
            )).scalar_one_or_none()
            if not tx or tx.direction != "debit":
                return {"error": "invalid transaction"}

            # Create expense linked to a placeholder note
            from chief_of_staff.infra.database.orm import NoteRow
            note_id = new_id()
            uow._session.add(NoteRow(
                id=note_id,
                title=f"{tx.merchant or 'Transaction'} — {tx.amount} {tx.currency}",
                body=tx.description or "",
                note_type="expense",
                status="active",
            ))

            expense_id = new_id()
            uow._session.add(ExpenseRow(
                id=expense_id,
                note_id=note_id,
                amount=tx.amount,
                currency=tx.currency,
                expense_category=tx.category or "other",
                description=tx.merchant or tx.description,
            ))

            await uow._session.execute(
                update(BankTransactionRow)
                .where(BankTransactionRow.id == tx_id)
                .values(status="approved", expense_id=expense_id)
            )
            await uow.commit()

        return {"expense_id": str(expense_id), "status": "approved"}

    async def reject_transaction(self, tx_id: EntityId) -> dict:
        async with SQLAlchemyUnitOfWork(self._sf) as uow:
            await uow._session.execute(
                update(BankTransactionRow)
                .where(BankTransactionRow.id == tx_id)
                .values(status="rejected")
            )
            await uow.commit()
        return {"status": "rejected"}
