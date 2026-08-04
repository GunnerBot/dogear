"""Ingestion worker: turns queued jobs into indexed documents.

For each job it fetches the PDF from storage, calls the dogear-engine ``/index``
endpoint, persists the returned tree and per-page text, and drives the document
to ``ready`` (or
``failed`` after exhausting retries). Processing is idempotent per job: a job
whose document is already ``ready`` is a no-op.

Run as a standalone process: ``python -m app.worker``.
"""

import base64
import time
import uuid

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app import queue as job_queue
from app.config import get_settings
from app.db import SessionLocal
from app.engine_client import EngineClient, EngineError
from app.models import (
    Document,
    DocumentPage,
    DocumentStatus,
    DocumentTree,
    IngestionJob,
)

# Recorded on pages that came back from the engine's ``/index``. What the engine
# extracts with is the engine's business; what matters here is that these rows
# did not come from ``app/backfill.py``, which uses a different extractor.
ENGINE_EXTRACTOR = "engine"


def process_job(
    db: Session,
    job: IngestionJob,
    storage,
    engine,
    max_attempts: int,
) -> None:
    """Processes one claimed job to a terminal state and commits.

    Idempotent: if the document is already ``ready`` the job is marked done
    without re-indexing (so a redelivered or retried job never double-indexes).
    """
    document = db.get(Document, job.document_id)
    if document is None:
        job.status = job_queue.FAILED
        job.error = "document not found"
        db.commit()
        return

    if document.status == DocumentStatus.ready:
        job.status = job_queue.DONE
        db.commit()
        return

    job.attempts += 1
    try:
        file_bytes = storage.get(document.s3_key)
        result = engine.index(str(document.id), file_bytes, document.filename)
        # A converted (Word) or OCR'd (scanned PDF) source rides back as a
        # text-bearing PDF; store it as the viewable file so /file serves a real
        # PDF whose pages line up with the tree's citations. Kept out of the
        # persisted tree (it can be megabytes). Text PDFs return None: the
        # original upload is already viewable.
        viewable_b64 = result.pop("viewable_pdf_base64", None)
        if viewable_b64:
            viewable_key = f"{document.business_id}/{document.id}/viewable.pdf"
            storage.put(viewable_key, base64.b64decode(viewable_b64))
            document.viewable_s3_key = viewable_key
        # Per-page text lands in its own table (and out of the tree JSON, which
        # it would otherwise bloat by megabytes). An engine that predates the
        # contract sends no ``pages``: leave the document's pages untouched
        # rather than failing an otherwise good index.
        pages = result.pop("pages", None)
        if pages:
            replace_pages(db, document.id, pages, extractor=ENGINE_EXTRACTOR)
        _persist_tree(db, document.id, result)
        document.status = DocumentStatus.ready
        # ``pages`` is one entry per page of the PDF that was actually indexed,
        # so its length is the page count - including blank pages, which
        # ``replace_pages`` drops from the search table but which are still
        # pages of the document. The engine has never sent a ``page_count``
        # field, so reading one alone left every document's count null and the
        # library's Pages column showing "-"; it is kept as a fallback only for
        # a peer that does send it.
        page_count = result.get("page_count") if isinstance(result, dict) else None
        if pages:
            document.page_count = len(pages)
        elif isinstance(page_count, int):
            document.page_count = page_count
        job.status = job_queue.DONE
        job.error = None
    except (EngineError, OSError, KeyError, ValueError) as exc:
        job.error = str(exc)
        if job.attempts >= max_attempts:
            job.status = job_queue.FAILED
            document.status = DocumentStatus.failed
        else:
            job.status = job_queue.QUEUED  # requeue for another attempt
    db.commit()


def _persist_tree(db: Session, document_id: uuid.UUID, tree: dict) -> None:
    """Upserts the tree: replaces an existing row (reindex) or inserts a new one.
    Kept single-row so a reindex overwrites the prior tree in place."""
    existing = db.scalar(
        select(DocumentTree).where(DocumentTree.document_id == document_id)
    )
    if existing is None:
        db.add(DocumentTree(document_id=document_id, tree=tree))
    else:
        existing.tree = tree


def replace_pages(
    db: Session,
    document_id: uuid.UUID,
    pages: list[dict],
    extractor: str | None = None,
) -> int:
    """Replaces a document's per-page text with ``pages``. Returns rows written.

    Delete-then-insert, so a reindex (or a re-run of the backfill) overwrites
    rather than accumulating duplicate pages. Malformed or blank entries are
    dropped: an empty page carries nothing to search and ``text`` is NOT NULL.

    Args:
      db: Session.
      document_id: Document whose pages these are.
      pages: ``{page_no, text}`` entries.
      extractor: What produced the text, recorded on every row. Two writers
        fill this table with two differently-lossy extractors, so which one ran
        is part of the data, not folklore.
    """
    db.execute(delete(DocumentPage).where(DocumentPage.document_id == document_id))
    written = 0
    for page in pages:
        if not isinstance(page, dict):
            continue
        page_no = page.get("page_no")
        text = page.get("text")
        if not isinstance(page_no, int) or not isinstance(text, str):
            continue
        if not text.strip():
            continue
        db.add(
            DocumentPage(
                document_id=document_id,
                page_no=page_no,
                text=text,
                extractor=extractor,
            )
        )
        written += 1
    db.flush()
    return written


def run_once(db: Session, storage, engine, max_attempts: int) -> IngestionJob | None:
    """Claims and processes a single job. Returns it, or None if none queued."""
    job = job_queue.DbJobQueue().claim_next(db)
    if job is None:
        return None
    process_job(db, job, storage, engine, max_attempts)
    return job


def run_forever(poll_interval: float = 2.0) -> None:  # pragma: no cover
    """Polls the queue forever, one job per session."""
    from app.storage import get_storage

    settings = get_settings()
    storage = get_storage()
    engine = EngineClient(
        settings.engine_url,
        index_timeout=settings.engine_index_timeout,
        retrieve_timeout=settings.engine_retrieve_timeout,
    )
    while True:
        db = SessionLocal()
        try:
            processed = run_once(db, storage, engine, settings.max_ingestion_attempts)
        finally:
            db.close()
        if processed is None:
            time.sleep(poll_interval)


if __name__ == "__main__":  # pragma: no cover
    run_forever()
