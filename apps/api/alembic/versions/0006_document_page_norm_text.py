"""add document_page.norm_text (separator-blind match form) + its trigram index

The literal probe matches on a normalised form of the page text (lowercase,
alphanumerics only) so that ``QS-207-F1``, ``QS 207 F1``, ``qs207f1`` and a PDF
extraction that broke the token across a line all collapse to one string. The
form is stored rather than computed per query so a single GIN/pg_trgm index can
serve the probe. Existing rows are backfilled in place - a page left without its
match form would be silently unsearchable.

Revision ID: 0006_document_page_norm_text
Revises: 0005_document_page
Create Date: 2026-08-02
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0006_document_page_norm_text"
down_revision: Union[str, None] = "0005_document_page"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Mirrors app.models.normalise_text. ``[:alnum:]`` (rather than ``a-z0-9``)
# keeps accented letters, matching Python's ``str.isalnum``.
_NORM_EXPR = "regexp_replace(lower(\"text\"), '[^[:alnum:]]', '', 'g')"


def upgrade() -> None:
    op.add_column(
        "document_page", sa.Column("norm_text", sa.Text(), nullable=True)
    )
    op.execute(f"UPDATE document_page SET norm_text = {_NORM_EXPR}")
    op.alter_column(
        "document_page", "norm_text", existing_type=sa.Text(), nullable=False
    )
    # Serves ``norm_text LIKE '%needle%'`` for needles of 3+ characters; a
    # shorter needle falls back to a scan of the requesting user's own pages,
    # which the tenant filter already bounds.
    op.create_index(
        "ix_document_page_norm_text_trgm",
        "document_page",
        ["norm_text"],
        postgresql_using="gin",
        postgresql_ops={"norm_text": "gin_trgm_ops"},
    )


def downgrade() -> None:
    op.drop_index("ix_document_page_norm_text_trgm", table_name="document_page")
    op.drop_column("document_page", "norm_text")
