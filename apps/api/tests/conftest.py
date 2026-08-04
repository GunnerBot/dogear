"""Test fixtures: an isolated in-memory SQLite DB with the full schema."""

import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.models import Base, Business, Document, User


@pytest.fixture
def db() -> Session:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()


def make_business_with_document(
    db: Session, name: str
) -> tuple[Business, User, Document]:
    """Seed a business, a user, and one document that user owns."""
    biz = Business(id=uuid.uuid4(), name=name)
    user = User(id=uuid.uuid4(), business_id=biz.id, email=f"{name}@example.com")
    doc = Document(
        id=uuid.uuid4(),
        business_id=biz.id,
        uploaded_by=user.id,
        filename=f"{name}.pdf",
        s3_key=f"{name}/doc.pdf",
    )
    db.add_all([biz, user, doc])
    db.commit()
    return biz, user, doc
