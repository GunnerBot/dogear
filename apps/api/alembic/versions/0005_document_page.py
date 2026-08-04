"""add document_page (per-page text) + lexical search indexes

Substrate for vectorless lexical search: full-text (tsvector/GIN) and trigram
(pg_trgm) indexes over per-page text and over the document filename. No
embeddings, no vector index.

Revision ID: 0005_document_page
Revises: 0004_document_viewable_s3_key
Create Date: 2026-08-02
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import TSVECTOR

revision: str = "0005_document_page"
down_revision: Union[str, None] = "0004_document_viewable_s3_key"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Generated from ``text`` so a row can never drift out of sync with its index.
_TSV_EXPR = "to_tsvector('english', \"text\")"


def upgrade() -> None:
    # Trigram matching is what catches literals that FTS tokenises badly
    # (form codes, part numbers, any rare alphanumeric string).
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.create_table(
        "document_page",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "document_id",
            sa.Uuid(),
            sa.ForeignKey("document.id"),
            nullable=False,
        ),
        sa.Column("page_no", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column(
            "tsv",
            TSVECTOR(),
            sa.Computed(_TSV_EXPR, persisted=True),
            nullable=True,
        ),
    )
    op.create_index(
        "ix_document_page_document_id_page_no",
        "document_page",
        ["document_id", "page_no"],
    )
    op.create_index(
        "ix_document_page_tsv",
        "document_page",
        ["tsv"],
        postgresql_using="gin",
    )
    op.create_index(
        "ix_document_page_text_trgm",
        "document_page",
        ["text"],
        postgresql_using="gin",
        postgresql_ops={"text": "gin_trgm_ops"},
    )
    op.create_index(
        "ix_document_filename_trgm",
        "document",
        ["filename"],
        postgresql_using="gin",
        postgresql_ops={"filename": "gin_trgm_ops"},
    )


def downgrade() -> None:
    op.drop_index("ix_document_filename_trgm", table_name="document")
    op.drop_index("ix_document_page_text_trgm", table_name="document_page")
    op.drop_index("ix_document_page_tsv", table_name="document_page")
    op.drop_index("ix_document_page_document_id_page_no", table_name="document_page")
    op.drop_table("document_page")
    # pg_trgm is cluster-scoped and may be relied on by anything else in the
    # database, so it is deliberately left installed.
