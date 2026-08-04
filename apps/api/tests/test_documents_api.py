"""End-to-end document API: PDF upload creates an indexing document + a queued
job, list/detail return real rows, and reads are tenant-scoped. Storage is an
in-memory fake so no S3/filesystem is touched."""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import queue as job_queue
from app.db import get_db
from app.main import app
from app.models import Base, Business, Document, DocumentStatus, DocumentTree, IngestionJob, User
from app.storage import get_storage

_PDF = b"%PDF-1.4\nfake pdf body\n%%EOF\n"
_DOCX = b"PK\x03\x04fake docx zip body"
_DOCX_CT = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)


class InMemoryStorage:
    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}

    def put(self, key: str, data: bytes) -> None:
        self.blobs[key] = data

    def get(self, key: str) -> bytes:
        return self.blobs[key]


@pytest.fixture
def storage() -> InMemoryStorage:
    return InMemoryStorage()


@pytest.fixture
def session_factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    # Enforce foreign keys so the suite reproduces Postgres behavior: without
    # provisioned business/user rows, an upload would fail document FKs.
    @event.listens_for(engine, "connect")
    def _fk_on(dbapi_conn, _record):
        dbapi_conn.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)


@pytest.fixture
def client(session_factory, storage) -> TestClient:
    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_storage] = lambda: storage
    yield TestClient(app)
    app.dependency_overrides.clear()


def _headers() -> dict[str, str]:
    """Identity headers for a fresh business + user (one distinct owner)."""
    return {
        "X-Business-Id": str(uuid.uuid4()),
        "X-User-Id": str(uuid.uuid4()),
    }


def _upload(
    client, headers, name="report.pdf", body=_PDF, content_type="application/pdf"
):
    return client.post(
        "/documents",
        headers=headers,
        files={"file": (name, body, content_type)},
    )


def test_upload_creates_indexing_document_and_job(client, storage, session_factory):
    resp = _upload(client, _headers())
    assert resp.status_code == 201
    payload = resp.json()
    assert payload["status"] == "indexing"
    assert payload["filename"] == "report.pdf"

    # Bytes landed in storage, and a queued job was enqueued.
    assert len(storage.blobs) == 1
    with session_factory() as db:
        jobs = db.query(IngestionJob).all()
        assert len(jobs) == 1
        assert jobs[0].status == job_queue.QUEUED
        assert str(jobs[0].document_id) == payload["id"]


def test_upload_auto_provisions_business_and_user(client, session_factory):
    """A brand-new (business, user) from headers works end to end: the tenant
    rows are auto-created, so the document FKs resolve (no manual seeding)."""
    headers = _headers()
    resp = _upload(client, headers)
    assert resp.status_code == 201

    with session_factory() as db:
        biz = db.get(Business, uuid.UUID(headers["X-Business-Id"]))
        user = db.get(User, uuid.UUID(headers["X-User-Id"]))
        assert biz is not None
        assert user is not None and user.business_id == biz.id

    # Idempotent: a second upload with the same ids reuses the rows, not dupes.
    assert _upload(client, headers).status_code == 201
    with session_factory() as db:
        assert db.query(Business).count() == 1
        assert db.query(User).count() == 1


def test_get_document_returns_row(client):
    headers = _headers()
    doc_id = _upload(client, headers).json()["id"]
    resp = client.get(f"/documents/{doc_id}", headers=headers)
    assert resp.status_code == 200
    assert resp.json()["id"] == doc_id


def test_list_returns_uploaded_documents(client):
    headers = _headers()
    _upload(client, headers, name="a.pdf")
    _upload(client, headers, name="b.pdf")
    resp = client.get("/documents", headers=headers)
    assert resp.status_code == 200
    assert {d["filename"] for d in resp.json()} == {"a.pdf", "b.pdf"}


def test_upload_accepts_docx(client, storage, session_factory):
    resp = _upload(
        client, _headers(), name="report.docx", body=_DOCX, content_type=_DOCX_CT
    )
    assert resp.status_code == 201
    payload = resp.json()
    assert payload["status"] == "indexing"
    assert payload["filename"] == "report.docx"
    # The original docx bytes land in storage and a job is queued.
    assert list(storage.blobs.values()) == [_DOCX]
    with session_factory() as db:
        assert db.query(IngestionJob).count() == 1


def test_upload_rejects_docx_extension_with_bad_magic(client):
    resp = _upload(
        client, _headers(), name="report.docx", body=b"not a zip", content_type=_DOCX_CT
    )
    assert resp.status_code == 415


def test_file_serves_engine_viewable_pdf_for_docx_source(client, storage, session_factory):
    """For a docx-sourced doc the worker stored a converted PDF under
    ``viewable_s3_key``; ``/file`` serves that real PDF, not the docx bytes."""
    owner = _headers()
    doc_id = _upload(
        client, owner, name="report.docx", body=_DOCX, content_type=_DOCX_CT
    ).json()["id"]

    # Simulate the worker: engine returned a converted PDF stored as the viewable.
    converted = b"%PDF-1.4\nconverted from docx\n%%EOF\n"
    viewable_key = f"converted/{doc_id}.pdf"
    storage.put(viewable_key, converted)
    with session_factory() as db:
        db.get(Document, uuid.UUID(doc_id)).viewable_s3_key = viewable_key
        db.commit()

    resp = client.get(f"/documents/{doc_id}/file", headers=owner)
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/pdf"
    assert resp.content == converted  # the PDF, not the original docx


def test_upload_rejects_non_pdf(client):
    resp = _upload(client, _headers(), name="notes.txt", content_type="text/plain")
    assert resp.status_code == 415


def test_upload_rejects_pdf_extension_with_bad_magic(client):
    resp = _upload(client, _headers(), body=b"not really a pdf")
    assert resp.status_code == 415


def test_upload_rejects_empty_file(client):
    resp = _upload(client, _headers(), body=b"")
    assert resp.status_code == 400


def test_documents_are_tenant_scoped(client):
    owner = _headers()  # business A, user A
    other = _headers()  # different business + user
    doc_id = _upload(client, owner).json()["id"]

    # The other tenant cannot see or fetch this document.
    assert client.get("/documents", headers=other).json() == []
    assert client.get(f"/documents/{doc_id}", headers=other).status_code == 404
    # The owner still can.
    assert client.get(f"/documents/{doc_id}", headers=owner).status_code == 200


def test_documents_are_user_scoped(client):
    """A second user in the same business cannot see the first user's doc."""
    biz = uuid.uuid4()
    user_a = {"X-Business-Id": str(biz), "X-User-Id": str(uuid.uuid4())}
    user_b = {"X-Business-Id": str(biz), "X-User-Id": str(uuid.uuid4())}
    doc_id = _upload(client, user_a).json()["id"]

    assert client.get("/documents", headers=user_b).json() == []
    assert client.get(f"/documents/{doc_id}", headers=user_b).status_code == 404
    assert client.get(f"/documents/{doc_id}", headers=user_a).status_code == 200


def test_soft_delete_hides_from_list_but_tree_and_file_resolve(client, session_factory):
    owner = _headers()
    doc_id = _upload(client, owner).json()["id"]
    # Seed a tree as the worker would, so /tree has something to resolve.
    with session_factory() as db:
        db.add(DocumentTree(document_id=uuid.UUID(doc_id), tree={"nodes": ["n1"]}))
        db.commit()

    assert client.delete(f"/documents/{doc_id}", headers=owner).status_code == 204

    # Hidden from list and detail...
    assert client.get("/documents", headers=owner).json() == []
    assert client.get(f"/documents/{doc_id}", headers=owner).status_code == 404
    # ...but the tree and file still resolve for past citations.
    tree_resp = client.get(f"/documents/{doc_id}/tree", headers=owner)
    assert tree_resp.status_code == 200
    assert tree_resp.json()["tree"] == {"nodes": ["n1"]}
    file_resp = client.get(f"/documents/{doc_id}/file", headers=owner)
    assert file_resp.status_code == 200
    assert file_resp.content == _PDF

    # Delete triggered no reindex: the only job is the original upload job.
    with session_factory() as db:
        jobs = db.query(IngestionJob).filter_by(document_id=uuid.UUID(doc_id)).all()
        assert len(jobs) == 1


def test_reindex_resets_status_and_requeues(client, session_factory):
    owner = _headers()
    doc_id = _upload(client, owner).json()["id"]
    # Simulate a completed ingestion: document ready, upload job drained.
    with session_factory() as db:
        db.get(Document, uuid.UUID(doc_id)).status = DocumentStatus.ready
        db.query(IngestionJob).delete()
        db.commit()

    resp = client.post(f"/documents/{doc_id}/reindex", headers=owner)
    assert resp.status_code == 200
    assert resp.json()["status"] == "indexing"

    with session_factory() as db:
        jobs = db.query(IngestionJob).filter_by(document_id=uuid.UUID(doc_id)).all()
        assert len(jobs) == 1
        assert jobs[0].status == job_queue.QUEUED
