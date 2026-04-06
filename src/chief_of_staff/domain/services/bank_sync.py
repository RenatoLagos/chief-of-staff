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
from chief_of_staff.domain.models.transaction import BankTransaction, TransactionDirection
from chief_of_staff.domain.ports.llm import LLMResponse
from chief_of_staff.infra.database.orm import (
    BankAccountRow,
    BankTransactionRow,
    DebtRow,
    ExpenseRow,
    IncomeRow,
    MerchantRuleRow,
)
from chief_of_staff.infra.database.repositories.unit_of_work import SQLAlchemyUnitOfWork

logger = structlog.get_logger()


EXPENSE_CATEGORIES = [
    "groceries", "dining", "housing", "utilities", "transport",
    "health", "fitness", "subscriptions", "entertainment",
    "shopping", "travel", "education", "gifts_donations",
    "taxes_fees", "debt_payment", "transfer_out", "other",
]

INCOME_CATEGORIES = [
    "salary", "freelance", "refund", "gift", "personal_loan",
    "investment_return", "rental", "transfer_in", "other",
]

EXPENSE_CATEGORIZER_SYSTEM = """\
You are an expense categorizer. Given an outgoing bank transaction (merchant + description + amount), pick exactly one category.

Categories (pick the MOST SPECIFIC one — do not default to 'other' unless truly nothing fits):
- groceries: supermarket, butcher, produce, market, grocery delivery (NOT restaurants)
- dining: restaurants, cafes, bars, food delivery apps (Uber Eats, Rappi), prepared food
- housing: rent, mortgage, HOA / expensas, property tax, home insurance
- utilities: electricity, water, gas, internet, phone / mobile
- transport: ride-share (Uber, Cabify), public transit, fuel / gas station, parking, tolls
- health: doctor, pharmacy, dentist, therapy, health insurance, hospital
- fitness: gym, sports club, personal trainer, supplements, workout gear
- subscriptions: RECURRING digital payments — Netflix, Spotify, YouTube Premium, SaaS, cloud, software licenses, ChatGPT, iCloud, domain, hosting. The question is "does this auto-renew?" — if yes, it's a subscription.
- entertainment: ONE-OFF entertainment purchases — cinema tickets, concerts, live events, console games, books, paid media. The question is "was this a one-time purchase?"
- shopping: clothes, electronics, home goods, general retail (Amazon, MercadoLibre), personal care
- travel: flights, hotels, Airbnb, trip-specific expenses
- education: courses, tuition, academic books, certifications, training
- gifts_donations: gifts given to others, charity, donations
- taxes_fees: income tax, bank fees, service charges, wire fees
- debt_payment: credit card interest/principal, loan installments, financing charges
- transfer_out: internal transfer to another of the user's own accounts (NOT a real expense — will be excluded from cashflow)
- other: anything that genuinely does not fit above

Respond ONLY with JSON:
{"category": "one_of_the_categories_above", "confidence": 0.0-1.0, "clean_merchant": "normalized merchant name or null"}
"""

INCOME_CATEGORIZER_SYSTEM = """\
You are an income categorizer. Given an incoming bank transaction (sender + description + amount), pick exactly one category.

Categories:
- salary: regular employment salary / wage / payroll
- freelance: self-employed invoice payments, consulting, contract work
- refund: returns, reimbursements, chargebacks, over-payments returned
- gift: money received from family, friends, personal gifts (no obligation to return)
- personal_loan: money lent to you by a person (you owe it back). NOT bank credit lines.
- investment_return: dividends, interest earned, capital gains, crypto proceeds
- rental: rental income from property or assets
- transfer_in: internal transfer from another of the user's own accounts (NOT a real income — will be excluded from cashflow)
- other: anything that genuinely does not fit above

Respond ONLY with JSON:
{"category": "one_of_the_categories_above", "confidence": 0.0-1.0, "clean_merchant": "normalized source name or null"}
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

    async def _check_merchant_rule(self, tx: BankTransaction) -> str | None:
        """Check if a saved merchant rule exists for this tx. Returns category or None."""
        if not tx.merchant:
            return None
        merchant_lower = tx.merchant.strip().lower()
        if not merchant_lower:
            return None
        async with SQLAlchemyUnitOfWork(self._sf) as uow:
            rule = (await uow._session.execute(
                select(MerchantRuleRow).where(
                    MerchantRuleRow.merchant_pattern == merchant_lower,
                    MerchantRuleRow.direction == tx.direction.value,
                )
            )).scalar_one_or_none()
            if rule:
                await uow._session.execute(
                    update(MerchantRuleRow)
                    .where(MerchantRuleRow.id == rule.id)
                    .values(hit_count=rule.hit_count + 1, updated_at=datetime.now(UTC))
                )
                await uow.commit()
                logger.info("merchant_rule_hit", merchant=tx.merchant, category=rule.category, hits=rule.hit_count + 1)
                return rule.category
        return None

    async def _save_merchant_rule(
        self, merchant: str | None, category: str, direction: str
    ) -> None:
        """Save or update a merchant → category mapping for future auto-categorization."""
        if not merchant:
            return
        merchant_lower = merchant.strip().lower()
        if not merchant_lower or merchant_lower in ("unknown", "transaction"):
            return
        async with SQLAlchemyUnitOfWork(self._sf) as uow:
            existing = (await uow._session.execute(
                select(MerchantRuleRow).where(
                    MerchantRuleRow.merchant_pattern == merchant_lower,
                    MerchantRuleRow.direction == direction,
                )
            )).scalar_one_or_none()
            if existing:
                if existing.category != category:
                    await uow._session.execute(
                        update(MerchantRuleRow)
                        .where(MerchantRuleRow.id == existing.id)
                        .values(category=category, updated_at=datetime.now(UTC))
                    )
                    logger.info("merchant_rule_updated", merchant=merchant_lower, old=existing.category, new=category)
            else:
                uow._session.add(MerchantRuleRow(
                    id=new_id(),
                    merchant_pattern=merchant_lower,
                    category=category,
                    direction=direction,
                ))
                logger.info("merchant_rule_created", merchant=merchant_lower, category=category)
            await uow.commit()

    async def _categorize(self, tx: BankTransaction) -> tuple[str, str | None]:
        """Categorize a transaction. Checks merchant rules first, falls back to LLM.

        Uses EXPENSE_CATEGORIZER_SYSTEM for debits and INCOME_CATEGORIZER_SYSTEM
        for credits — different taxonomies, different prompts, different default
        fallbacks. clean_merchant is returned as None when the LLM can't identify
        one — we strip sentinel values ("unknown"/"n/a"/etc) so the caller's
        fallback chain (clean_merchant -> tx.merchant -> tx.description) works.
        """
        # Fast path: check saved merchant rules before calling the LLM
        rule_category = await self._check_merchant_rule(tx)
        if rule_category:
            return rule_category, tx.merchant

        is_debit = tx.direction == TransactionDirection.DEBIT
        system_prompt = EXPENSE_CATEGORIZER_SYSTEM if is_debit else INCOME_CATEGORIZER_SYSTEM
        valid_cats = EXPENSE_CATEGORIES if is_debit else INCOME_CATEGORIES

        prompt = (
            f"Merchant / Source: {tx.merchant or 'unknown'}\n"
            f"Description: {tx.description or ''}\n"
            f"Amount: {tx.amount} {tx.currency}\n"
            f"Direction: {tx.direction.value}"
        )

        try:
            response: LLMResponse = await self._llm.generate(
                prompt=prompt,
                system=system_prompt,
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
            # Validate the LLM returned a category we actually know about —
            # otherwise fall back to 'other' so we never store garbage.
            category = parsed.get("category", "other")
            if category not in valid_cats:
                logger.warning("categorizer_unknown_category", got=category, direction=tx.direction.value)
                category = "other"
            return category, clean_merchant
        except Exception:
            logger.exception("categorize_failed")
            return "other", None

    async def approve_transaction(
        self, tx_id: EntityId, category_override: str | None = None
    ) -> dict:
        """Approve a bank transaction and materialize it as Expense or Income.

        Routes on direction: debits create ExpenseRow, credits create IncomeRow.
        If category_override is provided and valid for the direction, it wins
        over the LLM's stored category.
        """
        async with SQLAlchemyUnitOfWork(self._sf) as uow:
            tx = (await uow._session.execute(
                select(BankTransactionRow).where(BankTransactionRow.id == tx_id)
            )).scalar_one_or_none()
            if not tx:
                return {"error": "transaction not found"}
            if tx.direction not in ("debit", "credit"):
                return {"error": f"unknown direction: {tx.direction}"}

            is_debit = tx.direction == "debit"
            valid_cats = EXPENSE_CATEGORIES if is_debit else INCOME_CATEGORIES

            # Resolve final category: override (if valid) wins over LLM's guess.
            category = (tx.category or "other").strip()
            if category_override:
                override = category_override.strip()
                if override in valid_cats:
                    category = override
                else:
                    logger.warning(
                        "approve_invalid_category_override",
                        got=override, direction=tx.direction,
                    )
            if category not in valid_cats:
                category = "other"

            from chief_of_staff.infra.database.orm import NoteRow
            note_id = new_id()
            note_title = f"{tx.merchant or 'Transaction'} — {tx.amount} {tx.currency}"
            description_text = tx.merchant or tx.description

            if is_debit:
                uow._session.add(NoteRow(
                    id=note_id,
                    title=note_title,
                    body=tx.description or "",
                    note_type="expense",
                    status="active",
                ))
                await uow._session.flush()
                expense_id = new_id()
                uow._session.add(ExpenseRow(
                    id=expense_id,
                    note_id=note_id,
                    amount=tx.amount,
                    currency=tx.currency,
                    expense_category=category,
                    description=description_text,
                ))
                await uow._session.execute(
                    update(BankTransactionRow)
                    .where(BankTransactionRow.id == tx_id)
                    .values(status="approved", expense_id=expense_id, category=category)
                )

                # Auto-match debt_payment against active debts
                debt_matched = None
                if category == "debt_payment":
                    debt_matched = await self._auto_record_debt_payment(uow, tx)

                await uow.commit()

                # Learn: save merchant → category mapping for future auto-categorization
                await self._save_merchant_rule(tx.merchant, category, tx.direction)

                result = {"kind": "expense", "id": str(expense_id), "category": category, "status": "approved"}
                if debt_matched:
                    result["debt_matched"] = debt_matched
                return result

            # Credit → Income
            uow._session.add(NoteRow(
                id=note_id,
                title=note_title,
                body=tx.description or "",
                note_type="income",
                status="active",
            ))
            await uow._session.flush()
            income_id = new_id()
            uow._session.add(IncomeRow(
                id=income_id,
                note_id=note_id,
                amount=tx.amount,
                currency=tx.currency,
                income_category=category,
                description=description_text,
                source=tx.merchant,
                received_at=tx.transaction_date,
            ))
            # Auto-create debt when approving a personal loan
            debt_id = None
            if category == "personal_loan":
                debt_id = new_id()
                uow._session.add(DebtRow(
                    id=debt_id,
                    creditor=tx.merchant or description_text or "Personal loan",
                    description=f"Auto-created from bank tx: {tx.description or ''}".strip(),
                    total_amount=tx.amount,
                    remaining_amount=tx.amount,
                    currency=tx.currency,
                ))

            await uow._session.execute(
                update(BankTransactionRow)
                .where(BankTransactionRow.id == tx_id)
                .values(status="approved", income_id=income_id, category=category)
            )
            await uow.commit()

            # Learn: save merchant → category mapping for future auto-categorization
            await self._save_merchant_rule(tx.merchant, category, tx.direction)

            result = {"kind": "income", "id": str(income_id), "category": category, "status": "approved"}
            if debt_id:
                result["debt_id"] = str(debt_id)
                result["debt_created"] = True
            return result

    async def _auto_record_debt_payment(
        self, uow: SQLAlchemyUnitOfWork, tx: BankTransactionRow
    ) -> dict | None:
        """Try to match a debt_payment tx against an active debt and record the payment.

        Matches by: same currency + monthly_payment within 10% of tx amount.
        Only auto-records if exactly ONE debt matches (ambiguous = skip).
        Returns match info dict or None.
        """
        debts = (await uow._session.execute(
            select(DebtRow).where(
                DebtRow.status == "active",
                DebtRow.currency == tx.currency,
                DebtRow.monthly_payment.isnot(None),
            )
        )).scalars().all()

        tx_amount = float(tx.amount)
        matches = []
        for d in debts:
            monthly = float(d.monthly_payment)
            if monthly <= 0:
                continue
            # 10% tolerance — last cuota might differ slightly
            if abs(tx_amount - monthly) / monthly <= 0.10:
                matches.append(d)

        if len(matches) != 1:
            if len(matches) > 1:
                logger.info("debt_payment_ambiguous", tx_amount=tx_amount, candidates=len(matches))
            return None

        debt = matches[0]
        payment_amount = float(debt.monthly_payment)
        new_remaining = max(float(debt.remaining_amount) - payment_amount, 0)
        values: dict = {"remaining_amount": Decimal(str(new_remaining))}
        if new_remaining == 0:
            values["status"] = "paid"
            values["paid_at"] = datetime.now(UTC)

        await uow._session.execute(
            update(DebtRow).where(DebtRow.id == debt.id).values(**values)
        )
        logger.info(
            "debt_payment_auto_recorded",
            debt_id=str(debt.id), creditor=debt.creditor,
            payment=payment_amount, new_remaining=new_remaining,
        )
        return {
            "creditor": debt.creditor,
            "payment": payment_amount,
            "remaining": new_remaining,
            "paid_off": new_remaining == 0,
        }

    async def revert_transaction(self, tx_id: EntityId) -> dict:
        """Undo an approval: delete the linked Expense/Income, return tx to pending."""
        async with SQLAlchemyUnitOfWork(self._sf) as uow:
            tx = (await uow._session.execute(
                select(BankTransactionRow).where(BankTransactionRow.id == tx_id)
            )).scalar_one_or_none()
            if not tx or tx.status != "approved":
                return {"error": "transaction not found or not approved"}

            from chief_of_staff.infra.database.orm import NoteRow
            from sqlalchemy import delete as sa_delete

            # Delete the materialized financial record + soft-delete its note
            if tx.expense_id:
                exp = (await uow._session.execute(
                    select(ExpenseRow).where(ExpenseRow.id == tx.expense_id)
                )).scalar_one_or_none()
                if exp:
                    note_id = exp.note_id
                    await uow._session.execute(
                        sa_delete(ExpenseRow).where(ExpenseRow.id == tx.expense_id)
                    )
                    await uow._session.execute(
                        update(NoteRow).where(NoteRow.id == note_id).values(status="deleted")
                    )

            if tx.income_id:
                inc = (await uow._session.execute(
                    select(IncomeRow).where(IncomeRow.id == tx.income_id)
                )).scalar_one_or_none()
                if inc:
                    note_id = inc.note_id
                    await uow._session.execute(
                        sa_delete(IncomeRow).where(IncomeRow.id == tx.income_id)
                    )
                    await uow._session.execute(
                        update(NoteRow).where(NoteRow.id == note_id).values(status="deleted")
                    )

            await uow._session.execute(
                update(BankTransactionRow)
                .where(BankTransactionRow.id == tx_id)
                .values(status="pending_review", expense_id=None, income_id=None)
            )
            await uow.commit()
        logger.info("reverted_transaction", tx_id=str(tx_id))
        return {"status": "reverted"}

    async def reject_transaction(self, tx_id: EntityId) -> dict:
        async with SQLAlchemyUnitOfWork(self._sf) as uow:
            await uow._session.execute(
                update(BankTransactionRow)
                .where(BankTransactionRow.id == tx_id)
                .values(status="rejected")
            )
            await uow.commit()
        return {"status": "rejected"}
