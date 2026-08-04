"""add document.viewable_s3_key (converted/OCR'd viewable PDF)

Revision ID: 0004_document_viewable_s3_key
Revises: 0003_chat_session_deleted_at
Create Date: 2026-07-23
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0004_document_viewable_s3_key"
down_revision: Union[str, None] = "0003_chat_session_deleted_at"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column(table: str, column: str) -> bool:
    inspector = sa.inspect(op.get_bind())
    return any(col["name"] == column for col in inspector.get_columns(table))


def upgrade() -> None:
    # Idempotent: the demo DB was hot-patched with this column, so skip if present.
    if not _has_column("document", "viewable_s3_key"):
        op.add_column(
            "document", sa.Column("viewable_s3_key", sa.String(length=1024), nullable=True)
        )


def downgrade() -> None:
    if _has_column("document", "viewable_s3_key"):
        op.drop_column("document", "viewable_s3_key")
