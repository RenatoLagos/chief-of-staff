"""Knowledge graph: entities + entity_relations

Revision ID: 010
Revises: 009
Create Date: 2026-04-04
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "010"
down_revision: Union[str, None] = "009"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "entities",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("entity_type", sa.String(30), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("canonical_name", sa.String(200), nullable=False),
        sa.Column("aliases", postgresql.JSONB, nullable=True),
        sa.Column("metadata_json", postgresql.JSONB, nullable=True),
        sa.Column("mention_count", sa.Integer, nullable=False, server_default="1"),
        sa.Column("created_at", postgresql.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", postgresql.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_entities_type_name", "entities", ["entity_type", "canonical_name"], unique=True)
    op.create_index("ix_entities_canonical", "entities", ["canonical_name"])

    op.create_table(
        "entity_relations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("from_entity_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("entities.id"), nullable=False),
        sa.Column("to_entity_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("entities.id"), nullable=True),
        sa.Column("to_object_type", sa.String(30), nullable=True),
        sa.Column("to_object_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("relation_type", sa.String(50), nullable=False),
        sa.Column("source_note_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("confidence", sa.Numeric(4, 2), nullable=False, server_default="1.0"),
        sa.Column("created_at", postgresql.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_relations_from", "entity_relations", ["from_entity_id"])
    op.create_index("ix_relations_to_entity", "entity_relations", ["to_entity_id"])
    op.create_index("ix_relations_to_object", "entity_relations", ["to_object_type", "to_object_id"])


def downgrade() -> None:
    op.drop_table("entity_relations")
    op.drop_table("entities")
