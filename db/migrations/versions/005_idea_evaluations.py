"""Idea evaluations table

Revision ID: 005
Revises: 004
Create Date: 2026-04-03
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "005"
down_revision: Union[str, None] = "004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "idea_evaluations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("note_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("notes.id"), nullable=False),
        sa.Column("idea_type", sa.String(50), nullable=False, server_default="other"),
        sa.Column("difficulty_score", sa.Integer, nullable=True),
        sa.Column("market_potential", sa.String(20), nullable=True),
        sa.Column("estimated_revenue", sa.Text, nullable=True),
        sa.Column("competition_level", sa.String(20), nullable=True),
        sa.Column("time_to_mvp", sa.String(100), nullable=True),
        sa.Column("target_audience", sa.Text, nullable=True),
        sa.Column("strengths", postgresql.JSONB, nullable=True),
        sa.Column("risks", postgresql.JSONB, nullable=True),
        sa.Column("market_data", postgresql.JSONB, nullable=True),
        sa.Column("verdict", sa.String(20), nullable=False, server_default="park"),
        sa.Column("full_analysis", sa.Text, nullable=True),
        sa.Column("model_used", sa.String(50), nullable=True),
        sa.Column("created_at", postgresql.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_idea_evaluations_note", "idea_evaluations", ["note_id"])
    op.create_index("ix_idea_evaluations_verdict", "idea_evaluations", ["verdict"])


def downgrade() -> None:
    op.drop_table("idea_evaluations")
