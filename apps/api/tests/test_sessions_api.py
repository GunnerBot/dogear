"""Chat session soft-delete: DELETE /sessions/{id} hides a session from the
owner's list while retaining the row and its messages, and a user cannot delete
another user's session."""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import get_db
from app.main import app
from app.models import Base, ChatSession, Message


@pytest.fixture
def session_factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)


@pytest.fixture
def client(session_factory) -> TestClient:
    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    yield TestClient(app)
    app.dependency_overrides.clear()


def _headers() -> dict[str, str]:
    """Identity headers for a fresh business + user (one distinct owner)."""
    return {
        "X-Business-Id": str(uuid.uuid4()),
        "X-User-Id": str(uuid.uuid4()),
    }


def _create_session(client, headers, title="chat") -> str:
    resp = client.post("/sessions", json={"title": title}, headers=headers)
    assert resp.status_code == 201
    return resp.json()["id"]


def test_soft_delete_hides_session_but_retains_row_and_messages(
    client, session_factory
):
    owner = _headers()
    session_id = _create_session(client, owner)
    # Seed a message as the chat flow would, so retention is observable.
    with session_factory() as db:
        db.add(Message(session_id=uuid.UUID(session_id), role="user", content="hi"))
        db.commit()

    assert client.delete(f"/sessions/{session_id}", headers=owner).status_code == 204

    # Hidden from the owner's list...
    assert client.get("/sessions", headers=owner).json() == []

    # ...but the row and its messages survive.
    with session_factory() as db:
        row = db.get(ChatSession, uuid.UUID(session_id))
        assert row is not None
        assert row.deleted_at is not None
        messages = (
            db.query(Message).filter_by(session_id=uuid.UUID(session_id)).all()
        )
        assert [m.content for m in messages] == ["hi"]


def test_cannot_delete_another_users_session(client):
    owner = _headers()
    other = _headers()
    session_id = _create_session(client, owner)

    # A different user (even in another tenant) cannot delete it -> 404...
    assert client.delete(f"/sessions/{session_id}", headers=other).status_code == 404
    # ...and it stays visible to its owner.
    ids = {s["id"] for s in client.get("/sessions", headers=owner).json()}
    assert session_id in ids
