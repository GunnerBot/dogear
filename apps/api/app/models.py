"""SQLAlchemy 2.x ORM models - the frozen Phase 0 data model.

Every business-owned table carries ``business_id``; queries must scope by it
(the top tenancy invariant). See app/repository.py.
"""

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    JSON,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    mapped_column,
    relationship,
    validates,
)

# JSONB on Postgres, plain JSON elsewhere (e.g. sqlite in tests).
Json = JSON().with_variant(JSONB, "postgresql")


def normalise_text(value: str) -> str:
    """Folds text to the form lexical search matches on.

    Lowercase, alphanumerics only. Dropping every separator (space, hyphen,
    underscore, period, newline, punctuation) is what makes ``QS-207-F1``,
    ``QS 207 F1``, ``qs207f1`` and a PDF extraction that split the token across
    a line break all collapse to the same string, so a substring test on this
    form is case-, separator- and layout-blind.

    Args:
      value: Raw text (a page body, a filename, or a query literal).

    Returns:
      The match form of ``value``; empty when it holds no alphanumerics.
    """
    return "".join(char for char in value.lower() if char.isalnum())


class Base(DeclarativeBase):
    pass


class DocumentStatus(str, enum.Enum):
    uploading = "uploading"
    indexing = "indexing"
    ready = "ready"
    failed = "failed"


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(Uuid, primary_key=True, default=uuid.uuid4)


def _created_at() -> Mapped[datetime]:
    return mapped_column(server_default=func.now())


class Business(Base):
    __tablename__ = "business"

    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = _created_at()


class User(Base):
    __tablename__ = "user"

    id: Mapped[uuid.UUID] = _uuid_pk()
    business_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("business.id"))
    email: Mapped[str] = mapped_column(String(320))
    created_at: Mapped[datetime] = _created_at()


class Document(Base):
    __tablename__ = "document"

    id: Mapped[uuid.UUID] = _uuid_pk()
    business_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("business.id"), index=True)
    uploaded_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("user.id"))
    filename: Mapped[str] = mapped_column(String(1024))
    s3_key: Mapped[str] = mapped_column(String(1024))
    # The engine-produced, text-bearing PDF for a converted/OCR'd source (Word or
    # scanned PDF). Null for a text-PDF upload, whose original is already viewable.
    # ``/documents/{id}/file`` serves this when set so the viewer always gets a PDF.
    viewable_s3_key: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    status: Mapped[DocumentStatus] = mapped_column(
        Enum(DocumentStatus, name="document_status"),
        default=DocumentStatus.uploading,
    )
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = _created_at()
    # Soft-delete marker: set to hide a document from the owner's list/detail and
    # chat scope, while its tree/file stay resolvable for past citations.
    deleted_at: Mapped[datetime | None] = mapped_column(nullable=True)


class DocumentTree(Base):
    __tablename__ = "document_tree"

    id: Mapped[uuid.UUID] = _uuid_pk()
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("document.id"), index=True)
    tree: Mapped[dict] = mapped_column(Json)
    created_at: Mapped[datetime] = _created_at()


class DocumentPage(Base):
    """Per-page text of a document's indexed (text-bearing) PDF.

    The substrate for vectorless lexical search: ``document_tree`` holds only
    titles and summaries, so a literal string living in the body would otherwise
    be unfindable. ``page_no`` is 1-based and aligns with the tree's
    ``start_index``/``end_index`` and with the viewable PDF the frontend renders,
    because the engine extracts it from the same PDF it indexed.

    Postgres additionally carries a generated ``tsv`` tsvector column plus GIN
    (incl. ``gin_trgm_ops``) indexes; those are deliberately migration-only, as
    ``to_tsvector`` cannot be rendered by SQLite (which backs the test suite).
    See ``alembic/versions/0005_document_page.py``.
    """

    __tablename__ = "document_page"
    __table_args__ = (
        Index("ix_document_page_document_id_page_no", "document_id", "page_no"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("document.id"))
    page_no: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    # The match form of ``text`` (see ``normalise_text``), stored rather than
    # computed so the literal probe is one indexable predicate. Unlike ``tsv``
    # it is an ordinary column the application fills, because SQLite cannot
    # generate it and the test suite must search the same way Postgres does.
    norm_text: Mapped[str] = mapped_column(Text)
    # Which extractor produced ``text``: ``engine`` for the worker's ingest
    # path, or the backfill's own label (``pypdf+pdftotext`` for the union of
    # both, ``pypdf`` when poppler is absent). Two writers with two lossy
    # extractors and no record of which ran made a recall miss unattributable.
    # Null on rows written before the column existed.
    extractor: Mapped[str | None] = mapped_column(String(64), nullable=True)

    @validates("text")
    def _sync_norm_text(self, _key: str, value: str) -> str:
        """Keeps ``norm_text`` in step with ``text`` on every write path.

        A page inserted without its match form would be silently unsearchable -
        a recall hole, which is the one defect this table exists to prevent -
        so the sync lives on the model rather than in each caller.
        """
        self.norm_text = normalise_text(value)
        return value


class IngestionJob(Base):
    __tablename__ = "ingestion_job"

    id: Mapped[uuid.UUID] = _uuid_pk()
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("document.id"), index=True)
    status: Mapped[str] = mapped_column(String(32))
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now()
    )


class ChatSession(Base):
    __tablename__ = "chat_session"

    id: Mapped[uuid.UUID] = _uuid_pk()
    business_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("business.id"), index=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("user.id"))
    title: Mapped[str | None] = mapped_column(String(512), nullable=True)
    created_at: Mapped[datetime] = _created_at()
    # Soft-delete marker: set to hide a session from the owner's list; the row
    # and its messages/references survive.
    deleted_at: Mapped[datetime | None] = mapped_column(nullable=True)


class Message(Base):
    __tablename__ = "message"

    id: Mapped[uuid.UUID] = _uuid_pk()
    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("chat_session.id"), index=True
    )
    role: Mapped[str] = mapped_column(String(32))
    content: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()
    # Citations for an assistant turn (empty for user messages); loaded eagerly
    # by list_messages so a reloaded session can rebuild its citation chips.
    references: Mapped[list["Reference"]] = relationship(order_by="Reference.id")


class Reference(Base):
    __tablename__ = "reference"

    id: Mapped[uuid.UUID] = _uuid_pk()
    message_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("message.id"), index=True)
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("document.id"))
    node_id: Mapped[str] = mapped_column(String(255))
    page_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    page_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # The matching page text, not the node summary: for a needle answer the
    # customer needs to see the words that actually matched.
    snippet: Mapped[str | None] = mapped_column(Text, nullable=True)
    # How this citation was found: ``lexical`` (a literal proven in the page
    # body), ``filename`` (proven in the document's name), or ``structural`` (the
    # engine's own reasoning over the tree, with no lexical proof behind it). The
    # UI shows proven sources differently from structural guesses. Null on rows
    # written before the field existed.
    match: Mapped[str | None] = mapped_column(String(32), nullable=True)
