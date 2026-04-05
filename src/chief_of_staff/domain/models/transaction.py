from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any


class TransactionDirection(StrEnum):
    DEBIT = "debit"
    CREDIT = "credit"


class TransactionStatus(StrEnum):
    PENDING_REVIEW = "pending_review"
    APPROVED = "approved"
    REJECTED = "rejected"
    AUTO_APPROVED = "auto_approved"


@dataclass
class BankTransaction:
    external_id: str
    amount: Decimal
    currency: str
    description: str | None
    merchant: str | None
    transaction_date: datetime
    direction: TransactionDirection
    raw_payload: dict[str, Any] = field(default_factory=dict)


@dataclass
class BankAccountInfo:
    external_id: str
    institution: str
    account_name: str
    account_type: str | None
    currency: str
    current_balance: Decimal | None = None
