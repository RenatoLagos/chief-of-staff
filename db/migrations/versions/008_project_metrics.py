"""Project metrics config and snapshots

Revision ID: 008
Revises: 007
Create Date: 2026-04-03
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "008"
down_revision: Union[str, None] = "007"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Link projects to source idea (for promote idea→project flow)
    op.add_column("projects", sa.Column("idea_note_id", postgresql.UUID(as_uuid=True), nullable=True))

    op.create_table(
        "project_metrics_config",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("project_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("metric_name", sa.String(50), nullable=False),
        sa.Column("metric_type", sa.String(20), nullable=False, server_default="count"),
        sa.Column("target_value", sa.Numeric(14, 2), nullable=True),
        sa.Column("unit", sa.String(20), nullable=True),
        sa.Column("created_at", postgresql.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_pmc_project", "project_metrics_config", ["project_id"])

    op.create_table(
        "project_metric_snapshots",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("config_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("project_metrics_config.id"), nullable=False),
        sa.Column("value", sa.Numeric(14, 2), nullable=False),
        sa.Column("recorded_at", postgresql.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("source", sa.String(20), nullable=False, server_default="manual"),
    )
    op.create_index("ix_pms_config_date", "project_metric_snapshots", ["config_id", "recorded_at"])

    # Link expenses to projects
    # (column already added in migration 006, skip if exists)


def downgrade() -> None:
    op.drop_table("project_metric_snapshots")
    op.drop_table("project_metrics_config")
    op.drop_column("projects", "idea_note_id")
