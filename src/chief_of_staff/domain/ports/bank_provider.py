from __future__ import annotations

from typing import Protocol

from chief_of_staff.domain.models.transaction import BankAccountInfo, BankTransaction


class BankProvider(Protocol):
    """Abstract interface for bank data providers (Fintoc, CSV imports, etc.)."""

    provider_name: str

    async def list_accounts(self, credentials_ref: str) -> list[BankAccountInfo]:
        """Return all accounts accessible with these credentials."""
        ...

    async def fetch_transactions(
        self, credentials_ref: str, account_external_id: str, since: str | None = None
    ) -> list[BankTransaction]:
        """Fetch transactions for an account, optionally since a given ISO date."""
        ...
