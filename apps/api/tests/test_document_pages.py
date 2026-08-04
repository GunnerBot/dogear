"""Text storage layer: per-page text (ingest persistence, reindex replacement,
backfill, owner-scoped reads) plus the document filename reaching the engine.
The substrate for vectorless lexical search."""

import io
import uuid

import pytest
from sqlalchemy import select

from app import backfill as backfill_mod
from app import queue as job_queue
from app import repository
from app.models import DocumentPage, DocumentStatus
from app.worker import run_once
from tests.conftest import make_business_with_document
from tests.test_worker import FakeEngine, FakeStorage, _seed_document

_MAX_ATTEMPTS = 3


def _pages(db, document_id) -> list[tuple[int, str]]:
    rows = db.query(DocumentPage).filter_by(document_id=document_id).all()
    return sorted((row.page_no, row.text) for row in rows)


def _index(db, doc, engine, storage=None):
    job_queue.DbJobQueue().enqueue(db, doc.id)
    db.commit()
    return run_once(
        db, storage or FakeStorage({doc.s3_key: b"%PDF-1.4"}), engine, _MAX_ATTEMPTS
    )


# --- Ingest -------------------------------------------------------------------


def test_worker_persists_pages_from_engine_response(db):
    doc = _seed_document(db)
    engine = FakeEngine(
        tree={
            "nodes": [{"id": "root"}],
            "pages": [
                {"page_no": 1, "text": "form FAC-101-F3 revision 0"},
                {"page_no": 2, "text": "temperature log"},
            ],
        }
    )

    _index(db, doc, engine)

    db.refresh(doc)
    assert doc.status == DocumentStatus.ready
    assert _pages(db, doc.id) == [
        (1, "form FAC-101-F3 revision 0"),
        (2, "temperature log"),
    ]
    # Page text is kept out of the tree JSON, like the viewable PDF blob.
    tree = repository.get_document_tree(db, doc.business_id, doc.uploaded_by, doc.id)
    assert "pages" not in tree.tree


def test_page_count_comes_from_the_pages_the_engine_actually_sent(db):
    """``pages`` is the page count, and a blank page still counts as a page.

    The engine has never sent a ``page_count`` field, so reading one alone left
    every real document's count null and the library's Pages column showing "-".
    """
    doc = _seed_document(db)
    engine = FakeEngine(
        tree={
            "nodes": [{"id": "root"}],
            "pages": [
                {"page_no": 1, "text": "form FAC-101-F3 revision 0"},
                {"page_no": 2, "text": ""},
                {"page_no": 3, "text": "temperature log"},
            ],
        }
    )

    _index(db, doc, engine)

    db.refresh(doc)
    assert doc.page_count == 3
    # The blank page is a page of the document but has nothing to search.
    assert _pages(db, doc.id) == [
        (1, "form FAC-101-F3 revision 0"),
        (3, "temperature log"),
    ]


def test_worker_degrades_safely_when_engine_omits_pages(db):
    """An engine predating the contract sends no ``pages``: the job still
    succeeds, it simply stores none."""
    doc = _seed_document(db)

    job = _index(db, doc, FakeEngine(tree={"nodes": [{"id": "root"}]}))

    assert job.status == job_queue.DONE
    db.refresh(doc)
    assert doc.status == DocumentStatus.ready
    assert _pages(db, doc.id) == []


@pytest.mark.parametrize(
    "pages",
    [
        [{"page_no": 1, "text": "   "}],  # blank page: nothing to search
        [{"page_no": "one", "text": "hi"}],  # malformed page number
        ["not-a-page"],
        [{"text": "no page number"}],
    ],
)
def test_worker_drops_unusable_page_entries(db, pages):
    doc = _seed_document(db)

    job = _index(db, doc, FakeEngine(tree={"nodes": [], "pages": pages}))

    assert job.status == job_queue.DONE
    assert _pages(db, doc.id) == []


def test_reindex_replaces_pages_rather_than_duplicating(db):
    doc = _seed_document(db)
    storage = FakeStorage({doc.s3_key: b"%PDF-1.4"})
    _index(
        db,
        doc,
        FakeEngine(tree={"nodes": [], "pages": [{"page_no": 1, "text": "v1"}]}),
        storage,
    )

    # Reindex: reset to indexing + fresh job (what the endpoint does).
    repository.reset_for_reindex(db, doc.business_id, doc.uploaded_by, doc.id)
    job_queue.DbJobQueue().reset(db, doc.id)
    db.commit()
    run_once(
        db,
        storage,
        FakeEngine(
            tree={
                "nodes": [],
                "pages": [{"page_no": 1, "text": "v2"}, {"page_no": 2, "text": "new"}],
            }
        ),
        _MAX_ATTEMPTS,
    )

    assert _pages(db, doc.id) == [(1, "v2"), (2, "new")]


# --- Filename reaches the engine ----------------------------------------------


def test_index_request_carries_the_filename_as_title(db):
    doc = _seed_document(db)
    doc.filename = "FAC-101-F3 REV.0 Temperature Log.pdf"
    db.commit()
    engine = FakeEngine()

    _index(db, doc, engine)

    assert engine.last_filename == "FAC-101-F3 REV.0 Temperature Log.pdf"


def test_gather_trees_titles_each_tree_with_the_filename(db):
    """Retrieval sees the filename, not a bare uuid - so a literal that lives
    only in the filename is matchable by the engine's router."""
    doc = _seed_document(db)
    doc.filename = "RECEIVING LOG - Form Responses 4.pdf"
    db.commit()
    _index(db, doc, FakeEngine(tree={"nodes": [{"node_id": "0001"}]}))

    (_, tree), = repository.gather_trees(db, [doc])

    assert tree["title"] == "RECEIVING LOG - Form Responses 4.pdf"
    assert tree["doc_id"] == str(doc.id)


# --- Owner-scoped read path ---------------------------------------------------


def test_pages_are_owner_scoped(db):
    _, user, doc = make_business_with_document(db, "acme")
    other_biz, other_user, _ = make_business_with_document(db, "globex")
    db.add(DocumentPage(document_id=doc.id, page_no=1, text="secret"))
    db.commit()

    owner_pages = repository.get_document_pages(
        db, doc.business_id, user.id, doc.id
    )
    assert [page.text for page in owner_pages] == ["secret"]
    # Another business, and another user inside the owning business, see nothing.
    assert repository.get_document_pages(db, other_biz.id, other_user.id, doc.id) == []
    assert (
        repository.get_document_pages(db, doc.business_id, uuid.uuid4(), doc.id) == []
    )


def test_soft_deleted_document_keeps_pages_but_never_surfaces_them(db):
    _, user, doc = make_business_with_document(db, "acme")
    db.add(DocumentPage(document_id=doc.id, page_no=1, text="body text"))
    db.commit()

    repository.soft_delete_document(db, doc.business_id, user.id, doc.id)
    db.commit()

    # Rows survive (citations must still resolve) but are not readable.
    assert db.query(DocumentPage).filter_by(document_id=doc.id).count() == 1
    assert repository.get_document_pages(db, doc.business_id, user.id, doc.id) == []


# --- Backfill -----------------------------------------------------------------


def _ready_document(db, name: str, *, viewable_key: str | None = None):
    _, user, doc = make_business_with_document(db, name)
    doc.status = DocumentStatus.ready
    doc.viewable_s3_key = viewable_key
    db.commit()
    return doc


def test_backfill_populates_pages_and_is_idempotent(db):
    doc = _ready_document(db, "acme")
    storage = FakeStorage({doc.s3_key: b"%PDF-1.4 raw"})
    extracted = [{"page_no": 1, "text": "page one"}, {"page_no": 2, "text": "page two"}]
    calls = []

    def fake_extract(data: bytes) -> tuple[list[dict], str]:
        calls.append(data)
        return extracted, "pypdf+pdftotext"

    assert backfill_mod.backfill(db, storage, fake_extract) == (1, 2, 0)
    assert _pages(db, doc.id) == [(1, "page one"), (2, "page two")]

    # Re-run: already backfilled, so nothing is re-extracted and no row duplicates.
    assert backfill_mod.backfill(db, storage, fake_extract) == (0, 0, 0)
    assert len(calls) == 1
    assert _pages(db, doc.id) == [(1, "page one"), (2, "page two")]


def test_backfill_reads_the_viewable_pdf_when_present(db):
    """The engine indexed the converted/OCR'd PDF, so its pages are the ones
    whose numbers line up with the tree."""
    doc = _ready_document(db, "acme", viewable_key="acme/viewable.pdf")
    storage = FakeStorage(
        {doc.s3_key: b"original docx", "acme/viewable.pdf": b"%PDF-1.4 converted"}
    )
    seen = []

    def record(data: bytes) -> tuple[list[dict], str]:
        seen.append(data)
        return [], "pypdf"

    backfill_mod.backfill(db, storage, record)

    assert seen == [b"%PDF-1.4 converted"]


def test_backfill_skips_documents_that_are_not_ready_or_are_deleted(db):
    indexing = _ready_document(db, "indexing")
    indexing.status = DocumentStatus.indexing
    deleted = _ready_document(db, "deleted")
    repository.soft_delete_document(
        db, deleted.business_id, deleted.uploaded_by, deleted.id
    )
    db.commit()

    assert backfill_mod.backfill(db, FakeStorage(), lambda data: []) == (0, 0, 0)
    assert _pages(db, indexing.id) == []
    assert _pages(db, deleted.id) == []


def test_backfill_reports_a_bad_pdf_and_continues(db):
    bad = _ready_document(db, "bad")
    good = _ready_document(db, "good")
    storage = FakeStorage({bad.s3_key: b"junk", good.s3_key: b"%PDF-1.4"})

    def flaky(data: bytes) -> tuple[list[dict], str]:
        if data == b"junk":
            raise ValueError("not a pdf")
        return [{"page_no": 1, "text": "fine"}], "pypdf"

    assert backfill_mod.backfill(db, storage, flaky) == (1, 1, 1)
    assert _pages(db, bad.id) == []
    assert _pages(db, good.id) == [(1, "fine")]


def _pdf_with_text(texts: list[str]) -> bytes:
    """A minimal multi-page PDF carrying one text run per page.

    Hand-built rather than pulled from a fixture file or a PDF-writing
    dependency: ``pypdf`` reads PDFs but cannot author text.
    """
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [%s] /Count %d >>"
        % (" ".join(f"{4 + 2 * i} 0 R" for i in range(len(texts))), len(texts)),
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for i, text in enumerate(texts):
        stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET"
        objects.append(
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources "
            f"<< /Font << /F1 3 0 R >> >> /Contents {5 + 2 * i} 0 R >>"
        )
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")

    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{number} 0 obj\n{body}\nendobj\n".encode())
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        out.write(f"{offset:010d} 00000 n \n".encode())
    out.write(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref}\n%%EOF\n".encode()
    )
    return out.getvalue()


def test_extract_pages_reads_real_pdf_text():
    """Guards the one step the other tests inject past: pypdf really yields
    1-based per-page text, and a blank page is dropped rather than stored."""
    pytest.importorskip("pypdf")

    pdf = _pdf_with_text(["hello FAC-101-F3", " ", "tail"])

    pages, extractor = backfill_mod.extract_pages(pdf)

    assert [(p["page_no"], p["text"]) for p in pages] == [
        (1, "hello FAC-101-F3"),
        (3, "tail"),
    ]
    assert extractor in ("pypdf", "pypdf+pdftotext")


# --- The extraction union -------------------------------------------------------


def test_merge_adds_what_the_other_extractor_saw_and_nothing_else():
    """Both extractors are lossy, in different places and both measurably: over
    171 real cases ``pdftotext -layout`` scores 87.7% because it splits a form
    header into a label row and a value row, and pypdf 90.1% but drops most of
    one scanned sheet's only data page. Indexing the union is the only way not
    to trade one set of misses for another - and merging by line is what stops
    the union doubling the stored text, and with it the search budget."""
    pypdf = "Effective Date 04/24/26\nSection 1 Scope"
    pdftotext = "Effective Date\n04/24/26\nSection 1 Scope\n555-0134 R. Alvarez"

    merged = backfill_mod.merge_page(pypdf, pdftotext)

    # The split header adds nothing: both rows are already in the pypdf text.
    assert "Effective Date 04/24/26" in merged
    assert merged.count("Section 1 Scope") == 1
    # The column pypdf dropped is the whole point of merging.
    assert "555-0134 R. Alvarez" in merged


def test_merge_is_a_no_op_when_the_second_extractor_found_nothing():
    """No poppler on the host degrades to pypdf alone rather than failing."""
    assert backfill_mod.merge_page("only text", "") == "only text"


def test_backfill_records_which_extractor_produced_the_text(db):
    """Two writers filled this column with two differently-lossy extractors and
    no record of which ran, so a recall miss could not be attributed."""
    doc = _ready_document(db, "acme")
    storage = FakeStorage({doc.s3_key: b"%PDF-1.4 raw"})

    backfill_mod.backfill(
        db, storage, lambda _: ([{"page_no": 1, "text": "x"}], "pypdf+pdftotext")
    )

    (page,) = db.scalars(
        select(DocumentPage).where(DocumentPage.document_id == doc.id)
    )
    assert page.extractor == "pypdf+pdftotext"
