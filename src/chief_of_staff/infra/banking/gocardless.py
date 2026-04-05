"""GoCardless Bank Account Data adapter (formerly Nordigen) for European banks including N26."""
from __future__ import annotations

import asyncio
import time
from datetime import datetime
from decimal import Decimal
from typing import Any

import httpx
import structlog

from chief_of_staff.domain.models.transaction import (
    BankAccountInfo,
    BankTransaction,
    TransactionDirection,
)

logger = structlog.get_logger()

GC_BASE_URL = "https://bankaccountdata.gocardless.com/api/v2"


class GoCardlessAdapter:
    """GoCardless Bank Account Data (ex-Nordigen) — European banks."""

    provider_name = "gocardless"

    def __init__(self, secret_id: str, secret_key: str) -> None:
        self._secret_id = secret_id
        self._secret_key = secret_key
        self._access_token: str | None = None
        self._token_expires_at: float = 0
        self._lock = asyncio.Lock()

    async def _get_token(self) -> str:
        async with self._lock:
            if self._access_token and time.time() < self._token_expires_at - 60:
                return self._access_token

            async with httpx.AsyncClient(timeout=30.0) as client:
                r = await client.post(
                    f"{GC_BASE_URL}/token/new/",
                    json={"secret_id": self._secret_id, "secret_key": self._secret_key},
                )
                r.raise_for_status()
                data = r.json()
                self._access_token = data["access"]
                self._token_expires_at = time.time() + data.get("access_expires", 86400)
            return self._access_token

    async def _headers(self) -> dict[str, str]:
        token = await self._get_token()
        return {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    async def list_accounts(self, credentials_ref: str) -> list[BankAccountInfo]:
        """credentials_ref is the requisition ID from GoCardless link flow."""
        async with httpx.AsyncClient(timeout=30.0) as client:
            # Get requisition to find accounts
            r = await client.get(
                f"{GC_BASE_URL}/requisitions/{credentials_ref}/",
                headers=await self._headers(),
            )
            r.raise_for_status()
            req_data = r.json()

            accounts: list[BankAccountInfo] = []
            for acc_id in req_data.get("accounts", []):
                # Get account details
                details_r = await client.get(
                    f"{GC_BASE_URL}/accounts/{acc_id}/details/",
                    headers=await self._headers(),
                )
                balances_r = await client.get(
                    f"{GC_BASE_URL}/accounts/{acc_id}/balances/",
                    headers=await self._headers(),
                )

                details = details_r.json().get("account", {}) if details_r.status_code == 200 else {}
                balances_data = balances_r.json() if balances_r.status_code == 200 else {}
                balance_amt = None
                for b in balances_data.get("balances", []):
                    ba = b.get("balanceAmount", {}).get("amount")
                    if ba:
                        try:
                            balance_amt = Decimal(str(ba))
                            break
                        except Exception:
                            pass

                accounts.append(BankAccountInfo(
                    external_id=acc_id,
                    institution=req_data.get("institution_id", "European Bank"),
                    account_name=details.get("name") or details.get("ownerName") or "Account",
                    account_type=details.get("cashAccountType"),
                    currency=details.get("currency", "EUR"),
                    current_balance=balance_amt,
                ))
        return accounts

    async def fetch_transactions(
        self, credentials_ref: str, account_external_id: str, since: str | None = None
    ) -> list[BankTransaction]:
        """Fetch transactions from GoCardless for an account."""
        params: dict[str, Any] = {}
        if since:
            params["date_from"] = since[:10]  # YYYY-MM-DD

        async with httpx.AsyncClient(timeout=60.0) as client:
            r = await client.get(
                f"{GC_BASE_URL}/accounts/{account_external_id}/transactions/",
                headers=await self._headers(),
                params=params,
            )
            r.raise_for_status()
            data = r.json()

        txs: list[BankTransaction] = []
        booked = data.get("transactions", {}).get("booked", [])
        for t in booked:
            amount_str = t.get("transactionAmount", {}).get("amount", "0")
            amount = Decimal(amount_str)
            direction = TransactionDirection.DEBIT if amount < 0 else TransactionDirection.CREDIT

            description = (
                t.get("remittanceInformationUnstructured")
                or t.get("additionalInformation")
                or ""
            )
            merchant = (
                t.get("creditorName") if direction == TransactionDirection.CREDIT
                else t.get("debtorName")
            )

            ext_id = (
                t.get("transactionId")
                or t.get("internalTransactionId")
                or f"{t.get('bookingDate', '')}-{amount_str}-{hash(description) % 10000}"
            )

            txs.append(BankTransaction(
                external_id=str(ext_id),
                amount=abs(amount),
                currency=t.get("transactionAmount", {}).get("currency", "EUR"),
                description=description,
                merchant=merchant,
                transaction_date=_parse_date(t.get("bookingDate") or t.get("valueDate")),
                direction=direction,
                raw_payload=t,
            ))
        return txs


def _parse_date(date_str: str | None) -> datetime:
    if not date_str:
        return datetime.now()
    try:
        return datetime.fromisoformat(date_str)
    except (ValueError, AttributeError):
        return datetime.now()
