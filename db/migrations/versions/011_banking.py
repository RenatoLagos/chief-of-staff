"""Bank accounts and transactions

Revision ID: 011
Revises: 010
Create Date: 2026-04-05
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "011"
down_revision: Union[str, None] = "010"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "bank_accounts",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("provider", sa.String(30), nullable=False),
        sa.Column("external_id", sa.String(200), nullable=False),
        sa.Column("institution", sa.String(100), nullable=False),
        sa.Column("account_name", sa.String(200), nullable=False),
        sa.Column("account_type", sa.String(30), nullable=True),
        sa.Column("currency", sa.String(10), nullable=False, server_default="USD"),
        sa.Column("current_balance", sa.Numeric(14, 2), nullable=True),
        sa.Column("status", sa.String(20), nullable=False, server_default="active"),
        sa.Column("credentials_ref", sa.String(200), nullable=True),
        sa.Column("last_synced_at", postgresql.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("created_at", postgresql.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_bank_accounts_provider_ext", "bank_accounts", ["provider", "external_id"], unique=True)

    op.create_table(
        "bank_transactions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("account_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("bank_accounts.id"), nullable=False),
        sa.Column("external_id", sa.String(200), nullable=False),
        sa.Column("amount", sa.Numeric(14, 2), nullable=False),
        sa.Column("currency", sa.String(10), nullable=False),
        sa.Column("description", sa.Text, nullable=True),
        sa.Column("merchant", sa.String(200), nullable=True),
        sa.Column("transaction_date", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("direction", sa.String(10), nullable=False),  # debit | credit
        sa.Column("raw_payload", postgresql.JSONB, nullable=True),
        sa.Column("category", sa.String(50), nullable=True),
        sa.Column("expense_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("status", sa.String(20), nullable=False, server_default="pending_review"),
        sa.Column("created_at", postgresql.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_bank_tx_account_ext", "bank_transactions", ["account_id", "external_id"], unique=True)
    op.create_index("ix_bank_tx_date", "bank_transactions", ["transaction_date"])
    op.create_index("ix_bank_tx_status", "bank_transactions", ["status"])


def downgrade() -> None:
    op.drop_table("bank_transactions")
    op.drop_table("bank_accounts")
