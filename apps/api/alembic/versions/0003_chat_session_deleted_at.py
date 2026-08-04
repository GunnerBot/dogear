"""add chat_session.deleted_at (soft-delete)

Revision ID: 0003_chat_session_deleted_at
Revises: 0002_document_deleted_at
Create Date: 2026-07-23
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0003_chat_session_deleted_at"
down_revision: Union[str, None] = "0002_document_deleted_at"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("chat_session", sa.Column("deleted_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("chat_session", "deleted_at")
