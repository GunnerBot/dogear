"""drop the two trigram indexes no query touches

``ix_document_page_text_trgm`` and ``ix_document_filename_trgm`` were created in
0005 alongside the ones that are used. Nothing reads either: the literal probe
matches on ``document_page.norm_text`` (its own trigram index, added in 0006),
and the filename probe is Python over already-loaded document rows, never SQL.

They are not free. A trigram index over full page text runs several times the
size of the text it covers and is rewritten on every ingest, so this is storage
and write amplification bought for nothing.

``pg_trgm`` stays installed - ``ix_document_page_norm_text_trgm`` needs it, and
the extension is cluster-scoped and possibly shared.

Revision ID: 0008_drop_unused_trgm_indexes
Revises: 0007_reference_match
Create Date: 2026-08-02
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0008_drop_unused_trgm_indexes"
down_revision: Union[str, None] = "0007_reference_match"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_index("ix_document_page_text_trgm", table_name="document_page")
    op.drop_index("ix_document_filename_trgm", table_name="document")


def downgrade() -> None:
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
