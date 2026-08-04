"""Isolation invariants: document reads are scoped by business_id AND uploader,
so neither another tenant nor another user in the same tenant can see a
document they did not upload."""

import uuid

from app import repository
from app.models import Business, User

from .conftest import make_business_with_document


def test_list_documents_excludes_other_tenant_rows(db):
    biz_a, user_a, doc_a = make_business_with_document(db, "acme")
    _, _, doc_b = make_business_with_document(db, "globex")

    docs = repository.list_documents(db, biz_a.id, user_a.id)

    ids = {d.id for d in docs}
    assert ids == {doc_a.id}
    assert doc_b.id not in ids


def test_get_document_blocks_cross_tenant_access(db):
    biz_a, user_a, _ = make_business_with_document(db, "acme")
    _, _, doc_b = make_business_with_document(db, "globex")

    # Business A asks for Business B's document by id -> must not resolve.
    assert repository.get_document(db, biz_a.id, user_a.id, doc_b.id) is None


def test_documents_are_scoped_to_the_uploading_user(db):
    """Cross-USER isolation: a second user in the same business cannot see or
    fetch a document uploaded by the first user."""
    biz = Business(id=uuid.uuid4(), name="acme")
    user_a = User(id=uuid.uuid4(), business_id=biz.id, email="a@example.com")
    user_b = User(id=uuid.uuid4(), business_id=biz.id, email="b@example.com")
    db.add_all([biz, user_a, user_b])
    db.flush()
    doc_a = repository.create_document(
        db, biz.id, user_a.id, filename="a.pdf", s3_key="acme/a.pdf"
    )
    doc_b = repository.create_document(
        db, biz.id, user_b.id, filename="b.pdf", s3_key="acme/b.pdf"
    )
    db.commit()

    # Each user lists only their own document, even within one business.
    assert {d.id for d in repository.list_documents(db, biz.id, user_a.id)} == {
        doc_a.id
    }
    assert {d.id for d in repository.list_documents(db, biz.id, user_b.id)} == {
        doc_b.id
    }
    # User A cannot fetch user B's document by id.
    assert repository.get_document(db, biz.id, user_a.id, doc_b.id) is None


def test_created_document_is_scoped_to_its_owner(db):
    biz_a, user_a, _ = make_business_with_document(db, "acme")
    biz_b, user_b, _ = make_business_with_document(db, "globex")

    created = repository.create_document(
        db, biz_a.id, user_a.id, filename="new.pdf", s3_key="acme/new.pdf"
    )
    db.commit()

    # Visible to its owner, invisible to the other tenant's user.
    assert created.id in {d.id for d in repository.list_documents(db, biz_a.id, user_a.id)}
    assert created.id not in {
        d.id for d in repository.list_documents(db, biz_b.id, user_b.id)
    }
    assert repository.get_document(db, biz_b.id, user_b.id, created.id) is None


def test_list_messages_blocks_cross_tenant_session(db):
    biz_a, user_a, _ = make_business_with_document(db, "acme")
    unknown_session = uuid.uuid4()

    # Session not owned by (or unknown to) the user -> None, not [].
    assert (
        repository.list_messages(db, biz_a.id, user_a.id, unknown_session) is None
    )
