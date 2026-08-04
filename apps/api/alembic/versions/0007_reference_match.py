"""add reference.match (how a citation was found)

A citation backed by a lexical hit is proof that the literal is on that page; a
citation the engine reached by reasoning over the tree is a structural guess. The
UI shows the two differently, so the distinction is persisted rather than
recomputed - the passages that proved it are not stored, so a reloaded session
could not otherwise tell them apart.

Nullable, so rows written before the field existed stay valid.

Revision ID: 0007_reference_match
Revises: 0006_document_page_norm_text
Create Date: 2026-08-02
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0007_reference_match"
down_revision: Union[str, None] = "0006_document_page_norm_text"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "reference", sa.Column("match", sa.String(length=32), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("reference", "match")
