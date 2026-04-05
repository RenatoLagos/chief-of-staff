"""N26 CSV import parser.

Parses N26's standard CSV export format into BankTransaction objects with
deterministic external_ids so re-importing the same file is idempotent.

Expected header:
    Booking Date, Value Date, Partner Name, Partner Iban, Type,
    Payment Reference, Account Name, Amount (EUR), Original Amount,
    Original Currency, Exchange Rate
"""
from __future__ import annotations

import csv
import hashlib
import io
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from uuid import UUID

from chief_of_staff.domain.models.transaction import BankTransaction, TransactionDirection

N26_REQUIRED_COLUMNS = {
    "Booking Date",
    "Partner Name",
    "Type",
    "Payment Reference",
    "Amount (EUR)",
}

_DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%d.%m.%Y")


def _parse_date(raw: str) -> datetime | None:
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(raw, fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
    return None


def parse_n26_csv(content: bytes | str, account_id: UUID) -> list[BankTransaction]:
    """Parse N26 CSV bytes/string into BankTransaction list.

    external_id is sha1 of (account_id, booking_date, amount, partner, reference).
    Re-importing the same rows produces identical ids, so the service-layer dedup
    will skip them.
    """
    text = content.decode("utf-8-sig") if isinstance(content, bytes) else content
    reader = csv.DictReader(io.StringIO(text))

    if not reader.fieldnames:
        raise ValueError("CSV is empty or has no header row")

    missing = N26_REQUIRED_COLUMNS - set(reader.fieldnames)
    if missing:
        raise ValueError(f"CSV missing required columns: {sorted(missing)}")

    transactions: list[BankTransaction] = []
    for row in reader:
        booking_raw = (row.get("Booking Date") or "").strip()
        amount_raw = (row.get("Amount (EUR)") or "").strip()
        if not booking_raw or not amount_raw:
            continue

        booking_date = _parse_date(booking_raw)
        if booking_date is None:
            continue

        try:
            amount = Decimal(amount_raw.replace(",", ""))
        except (InvalidOperation, ValueError):
            continue

        partner = (row.get("Partner Name") or "").strip()
        tx_type = (row.get("Type") or "").strip()
        reference = (row.get("Payment Reference") or "").strip()

        key = f"{account_id}|{booking_raw}|{amount_raw}|{partner}|{reference}"
        external_id = "n26csv-" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:24]

        direction = TransactionDirection.DEBIT if amount < 0 else TransactionDirection.CREDIT
        description = " · ".join(p for p in (tx_type, reference) if p) or None

        transactions.append(BankTransaction(
            external_id=external_id,
            amount=abs(amount),
            currency="EUR",
            description=description,
            merchant=partner or None,
            transaction_date=booking_date,
            direction=direction,
            raw_payload=dict(row),
        ))

    return transactions
