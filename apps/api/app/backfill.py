"""Backfills ``document_page`` for documents indexed before per-page text existed.

Text is re-extracted locally from the PDF already sitting in object storage -
the engine-produced viewable PDF when there is one, otherwise the original
upload - so this never re-runs PageIndex and never spends LLM tokens. Page
numbers therefore still line up with the tree, because the viewable PDF *is* the
PDF the engine indexed.

Idempotent: documents that already have pages are skipped, and a document that
is re-extracted has its pages replaced rather than duplicated.

Run as a one-off: ``python -m app.backfill``.
"""

import io
import subprocess
from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import SessionLocal
from app.models import Document, DocumentPage, DocumentStatus, normalise_text
from app.storage import ObjectStorage
from app.worker import replace_pages

# Injected in tests so they need no real PDF (and no pypdf).
# Returns the pages and the label recorded against them.
PageExtractor = Callable[[bytes], tuple[list[dict], str]]

# pdftotext separates pages with a form feed.
_PAGE_BREAK = "\x0c"
# Shortest line worth merging in from the second extractor. Below this it is
# layout debris ("1", "X") rather than content.
_MIN_MERGE_CHARS = 3


def extract_pypdf(pdf_bytes: bytes) -> list[str]:
    """Per-page text via pypdf, one entry per PDF page, blanks preserved."""
    from pypdf import PdfReader  # Lazy: only this path needs a PDF parser.

    reader = PdfReader(io.BytesIO(pdf_bytes))
    return [(page.extract_text() or "") for page in reader.pages]


def extract_pdftotext(pdf_bytes: bytes) -> list[str]:
    """Per-page text via poppler's ``pdftotext -layout``, or [] if it is absent.

    Optional on purpose: the union degrades to pypdf alone on a host without
    poppler rather than failing the backfill, and the recorded label says which
    of the two actually ran.
    """
    try:
        completed = subprocess.run(
            ["pdftotext", "-layout", "-", "-"],
            input=pdf_bytes,
            capture_output=True,
            check=True,
        )
    except (FileNotFoundError, subprocess.CalledProcessError):
        return []
    return completed.stdout.decode("utf-8", "replace").split(_PAGE_BREAK)


def merge_page(primary: str, secondary: str) -> str:
    """``primary`` plus every line of ``secondary`` it does not already hold.

    The union, and the reason it is a union rather than a choice. Both
    extractors are lossy, in different places and both measurably: over 171 real
    cases ``pdftotext -layout`` scores 87.7% because it splits a form header
    table into a label row and a value row, so ``"Effective Date 04/24/26"``
    exists as one findable string only under pypdf; pypdf scores 90.1% but drops
    roughly three quarters of one scanned sheet's only data page. Swapping one
    for the other trades one set of misses for another.

    Merging by *line* rather than by page is what keeps the union from doubling
    the stored text, and with it the search budget: where the two agree,
    ``secondary``'s lines are already substrings of ``primary`` and add nothing;
    only genuinely missing content survives.
    """
    known = normalise_text(primary)
    seen: set[str] = set()
    added = []
    for line in secondary.splitlines():
        norm = normalise_text(line)
        if len(norm) < _MIN_MERGE_CHARS or norm in known or norm in seen:
            continue
        seen.add(norm)
        added.append(line.rstrip())
    return "\n".join([primary.rstrip(), *added]).strip() if added else primary


def extract_pages(pdf_bytes: bytes) -> tuple[list[dict], str]:
    """Extracts 1-based per-page text as the union of both extractors.

    Returns:
      ``(pages, extractor)`` - blank pages dropped, and the label recorded
      against every row: ``pypdf+pdftotext`` when both ran, ``pypdf`` when
      poppler is not on this host.
    """
    primary = extract_pypdf(pdf_bytes)
    secondary = extract_pdftotext(pdf_bytes)
    label = "pypdf+pdftotext" if secondary else "pypdf"
    pages = []
    for page_no, text in enumerate(primary, start=1):
        other = secondary[page_no - 1] if page_no <= len(secondary) else ""
        merged = merge_page(text, other)
        if merged.strip():
            pages.append({"page_no": page_no, "text": merged})
    return pages, label


def _pending_documents(db: Session) -> list[Document]:
    """Ready, non-deleted documents that have no page text yet.

    A document that yields no text at all (an image-only scan the engine never
    OCR'd) stays pending and is re-attempted on the next run.
    """
    has_pages = (
        select(DocumentPage.document_id)
        .where(DocumentPage.document_id == Document.id)
        .exists()
    )
    stmt = (
        select(Document)
        .where(
            Document.status == DocumentStatus.ready,
            Document.deleted_at.is_(None),
            ~has_pages,
        )
        .order_by(Document.created_at.asc())
    )
    return list(db.scalars(stmt))


def backfill_document(
    db: Session,
    document: Document,
    storage: ObjectStorage,
    extract: PageExtractor = extract_pages,
) -> int:
    """Extracts and persists one document's pages. Returns rows written."""
    key = document.viewable_s3_key or document.s3_key
    pages, label = extract(storage.get(key))
    return replace_pages(db, document.id, pages, extractor=label)


def backfill(
    db: Session, storage: ObjectStorage, extract: PageExtractor = extract_pages
) -> tuple[int, int, int]:
    """Backfills every pending document. Returns (done, pages, failed).

    One document per transaction: a PDF that cannot be parsed is reported and
    skipped, leaving the rest of the run intact.
    """
    done = pages = failed = 0
    for document in _pending_documents(db):
        try:
            written = backfill_document(db, document, storage, extract)
            db.commit()
        except Exception as exc:  # noqa: BLE001 - one bad PDF must not end the run.
            db.rollback()
            failed += 1
            print(f"failed {document.id} ({document.filename}): {exc}")
            continue
        done += 1
        pages += written
        print(f"ok {document.id} ({document.filename}): {written} pages")
    return done, pages, failed


def main() -> None:  # pragma: no cover - thin process wrapper.
    """Runs the backfill against the configured database and object storage."""
    from app.storage import get_storage

    db = SessionLocal()
    try:
        done, pages, failed = backfill(db, get_storage())
    finally:
        db.close()
    print(f"backfilled {done} documents, {pages} pages, {failed} failed")


if __name__ == "__main__":  # pragma: no cover
    main()
