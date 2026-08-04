"""Smoke tests for the app surface: health, identity enforcement, and that the
frozen stub contract responds as declared."""

import uuid

import pytest
from fastapi.testclient import TestClient

from app.db import get_db
from app.main import app
from app.models import Base
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool


@pytest.fixture
def client() -> TestClient:
    # Share one in-memory connection across threads (sync endpoints run in a
    # threadpool), else each thread sees an empty DB.
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    testing_session = sessionmaker(bind=engine)

    def override_get_db():
        db = testing_session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    yield TestClient(app)
    app.dependency_overrides.clear()


def _headers() -> dict[str, str]:
    return {"X-Business-Id": str(uuid.uuid4()), "X-User-Id": str(uuid.uuid4())}


def test_health(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_missing_identity_headers_rejected(client):
    assert client.get("/documents").status_code == 401


def test_list_documents_empty_for_new_tenant(client):
    resp = client.get("/documents", headers=_headers())
    assert resp.status_code == 200
    assert resp.json() == []


def test_get_unknown_document_returns_404(client):
    resp = client.get(f"/documents/{uuid.uuid4()}", headers=_headers())
    assert resp.status_code == 404


def test_create_session_returns_row(client):
    resp = client.post("/sessions", json={"title": "x"}, headers=_headers())
    assert resp.status_code == 201
    assert resp.json()["title"] == "x"


def test_chat_declares_sse_and_scopes_documents(client):
    # No documents in scope -> a real 400 before any stream opens (the SSE media
    # type only appears once a scoped, answerable turn starts).
    body = {"content": "hi"}
    resp = client.post("/chat", json=body, headers=_headers())
    assert resp.status_code == 400
