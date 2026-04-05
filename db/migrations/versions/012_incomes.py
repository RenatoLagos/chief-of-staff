"""Incomes table and bank_transactions.income_id FK

Revision ID: 012
Revises: 011
Create Date: 2026-04-05
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "012"
down_revision: Union[str, None] = "011"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "incomes",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("note_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("notes.id"), nullable=False),
        sa.Column("amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("currency", sa.String(10), nullable=False, server_default="USD"),
        sa.Column("income_category", sa.String(50), nullable=False, server_default="other"),
        sa.Column("description", sa.String(500), nullable=True),
        sa.Column("source", sa.String(200), nullable=True),
        sa.Column("received_at", postgresql.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("created_at", postgresql.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_incomes_category", "incomes", ["income_category"])
    op.create_index("ix_incomes_received_at", "incomes", ["received_at"])

    op.add_column(
        "bank_transactions",
        sa.Column("income_id", postgresql.UUID(as_uuid=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("bank_transactions", "income_id")
    op.drop_index("ix_incomes_received_at", table_name="incomes")
    op.drop_index("ix_incomes_category", table_name="incomes")
    op.drop_table("incomes")
