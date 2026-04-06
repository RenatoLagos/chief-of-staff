"""N26 email parser — fetches transaction notification emails via Gmail API.

Implements BankProvider protocol so it plugs into BankSyncService seamlessly.
Parses N26's notification emails (from noreply@n26.com) into BankTransaction
objects with deterministic external_ids based on Gmail message IDs.

Supported N26 email types:
  - Outgoing payments: "You paid €XX.XX at Merchant"
  - Incoming transfers: "You received €XX.XX from Source"
  - ATM withdrawals: subject/body mentions ATM + amount
  - Direct debits: "Direct Debit" / SEPA
  - Standing orders, MoneyBeams, etc.
"""
from __future__ import annotations

import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser

import structlog

from chief_of_staff.domain.models.transaction import (
    BankAccountInfo,
    BankTransaction,
    TransactionDirection,
)
from chief_of_staff.infra.banking.gmail_client import GmailClient, GmailMessage

logger = structlog.get_logger()

N26_SENDER = "noreply@n26.com"
N26_QUERY_BASE = f"from:{N26_SENDER}"

# ── Subject-line regex patterns ──────────────────────────────────────────
# N26 uses various subject formats across locales. We try the most common ones.

# "You paid €12.34 at REWE" / "You paid $50.00 at Amazon"
_RE_PAID = re.compile(
    r"(?:You paid|Pago realizado)\s*"
    r"[€$£]?\s*([\d.,]+)\s*(?:€|EUR|USD|GBP)?\s*"
    r"(?:at|en)\s+(.+)",
    re.IGNORECASE,
)

# "You received €500.00 from John" / "Recibiste €500.00 de John"
_RE_RECEIVED = re.compile(
    r"(?:You received|Recibiste|Ingreso recibido)\s*"
    r"[€$£]?\s*([\d.,]+)\s*(?:€|EUR|USD|GBP)?\s*"
    r"(?:from|de)\s+(.+)",
    re.IGNORECASE,
)

# "ATM withdrawal of €200.00" / "Retiro en cajero"
_RE_ATM = re.compile(
    r"(?:ATM withdrawal|Retiro en cajero|Cash withdrawal)\s*"
    r"(?:of\s+)?[€$£]?\s*([\d.,]+)",
    re.IGNORECASE,
)

# "Direct Debit from NETFLIX" / "Débito directo"
_RE_DIRECT_DEBIT = re.compile(
    r"(?:Direct Debit|Débito directo|SEPA Direct Debit)\s*"
    r"(?:from|de)?\s*[€$£]?\s*([\d.,]+)?\s*(?:€|EUR|USD|GBP)?\s*"
    r"(?:from|de|–)?\s*(.*)",
    re.IGNORECASE,
)

# "Money sent to John — €50.00" or "Sent €50 to John"
_RE_SENT = re.compile(
    r"(?:Money sent|Sent|Transferencia enviada)\s*"
    r"(?:to\s+(.+?)\s*[–—-]\s*)?[€$£]?\s*([\d.,]+)",
    re.IGNORECASE,
)

# Currency symbol extractor from subject or body
_RE_CURRENCY = re.compile(r"(€|EUR|\$|USD|£|GBP)")

# Amount from body text — fallback
_RE_AMOUNT_BODY = re.compile(
    r"[€$£]\s*([\d]{1,3}(?:[.,]\d{3})*(?:[.,]\d{2}))\b"
    r"|"
    r"([\d]{1,3}(?:[.,]\d{3})*(?:[.,]\d{2}))\s*(?:€|EUR|USD|GBP)",
)


def _parse_amount(raw: str) -> Decimal | None:
    """Parse amount string handling both 1.234,56 and 1,234.56 formats."""
    cleaned = raw.strip()
    if not cleaned:
        return None
    # European format: 1.234,56 → replace . with nothing, , with .
    if "," in cleaned and cleaned.rfind(",") > cleaned.rfind("."):
        cleaned = cleaned.replace(".", "").replace(",", ".")
    else:
        # US/UK format: 1,234.56 → remove commas
        cleaned = cleaned.replace(",", "")
    try:
        return Decimal(cleaned)
    except (InvalidOperation, ValueError):
        return None


def _detect_currency(text: str) -> str:
    """Best-effort currency detection. Defaults to EUR (N26's primary currency)."""
    m = _RE_CURRENCY.search(text)
    if m:
        sym = m.group(1).upper()
        if sym in ("€", "EUR"):
            return "EUR"
        if sym in ("$", "USD"):
            return "USD"
        if sym in ("£", "GBP"):
            return "GBP"
    return "EUR"


class _HTMLTextExtractor(HTMLParser):
    """Strip HTML tags, keep text content."""

    def __init__(self) -> None:
        super().__init__()
        self._parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self._parts.append(data)

    def get_text(self) -> str:
        return " ".join(self._parts)


def _html_to_text(html: str) -> str:
    extractor = _HTMLTextExtractor()
    extractor.feed(html)
    return extractor.get_text()


def _parse_email(msg: GmailMessage) -> BankTransaction | None:
    """Try to parse an N26 notification email into a BankTransaction.

    Returns None if the email doesn't look like a transaction notification.
    """
    subject = msg.subject.strip()
    body_text = msg.body_text or _html_to_text(msg.body_html) if msg.body_html else ""
    combined = f"{subject} {body_text}"
    currency = _detect_currency(combined)

    # Determine transaction date from the email's internal date
    tx_date = datetime.fromtimestamp(msg.internal_date_ms / 1000, tz=UTC)

    # Try subject patterns in priority order

    # 1. Outgoing payment
    m = _RE_PAID.search(subject)
    if m:
        amount = _parse_amount(m.group(1))
        merchant = m.group(2).strip()
        if amount:
            return BankTransaction(
                external_id=f"n26mail-{msg.id}",
                amount=abs(amount),
                currency=currency,
                description=f"Payment at {merchant}",
                merchant=merchant,
                transaction_date=tx_date,
                direction=TransactionDirection.DEBIT,
                raw_payload={"gmail_id": msg.id, "subject": subject, "snippet": msg.snippet},
            )

    # 2. Incoming transfer
    m = _RE_RECEIVED.search(subject)
    if m:
        amount = _parse_amount(m.group(1))
        source = m.group(2).strip()
        if amount:
            return BankTransaction(
                external_id=f"n26mail-{msg.id}",
                amount=abs(amount),
                currency=currency,
                description=f"Received from {source}",
                merchant=source,
                transaction_date=tx_date,
                direction=TransactionDirection.CREDIT,
                raw_payload={"gmail_id": msg.id, "subject": subject, "snippet": msg.snippet},
            )

    # 3. ATM withdrawal
    m = _RE_ATM.search(subject) or _RE_ATM.search(body_text)
    if m:
        amount = _parse_amount(m.group(1))
        if amount:
            return BankTransaction(
                external_id=f"n26mail-{msg.id}",
                amount=abs(amount),
                currency=currency,
                description="ATM Withdrawal",
                merchant="ATM",
                transaction_date=tx_date,
                direction=TransactionDirection.DEBIT,
                raw_payload={"gmail_id": msg.id, "subject": subject, "snippet": msg.snippet},
            )

    # 4. Direct debit
    m = _RE_DIRECT_DEBIT.search(subject)
    if m:
        amount_str = m.group(1) or ""
        merchant = (m.group(2) or "").strip()
        amount = _parse_amount(amount_str) if amount_str else None
        # If amount not in subject, try body
        if not amount:
            body_match = _RE_AMOUNT_BODY.search(body_text)
            if body_match:
                amount = _parse_amount(body_match.group(1) or body_match.group(2))
        if amount:
            return BankTransaction(
                external_id=f"n26mail-{msg.id}",
                amount=abs(amount),
                currency=currency,
                description=f"Direct Debit — {merchant}" if merchant else "Direct Debit",
                merchant=merchant or None,
                transaction_date=tx_date,
                direction=TransactionDirection.DEBIT,
                raw_payload={"gmail_id": msg.id, "subject": subject, "snippet": msg.snippet},
            )

    # 5. Money sent
    m = _RE_SENT.search(subject)
    if m:
        recipient = (m.group(1) or "").strip()
        amount = _parse_amount(m.group(2))
        if amount:
            return BankTransaction(
                external_id=f"n26mail-{msg.id}",
                amount=abs(amount),
                currency=currency,
                description=f"Sent to {recipient}" if recipient else "Money sent",
                merchant=recipient or None,
                transaction_date=tx_date,
                direction=TransactionDirection.DEBIT,
                raw_payload={"gmail_id": msg.id, "subject": subject, "snippet": msg.snippet},
            )

    # 6. Fallback: try to extract ANY amount from body
    body_match = _RE_AMOUNT_BODY.search(combined)
    if body_match:
        amount = _parse_amount(body_match.group(1) or body_match.group(2))
        if amount:
            # Guess direction from keywords
            lower_combined = combined.lower()
            is_credit = any(
                kw in lower_combined
                for kw in ("received", "recibido", "income", "ingreso", "refund", "reembolso")
            )
            return BankTransaction(
                external_id=f"n26mail-{msg.id}",
                amount=abs(amount),
                currency=currency,
                description=subject or msg.snippet[:100],
                merchant=None,
                transaction_date=tx_date,
                direction=TransactionDirection.CREDIT if is_credit else TransactionDirection.DEBIT,
                raw_payload={"gmail_id": msg.id, "subject": subject, "snippet": msg.snippet},
            )

    # Could not parse — skip this email (might be marketing, security alert, etc.)
    logger.debug("n26_email_skipped", gmail_id=msg.id, subject=subject[:80])
    return None


class N26EmailAdapter:
    """BankProvider implementation that reads N26 transactions from Gmail.

    Uses Gmail API to fetch emails from noreply@n26.com and parse them
    into BankTransaction objects. The credentials_ref on the account row
    is unused — Gmail OAuth creds come from settings.
    """

    provider_name: str = "n26_email"

    def __init__(self, gmail: GmailClient) -> None:
        self._gmail = gmail

    async def list_accounts(self, credentials_ref: str) -> list[BankAccountInfo]:
        """Return a single virtual N26 account."""
        return [
            BankAccountInfo(
                external_id="n26-email-primary",
                institution="N26",
                account_name="N26 (Email)",
                account_type="checking",
                currency="EUR",
                current_balance=None,
            )
        ]

    async def fetch_transactions(
        self,
        credentials_ref: str,
        account_external_id: str,
        since: str | None = None,
    ) -> list[BankTransaction]:
        """Fetch N26 transaction emails and parse them.

        Uses `since` as an after: date filter to avoid re-processing old emails.
        Dedup is still handled at the service layer via external_id.
        """
        query = N26_QUERY_BASE
        if since:
            # Gmail accepts after:YYYY/MM/DD
            try:
                dt = datetime.fromisoformat(since)
                query += f" after:{dt.strftime('%Y/%m/%d')}"
            except ValueError:
                pass

        transactions: list[BankTransaction] = []
        page_token: str | None = None
        total_fetched = 0

        while True:
            try:
                ids, page_token = await self._gmail.list_message_ids(
                    query=query, max_results=100, page_token=page_token,
                )
            except Exception:
                logger.exception("n26_email_list_failed", query=query)
                break

            if not ids:
                break

            for msg_id in ids:
                try:
                    msg = await self._gmail.get_message(msg_id)
                    tx = _parse_email(msg)
                    if tx:
                        transactions.append(tx)
                except Exception:
                    logger.exception("n26_email_parse_failed", gmail_id=msg_id)

            total_fetched += len(ids)
            if not page_token or total_fetched >= 500:
                break

        logger.info(
            "n26_email_fetch_done",
            emails_scanned=total_fetched,
            transactions_parsed=len(transactions),
        )
        return transactions
