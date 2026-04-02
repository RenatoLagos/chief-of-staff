"""Planner tables: habits, daily_plans, daily_plan_items + domain on tasks

Revision ID: 004
Revises: 003
Create Date: 2026-04-02
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "004"
down_revision: Union[str, None] = "003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Add domain field to tasks for traceability
    op.add_column("tasks", sa.Column("domain", sa.String(30), server_default="personal"))

    op.create_table(
        "habits",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("frequency", sa.String(20), nullable=False, server_default="daily"),
        sa.Column("days_of_week", postgresql.JSONB, nullable=True),
        sa.Column("preferred_time", sa.String(5), nullable=True),
        sa.Column("duration_minutes", sa.Integer, nullable=True),
        sa.Column("category", sa.String(30), nullable=False, server_default="personal"),
        sa.Column("status", sa.String(20), nullable=False, server_default="active"),
        sa.Column("created_at", postgresql.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False),
    )

    op.create_table(
        "daily_plans",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("plan_date", sa.Date, nullable=False, unique=True),
        sa.Column("generated_at", postgresql.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("model_used", sa.String(50), nullable=True),
        sa.Column("completion_rate", sa.Numeric(5, 2), nullable=True),
    )
    op.create_index("ix_daily_plans_date", "daily_plans", ["plan_date"])

    op.create_table(
        "daily_plan_items",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("plan_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("daily_plans.id"), nullable=False),
        sa.Column("task_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("tasks.id"), nullable=True),
        sa.Column("habit_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("habits.id"), nullable=True),
        sa.Column("title", sa.String(500), nullable=False),
        sa.Column("time_start", sa.String(5), nullable=True),
        sa.Column("time_end", sa.String(5), nullable=True),
        sa.Column("domain", sa.String(30), nullable=False, server_default="personal"),
        sa.Column("priority", sa.String(20), nullable=False, server_default="normal"),
        sa.Column("status", sa.String(20), nullable=False, server_default="pending"),
        sa.Column("completed_at", postgresql.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("sort_order", sa.Integer, nullable=False, server_default="0"),
    )
    op.create_index("ix_plan_items_plan", "daily_plan_items", ["plan_id"])


def downgrade() -> None:
    op.drop_table("daily_plan_items")
    op.drop_table("daily_plans")
    op.drop_table("habits")
    op.drop_column("tasks", "domain")
