"""add document_page.extractor (which extractor produced this page's text)

Two writers fill ``document_page.text``: the ingestion worker, with whatever the
engine's ``/index`` returned, and ``app/backfill.py``, parsing the stored PDF
locally. They do not agree - measured end to end over 171 real cases, poppler's
``pdftotext -layout`` scores 87.7% and pypdf 90.1%, and they lose *different*
things: ``-layout`` splits a form header into a label row and a value row, so
``"Effective Date 04/24/26"`` exists as one findable string only under pypdf,
while pypdf drops roughly three quarters of one scan's only data page.

Nothing recorded which had run, so a recall miss could not be attributed. This
column records it. Existing rows predate the record and stay NULL.

Revision ID: 0009_document_page_extractor
Revises: 0008_drop_unused_trgm_indexes
Create Date: 2026-08-02
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0009_document_page_extractor"
down_revision: Union[str, None] = "0008_drop_unused_trgm_indexes"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "document_page", sa.Column("extractor", sa.String(64), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("document_page", "extractor")
