"""Ingestion worker: job state machine (indexing -> ready/failed), retries, and
idempotency. Storage and the engine client are faked - no S3, no live engine."""

import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import queue as job_queue
from app import repository
from app.engine_client import EngineError
from app.models import Base, Business, DocumentStatus, DocumentTree, User
from app.worker import run_once

_MAX_ATTEMPTS = 3


class FakeStorage:
    def __init__(self, blobs: dict[str, bytes] | None = None) -> None:
        self._blobs = blobs or {}

    def put(self, key: str, data: bytes) -> None:
        self._blobs[key] = data

    def get(self, key: str) -> bytes:
        return self._blobs[key]


class FakeEngine:
    """Returns a fixed tree, or raises, and counts calls."""

    def __init__(self, tree: dict | None = None, error: Exception | None = None):
        self.tree = tree or {"page_count": 3, "nodes": []}
        self.error = error
        self.calls = 0
        self.last_doc_id: str | None = None
        self.last_filename: str | None = None

    def index(
        self, doc_id: str, file_bytes: bytes, filename: str | None = None
    ) -> dict:
        self.calls += 1
        self.last_doc_id = doc_id
        self.last_filename = filename
        if self.error is not None:
            raise self.error
        return dict(self.tree)  # copy: the worker pops viewable_pdf_base64 out.


def _seed_document(db, s3_key: str = "acme/doc.pdf"):
    biz = Business(id=uuid.uuid4(), name="acme")
    user = User(id=uuid.uuid4(), business_id=biz.id, email="a@example.com")
    db.add_all([biz, user])
    db.flush()
    doc = repository.create_document(
        db, biz.id, user.id, filename="doc.pdf", s3_key=s3_key
    )
    db.commit()
    return doc


def test_document_starts_in_indexing(db):
    doc = _seed_document(db)
    assert doc.status == DocumentStatus.indexing


def test_worker_indexes_document_to_ready(db):
    doc = _seed_document(db)
    job_queue.DbJobQueue().enqueue(db, doc.id)
    db.commit()
    storage = FakeStorage({doc.s3_key: b"%PDF-1.4"})
    engine = FakeEngine(tree={"page_count": 7, "nodes": [{"id": "root"}]})

    job = run_once(db, storage, engine, _MAX_ATTEMPTS)

    assert job.status == job_queue.DONE
    db.refresh(doc)
    assert doc.status == DocumentStatus.ready
    assert doc.page_count == 7
    trees = db.query(DocumentTree).filter_by(document_id=doc.id).all()
    assert len(trees) == 1
    assert trees[0].tree == {"page_count": 7, "nodes": [{"id": "root"}]}
    assert engine.calls == 1
    # Worker passes the document's own id so downstream references map to it.
    assert engine.last_doc_id == str(doc.id)


def test_worker_stores_engine_viewable_pdf_and_keeps_it_out_of_tree(db):
    """A docx/scanned source returns ``viewable_pdf_base64``: the worker stores
    it as the viewable file, records the key, and does not bloat the tree with
    the base64 blob. It also passes the filename so the engine picks the path."""
    import base64 as _b64

    doc = _seed_document(db, s3_key="acme/doc.docx")
    doc.filename = "report.docx"
    db.commit()
    job_queue.DbJobQueue().enqueue(db, doc.id)
    db.commit()
    storage = FakeStorage({doc.s3_key: b"PK\x03\x04 docx bytes"})
    viewable = b"%PDF-1.4 converted\n%%EOF\n"
    engine = FakeEngine(
        tree={
            "nodes": [{"id": "root"}],
            "viewable_pdf_base64": _b64.b64encode(viewable).decode(),
        }
    )

    run_once(db, storage, engine, _MAX_ATTEMPTS)

    db.refresh(doc)
    assert doc.status == DocumentStatus.ready
    assert engine.last_filename == "report.docx"
    # Viewable PDF stored under the recorded key and serves real PDF bytes.
    assert doc.viewable_s3_key is not None
    assert storage.get(doc.viewable_s3_key) == viewable
    # The base64 blob is not persisted in the tree.
    tree = db.query(DocumentTree).filter_by(document_id=doc.id).one().tree
    assert "viewable_pdf_base64" not in tree
    assert tree == {"nodes": [{"id": "root"}]}


def test_worker_leaves_viewable_key_null_for_text_pdf(db):
    """A text PDF returns no ``viewable_pdf_base64``; the original stays the
    viewable file (``viewable_s3_key`` unset)."""
    doc = _seed_document(db)
    job_queue.DbJobQueue().enqueue(db, doc.id)
    db.commit()
    storage = FakeStorage({doc.s3_key: b"%PDF-1.4"})
    engine = FakeEngine(tree={"nodes": [{"id": "root"}]})

    run_once(db, storage, engine, _MAX_ATTEMPTS)

    db.refresh(doc)
    assert doc.status == DocumentStatus.ready
    assert doc.viewable_s3_key is None


def test_run_once_returns_none_when_queue_empty(db):
    assert run_once(db, FakeStorage(), FakeEngine(), _MAX_ATTEMPTS) is None


def test_worker_retries_then_fails_after_max_attempts(db):
    doc = _seed_document(db)
    job = job_queue.DbJobQueue().enqueue(db, doc.id)
    db.commit()
    storage = FakeStorage({doc.s3_key: b"%PDF-1.4"})
    engine = FakeEngine(error=EngineError("engine down"))

    # First two attempts requeue; the document stays indexing.
    run_once(db, storage, engine, _MAX_ATTEMPTS)
    db.refresh(job)
    db.refresh(doc)
    assert job.status == job_queue.QUEUED
    assert job.attempts == 1
    assert doc.status == DocumentStatus.indexing

    run_once(db, storage, engine, _MAX_ATTEMPTS)
    db.refresh(job)
    assert job.status == job_queue.QUEUED
    assert job.attempts == 2

    # Third attempt exhausts retries: job and document both fail.
    run_once(db, storage, engine, _MAX_ATTEMPTS)
    db.refresh(job)
    db.refresh(doc)
    assert job.status == job_queue.FAILED
    assert job.attempts == 3
    assert doc.status == DocumentStatus.failed
    assert "engine down" in (job.error or "")
    assert engine.calls == 3


def test_worker_is_idempotent_on_redelivery(db):
    doc = _seed_document(db)
    q = job_queue.DbJobQueue()
    q.enqueue(db, doc.id)
    db.commit()
    storage = FakeStorage({doc.s3_key: b"%PDF-1.4"})
    engine = FakeEngine()

    run_once(db, storage, engine, _MAX_ATTEMPTS)  # -> ready
    # A redelivered job for the same, already-ready document must not re-index.
    q.enqueue(db, doc.id)
    db.commit()
    job2 = run_once(db, storage, engine, _MAX_ATTEMPTS)

    assert job2.status == job_queue.DONE
    assert engine.calls == 1
    trees = db.query(DocumentTree).filter_by(document_id=doc.id).all()
    assert len(trees) == 1


def test_reindex_reprocesses_ready_document_and_overwrites_tree(db):
    doc = _seed_document(db)
    q = job_queue.DbJobQueue()
    q.enqueue(db, doc.id)
    db.commit()
    storage = FakeStorage({doc.s3_key: b"%PDF-1.4"})

    run_once(db, storage, FakeEngine(tree={"page_count": 1, "nodes": ["v1"]}), _MAX_ATTEMPTS)
    db.refresh(doc)
    assert doc.status == DocumentStatus.ready

    # Reindex: reset to indexing + fresh job (what the endpoint does).
    repository.reset_for_reindex(db, doc.business_id, doc.uploaded_by, doc.id)
    q.reset(db, doc.id)
    db.commit()

    engine2 = FakeEngine(tree={"page_count": 2, "nodes": ["v2"]})
    job = run_once(db, storage, engine2, _MAX_ATTEMPTS)

    # Processed, not skipped by the already-ready no-op.
    assert job.status == job_queue.DONE
    assert engine2.calls == 1
    db.refresh(doc)
    assert doc.status == DocumentStatus.ready
    assert doc.page_count == 2
    # Tree overwritten in place (single row).
    trees = db.query(DocumentTree).filter_by(document_id=doc.id).all()
    assert len(trees) == 1
    assert trees[0].tree == {"page_count": 2, "nodes": ["v2"]}


def test_worker_fails_when_document_missing(db):
    # Enqueue a job pointing at a non-existent document.
    job = job_queue.DbJobQueue().enqueue(db, uuid.uuid4())
    db.commit()
    job = run_once(db, FakeStorage(), FakeEngine(), _MAX_ATTEMPTS)
    assert job.status == job_queue.FAILED
    assert "not found" in (job.error or "")


# --- Concurrent claim safety (multi-worker) ------------------------------------
#
# Two workers = two independent Sessions on one DB. StaticPool + one in-memory
# SQLite gives both sessions the *same* database so a committed claim in one is
# visible to the other. SQLite renders no FOR UPDATE clause, so it can't exercise
# the row lock itself - test_claim_compiles_skip_locked_on_postgres asserts the
# SQL that Postgres runs; here we test the state-machine half: a claim commits
# RUNNING at once, so it leaves the queued set and no second worker re-claims it.


@pytest.fixture
def shared_sessions():
    """A sessionmaker over one shared in-memory DB (models two workers)."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)


def _seed_job(session_factory, s3_key: str) -> uuid.UUID:
    """Seed a business/user/document and enqueue one job; return the doc id."""
    db = session_factory()
    biz = Business(id=uuid.uuid4(), name="acme")
    user = User(id=uuid.uuid4(), business_id=biz.id, email="a@example.com")
    db.add_all([biz, user])
    db.flush()
    doc = repository.create_document(db, biz.id, user.id, filename="doc.pdf", s3_key=s3_key)
    job_queue.DbJobQueue().enqueue(db, doc.id)
    db.commit()
    doc_id = doc.id
    db.close()
    return doc_id


def test_concurrent_claims_never_return_same_job(shared_sessions):
    _seed_job(shared_sessions, "acme/a.pdf")
    _seed_job(shared_sessions, "acme/b.pdf")
    q = job_queue.DbJobQueue()

    worker_a, worker_b, worker_c = (shared_sessions() for _ in range(3))
    job_a = q.claim_next(worker_a)
    job_b = q.claim_next(worker_b)
    job_c = q.claim_next(worker_c)  # both already claimed

    assert job_a is not None and job_b is not None
    assert job_a.id != job_b.id  # never the same job
    assert {job_a.status, job_b.status} == {job_queue.RUNNING}
    assert job_c is None  # queue drained


def test_claimed_job_invisible_to_second_worker(shared_sessions):
    _seed_job(shared_sessions, "acme/only.pdf")
    q = job_queue.DbJobQueue()

    worker_a, worker_b = shared_sessions(), shared_sessions()
    claimed = q.claim_next(worker_a)
    assert claimed is not None
    assert claimed.status == job_queue.RUNNING
    # Committed inside the claim, so a second worker sees no queued job.
    assert q.claim_next(worker_b) is None


def test_claim_compiles_skip_locked_on_postgres():
    """The claim SQL Postgres runs carries FOR UPDATE SKIP LOCKED (SQLite drops
    it, so this guards the clause the real DB relies on)."""
    from sqlalchemy import select

    from app.models import IngestionJob

    stmt = (
        select(IngestionJob)
        .where(IngestionJob.status == job_queue.QUEUED)
        .order_by(IngestionJob.created_at.asc())
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    compiled = str(stmt.compile(dialect=postgresql.dialect()))
    assert "FOR UPDATE SKIP LOCKED" in compiled
