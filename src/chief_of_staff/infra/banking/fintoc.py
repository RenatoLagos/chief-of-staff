"""Fintoc adapter for Chilean banks (Banco de Chile, Itaú, Santander, BCI, Estado)."""
from __future__ import annotations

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

FINTOC_BASE_URL = "https://api.fintoc.com/v1"


class FintocAdapter:
    """Fintoc API client — Chilean bank aggregator."""

    provider_name = "fintoc"

    def __init__(self, api_key: str) -> None:
        self._api_key = api_key

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": self._api_key,
            "Content-Type": "application/json",
        }

    async def list_accounts(self, credentials_ref: str) -> list[BankAccountInfo]:
        """List accounts for a given link (credentials_ref is the link_token)."""
        async with httpx.AsyncClient(timeout=30.0) as client:
            r = await client.get(
                f"{FINTOC_BASE_URL}/accounts",
                headers=self._headers(),
                params={"link_token": credentials_ref},
            )
            if r.status_code != 200:
                logger.error(
                    "fintoc_api_error",
                    status=r.status_code,
                    body=r.text[:500],
                    key_prefix=self._api_key[:10] if self._api_key else "none",
                    link_prefix=credentials_ref[:15] if credentials_ref else "none",
                )
                raise Exception(f"Fintoc API {r.status_code}: {r.text[:300]}")
            data = r.json()

        accounts: list[BankAccountInfo] = []
        for acc in data if isinstance(data, list) else data.get("data", []):
            accounts.append(BankAccountInfo(
                external_id=acc.get("id", ""),
                institution=acc.get("institution", {}).get("name", "Unknown") if isinstance(acc.get("institution"), dict) else str(acc.get("institution", "Unknown")),
                account_name=acc.get("name") or acc.get("holder_name", "Account"),
                account_type=acc.get("type"),
                currency=acc.get("currency", "CLP"),
                current_balance=Decimal(str(acc.get("balance", {}).get("available", 0))) if isinstance(acc.get("balance"), dict) else None,
            ))
        return accounts

    async def fetch_transactions(
        self, credentials_ref: str, account_external_id: str, since: str | None = None
    ) -> list[BankTransaction]:
        """Fetch movements for an account. since is ISO date string."""
        params: dict[str, Any] = {"link_token": credentials_ref}
        if since:
            params["since"] = since

        async with httpx.AsyncClient(timeout=60.0) as client:
            r = await client.get(
                f"{FINTOC_BASE_URL}/accounts/{account_external_id}/movements",
                headers=self._headers(),
                params=params,
            )
            r.raise_for_status()
            data = r.json()

        txs: list[BankTransaction] = []
        items = data if isinstance(data, list) else data.get("data", [])
        for m in items:
            amount = Decimal(str(m.get("amount", 0)))
            direction = TransactionDirection.DEBIT if amount < 0 else TransactionDirection.CREDIT
            txs.append(BankTransaction(
                external_id=str(m.get("id", "")),
                amount=abs(amount),
                currency=m.get("currency", "CLP"),
                description=m.get("description"),
                merchant=m.get("recipient_account", {}).get("holder_name") if isinstance(m.get("recipient_account"), dict) else None,
                transaction_date=_parse_date(m.get("transaction_date") or m.get("post_date")),
                direction=direction,
                raw_payload=m,
            ))
        return txs


def _parse_date(date_str: str | None) -> datetime:
    if not date_str:
        return datetime.now()
    try:
        return datetime.fromisoformat(date_str.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return datetime.now()
