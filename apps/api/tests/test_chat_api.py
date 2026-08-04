"""End-to-end chat: session create/continue, SSE streaming, reference
persistence pointing at real tree nodes, owner-scoped document access, and
engine-call cancellation on client disconnect. The engine client is faked, so
no live key or running engine is needed."""

import asyncio
import json
import uuid
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import get_db
from app.engine_client import get_engine
from app.main import app
from app.models import (
    Base,
    Document,
    DocumentPage,
    DocumentStatus,
    DocumentTree,
    Message,
    Reference,
)
from app.routers import chat


class FakeEngine:
    """Echoes a fixed answer plus one reference drawn from a real node of the
    first tree it is handed, so persisted references point at actual nodes."""

    def __init__(
        self,
        answer: str = "The answer is 42.",
        trace: list[dict] | None = None,
        follow_ups: list[str] | None = None,
    ) -> None:
        self.answer = answer
        self.trace = trace
        self.follow_ups = follow_ups
        self.calls: list[tuple[str, list[dict]]] = []
        self.passages: list[dict] = []

    async def retrieve(
        self, query: str, trees: list[dict], passages: list[dict] | None = None
    ) -> dict:
        self.calls.append((query, trees))
        self.passages = passages or []
        first = trees[0]
        node = first["nodes"][0]
        result = {
            "answer": self.answer,
            "references": [
                {
                    "doc_id": first["doc_id"],
                    "node_id": node["node_id"],
                    "page_start": node["start_index"],
                    "page_end": node["end_index"],
                    "snippet": node["title"],
                }
            ],
        }
        if self.trace is not None:
            result["trace"] = self.trace
        if self.follow_ups is not None:
            result["follow_ups"] = self.follow_ups
        return result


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
def fake_engine() -> FakeEngine:
    return FakeEngine()


@pytest.fixture
def client(session_factory, fake_engine) -> TestClient:
    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_engine] = lambda: fake_engine
    yield TestClient(app)
    app.dependency_overrides.clear()


def _headers(business_id=None, user_id=None) -> dict[str, str]:
    return {
        "X-Business-Id": str(business_id or uuid.uuid4()),
        "X-User-Id": str(user_id or uuid.uuid4()),
    }


def _seed_ready_doc(
    session_factory,
    business_id,
    user_id,
    *,
    deleted=False,
    node_id="n1",
    pages: list[str] | None = None,
    node_pages: tuple[int, int] = (1, 3),
) -> uuid.UUID:
    """A ready document owned by (business, user) with a one-node tree."""
    with session_factory() as db:
        doc = Document(
            id=uuid.uuid4(),
            business_id=uuid.UUID(business_id),
            uploaded_by=uuid.UUID(user_id),
            filename="d.pdf",
            s3_key="k/d.pdf",
            status=DocumentStatus.ready,
        )
        if deleted:
            doc.deleted_at = datetime.now(timezone.utc)
        db.add(doc)
        db.flush()
        for page_no, text in enumerate(pages or [], start=1):
            db.add(DocumentPage(document_id=doc.id, page_no=page_no, text=text))
        db.add(
            DocumentTree(
                document_id=doc.id,
                tree={
                    "doc_id": str(doc.id),
                    "nodes": [
                        {
                            "node_id": node_id,
                            "title": "Introduction",
                            "start_index": node_pages[0],
                            "end_index": node_pages[1],
                            "nodes": [],
                        }
                    ],
                },
            )
        )
        db.commit()
        return doc.id


def _sse_events(text: str) -> list[dict]:
    return [
        json.loads(line[len("data: ") :])
        for line in text.splitlines()
        if line.startswith("data: ")
    ]


def test_chat_creates_session_and_streams_answer(client, session_factory):
    headers = _headers()
    _seed_ready_doc(session_factory, headers["X-Business-Id"], headers["X-User-Id"])

    resp = client.post("/chat", json={"content": "what is it?"}, headers=headers)
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")

    events = _sse_events(resp.text)
    assert events[0]["type"] == "session"
    tokens = "".join(e["text"] for e in events if e["type"] == "token")
    assert tokens == "The answer is 42."
    done = events[-1]
    assert done["type"] == "done"
    session_id = done["session_id"]
    assert done["session_id"] == events[0]["session_id"]

    # The new session is listed and holds the user + assistant turn.
    assert len(client.get("/sessions", headers=headers).json()) == 1
    msgs = client.get(f"/sessions/{session_id}/messages", headers=headers).json()
    assert [(m["role"], m["content"]) for m in msgs] == [
        ("user", "what is it?"),
        ("assistant", "The answer is 42."),
    ]


def test_reload_returns_assistant_references_and_no_user_references(
    client, session_factory
):
    """A reloaded session carries each assistant turn's references (so the FE can
    rebuild citation chips), while user turns carry none."""
    headers = _headers()
    doc_id = _seed_ready_doc(
        session_factory, headers["X-Business-Id"], headers["X-User-Id"]
    )

    resp = client.post("/chat", json={"content": "what is it?"}, headers=headers)
    session_id = _sse_events(resp.text)[-1]["session_id"]

    msgs = client.get(f"/sessions/{session_id}/messages", headers=headers).json()
    by_role = {m["role"]: m for m in msgs}

    assert by_role["user"]["references"] == []
    # No page text to prove anything, so the citation is the engine's structural
    # reasoning and keeps its node summary.
    assert by_role["assistant"]["references"] == [
        {
            "document_id": str(doc_id),
            "node_id": "n1",
            "page_start": 1,
            "page_end": 3,
            "snippet": "Introduction",
            "match": "structural",
        }
    ]


def test_reference_carries_its_match_kind_and_the_matching_page_text(
    client, session_factory
):
    """The UI shows proven sources differently from structural guesses, and a
    needle answer has to show the words that actually matched - so a citation
    backed by a lexical hit says so and carries the real page text, not the node
    summary."""
    headers = _headers()
    doc_id = _seed_ready_doc(
        session_factory,
        headers["X-Business-Id"],
        headers["X-User-Id"],
        pages=[
            "cover sheet",
            "Deviations are recorded on form QS-207-F1 within one day.",
            "tail matter",
        ],
        node_pages=(2, 2),
    )

    resp = client.post(
        "/chat", json={"content": "what does QS-207-F1 cover?"}, headers=headers
    )

    (ref,) = _sse_events(resp.text)[-1]["references"]
    assert ref["document_id"] == str(doc_id)
    assert ref["match"] == "lexical"
    assert "QS-207-F1" in ref["snippet"]


def test_proof_must_come_from_the_cited_page_not_the_enclosing_node(
    client, session_factory
):
    """The literal is on page 2; the citation names a node spanning 1-3.

    Taking the strongest proof anywhere in the node's range badged a claim
    drawn from page 3 as proven because page 2 matched, and a multi-page
    citation cannot say which of its pages the claim came from - so it is
    structural by construction.
    """
    headers = _headers()
    _seed_ready_doc(
        session_factory,
        headers["X-Business-Id"],
        headers["X-User-Id"],
        pages=[
            "cover sheet",
            "Deviations are recorded on form QS-207-F1 within one day.",
            "tail matter",
        ],
        node_pages=(1, 3),
    )

    resp = client.post(
        "/chat", json={"content": "what does QS-207-F1 cover?"}, headers=headers
    )

    (ref,) = _sse_events(resp.text)[-1]["references"]
    assert ref["match"] == "structural"
    assert ref["snippet"] == "Introduction"


def test_a_citation_with_no_lexical_proof_is_reported_as_structural(
    client, session_factory
):
    """Honesty in the other direction: a page the search never matched must not
    be dressed up as a proven hit. The literal is on page 2, the citation names
    page 1."""
    headers = _headers()
    _seed_ready_doc(
        session_factory,
        headers["X-Business-Id"],
        headers["X-User-Id"],
        pages=[
            "front sheet",
            "Deviations are recorded on form QS-207-F1 within one day.",
            "tail matter",
        ],
        node_pages=(1, 1),
    )

    resp = client.post(
        "/chat", json={"content": "what does QS-207-F1 cover?"}, headers=headers
    )

    (ref,) = _sse_events(resp.text)[-1]["references"]
    assert ref["match"] == "structural"
    assert ref["snippet"] == "Introduction"


def test_zero_lexical_evidence_abstains_instead_of_answering_from_summaries(
    client, fake_engine, session_factory
):
    """The original defect, as the default path.

    With nothing matched, ``search_passages`` returned ``[]``, the engine's
    empty short-circuit did not fire because the trees still had nodes, and it
    composed a fluent answer out of section titles and LLM summaries. A confident
    wrong answer is worse than a miss because the customer cannot see it, so the
    engine is not called at all.
    """
    headers = _headers()
    _seed_ready_doc(
        session_factory,
        headers["X-Business-Id"],
        headers["X-User-Id"],
        pages=["front sheet", "nothing of the kind here", "tail matter"],
    )

    resp = client.post(
        "/chat", json={"content": "what does QS-207-F1 cover?"}, headers=headers
    )

    events = _sse_events(resp.text)
    assert fake_engine.calls == [], "the engine must not be asked to guess"
    assert events[-1]["references"] == []
    answer = "".join(e["text"] for e in events if e["type"] == "token")
    assert "could not find" in answer


def test_a_corpus_with_no_page_text_at_all_still_asks_the_engine(
    client, fake_engine, session_factory
):
    """Abstention is for "searched and found nothing", not "nothing to search".

    A corpus indexed before ``document_page`` existed, or one whose backfill has
    not run, has no page text: abstaining on every question there would be a
    regression rather than honesty.
    """
    headers = _headers()
    _seed_ready_doc(
        session_factory, headers["X-Business-Id"], headers["X-User-Id"], pages=[]
    )

    client.post(
        "/chat", json={"content": "what does QS-207-F1 cover?"}, headers=headers
    )

    assert len(fake_engine.calls) == 1


def test_chat_reconciles_pre_steps_with_engine_trace(
    client, fake_engine, session_factory
):
    """Pre-steps (honest per-document structure read + search) are streamed
    first, then the engine's richer trace, all before any token; the engine's
    duplicate read_structure is deduped and its follow_ups ride in done."""
    fake_engine.trace = [
        {"type": "read_structure", "label": "Read structure"},
        {"type": "read_pages", "label": "Read pages", "detail": "pp. 1-3"},
        {"type": "thought", "label": "Synthesize"},
    ]
    fake_engine.follow_ups = ["What about X?", "How does Y work?"]

    headers = _headers()
    _seed_ready_doc(session_factory, headers["X-Business-Id"], headers["X-User-Id"])

    resp = client.post("/chat", json={"content": "q"}, headers=headers)
    assert resp.status_code == 200
    events = _sse_events(resp.text)

    types = [e["type"] for e in events]
    # Every trace event precedes the first token.
    first_token = types.index("token")
    trace_steps = [e["step"] for e in events[:first_token] if e["type"] == "trace"]
    step_types = [s["type"] for s in trace_steps]

    # Pre-steps come first: a per-document structure read (naming the file) and
    # a search step - both emitted before the engine result is available.
    assert step_types[0] == "read_structure"
    assert "d.pdf" in trace_steps[0]["label"]
    assert "searching" in step_types
    # The engine's richer step is passed through, but its duplicate
    # read_structure is deduped (only the pre-step's structure read remains).
    assert step_types.count("read_structure") == 1
    assert {
        "type": "read_pages",
        "label": "Read pages",
        "detail": "pp. 1-3",
    } in trace_steps
    assert all(t != "trace" for t in types[first_token:])

    done = events[-1]
    assert done["type"] == "done"
    assert done["follow_ups"] == fake_engine.follow_ups


def test_early_trace_streamed_before_engine_result(session_factory):
    """The pre-steps reach the client while the engine call is still blocked -
    proving the trace builds live during the wait, not after the answer."""
    session_id = uuid.uuid4()
    business, user = uuid.uuid4(), uuid.uuid4()
    with session_factory() as db:
        from app.models import ChatSession

        db.add(ChatSession(id=session_id, business_id=business, user_id=user))
        db.commit()

    trees = [{"doc_id": str(uuid.uuid4()), "nodes": []}]

    class DelayedEngine:
        def __init__(self) -> None:
            self.release = asyncio.Event()

        async def retrieve(self, query, trees, passages=None):
            await self.release.wait()
            return {
                "answer": "The answer is 42.",
                "references": [],
                "trace": [{"type": "read_pages", "label": "Read pages"}],
            }

    async def run():
        db = session_factory()
        engine = DelayedEngine()
        try:
            gen = chat._chat_stream(
                db, engine, session_id, "q", trees, set(), ["a.pdf", "b.pdf"]
            )
            early = []
            # Pull session + the first few pre-steps without releasing engine.
            for _ in range(4):
                early.append(json.loads((await gen.__anext__())[len("data: ") :]))
            assert not engine.release.is_set()  # engine has not answered yet
            step_types = [
                e["step"]["type"] for e in early if e["type"] == "trace"
            ]
            assert step_types.count("read_structure") == 2  # one per document
            assert "searching" in step_types

            engine.release.set()
            rest = [json.loads(raw[len("data: ") :]) async for raw in gen]
            # Engine's own trace follows the pre-steps, then tokens, then done.
            assert {"type": "read_pages", "label": "Read pages"} in [
                e["step"] for e in rest if e["type"] == "trace"
            ]
            tokens = "".join(e["text"] for e in rest if e["type"] == "token")
            assert tokens == "The answer is 42."
            assert rest[-1]["type"] == "done"
        finally:
            db.close()

    asyncio.run(run())


def test_chat_without_trace_or_follow_ups_still_streams(client, session_factory):
    """An engine that omits trace/follow_ups (the old contract) still streams the
    api's own pre-steps and a done event with empty follow_ups - never breaks."""
    headers = _headers()
    _seed_ready_doc(session_factory, headers["X-Business-Id"], headers["X-User-Id"])

    resp = client.post("/chat", json={"content": "q"}, headers=headers)
    events = _sse_events(resp.text)
    # Pre-steps still emit (they don't depend on the engine); no engine trace.
    assert any(e["type"] == "trace" for e in events)
    assert events[-1]["follow_ups"] == []


def test_chat_continues_existing_session(client, session_factory):
    headers = _headers()
    _seed_ready_doc(session_factory, headers["X-Business-Id"], headers["X-User-Id"])

    session_id = client.post(
        "/sessions", json={"title": "t"}, headers=headers
    ).json()["id"]

    for question in ("first?", "second?"):
        resp = client.post(
            "/chat",
            json={"session_id": session_id, "content": question},
            headers=headers,
        )
        assert _sse_events(resp.text)[0]["session_id"] == session_id

    # Both turns landed in the one session; no extra session was created.
    assert len(client.get("/sessions", headers=headers).json()) == 1
    msgs = client.get(f"/sessions/{session_id}/messages", headers=headers).json()
    assert [m["content"] for m in msgs if m["role"] == "user"] == [
        "first?",
        "second?",
    ]


def test_chat_on_unknown_session_returns_404(client, session_factory):
    headers = _headers()
    _seed_ready_doc(session_factory, headers["X-Business-Id"], headers["X-User-Id"])
    resp = client.post(
        "/chat",
        json={"session_id": str(uuid.uuid4()), "content": "hi"},
        headers=headers,
    )
    assert resp.status_code == 404


def test_references_persisted_point_at_real_nodes(client, session_factory):
    headers = _headers()
    doc_id = _seed_ready_doc(
        session_factory, headers["X-Business-Id"], headers["X-User-Id"], node_id="n1"
    )

    resp = client.post("/chat", json={"content": "q"}, headers=headers)
    done = _sse_events(resp.text)[-1]
    assert done["references"][0]["node_id"] == "n1"
    assert done["references"][0]["document_id"] == str(doc_id)

    with session_factory() as db:
        refs = db.query(Reference).all()
        assert len(refs) == 1
        ref = refs[0]
        assert ref.document_id == doc_id
        assert ref.page_start == 1 and ref.page_end == 3
        assert ref.snippet == "Introduction"
        # node_id points at a node that actually exists in the document tree.
        tree = db.query(DocumentTree).filter_by(document_id=doc_id).one().tree
        node_ids = {n["node_id"] for n in tree["nodes"]}
        assert ref.node_id in node_ids


def test_cannot_chat_over_another_users_document(client, session_factory):
    business = str(uuid.uuid4())
    owner = _headers(business, uuid.uuid4())
    other = _headers(business, uuid.uuid4())
    doc_id = _seed_ready_doc(
        session_factory, owner["X-Business-Id"], owner["X-User-Id"]
    )

    # Explicitly scoping to another user's document is rejected.
    resp = client.post(
        "/chat", json={"content": "q", "doc_ids": [str(doc_id)]}, headers=other
    )
    assert resp.status_code == 404
    # And with no scope given, the other user has no documents to answer over.
    resp = client.post("/chat", json={"content": "q"}, headers=other)
    assert resp.status_code == 400


def test_cannot_chat_over_soft_deleted_document(client, session_factory):
    headers = _headers()
    doc_id = _seed_ready_doc(
        session_factory,
        headers["X-Business-Id"],
        headers["X-User-Id"],
        deleted=True,
    )

    resp = client.post(
        "/chat", json={"content": "q", "doc_ids": [str(doc_id)]}, headers=headers
    )
    assert resp.status_code == 404
    resp = client.post("/chat", json={"content": "q"}, headers=headers)
    assert resp.status_code == 400


def test_doc_ids_scope_resolution(client, session_factory):
    """doc_ids omitted or [] means all ready docs; a non-empty list scopes to
    those; a user with no ready docs gets a clean error."""
    headers = _headers()
    doc_id = _seed_ready_doc(
        session_factory, headers["X-Business-Id"], headers["X-User-Id"]
    )

    # (a) omitted -> all ready docs, (b) [] -> all ready docs (was the bug).
    for body in ({"content": "q"}, {"content": "q", "doc_ids": []}):
        resp = client.post("/chat", json=body, headers=headers)
        assert resp.status_code == 200
        assert _sse_events(resp.text)[-1]["references"][0]["document_id"] == str(
            doc_id
        )

    # (c) explicit non-empty list -> just that doc.
    resp = client.post(
        "/chat", json={"content": "q", "doc_ids": [str(doc_id)]}, headers=headers
    )
    assert resp.status_code == 200
    assert _sse_events(resp.text)[-1]["references"][0]["document_id"] == str(doc_id)

    # (d) a user with no ready docs -> clean 400, even with doc_ids=[].
    empty = _headers()
    assert (
        client.post("/chat", json={"content": "q"}, headers=empty).status_code == 400
    )
    assert (
        client.post(
            "/chat", json={"content": "q", "doc_ids": []}, headers=empty
        ).status_code
        == 400
    )


def test_chat_sends_lexical_passages_for_a_literal_in_the_body(
    client, fake_engine, session_factory
):
    """End to end: a rare literal buried on page 2 reaches the engine as a
    passage naming that document and page, alongside the trees."""
    headers = _headers()
    doc_id = _seed_ready_doc(
        session_factory,
        headers["X-Business-Id"],
        headers["X-User-Id"],
        pages=["cover sheet", "Deviations go on form QS-207-F1.", "appendix"],
    )

    resp = client.post(
        "/chat", json={"content": "what is QS-207-F1?"}, headers=headers
    )
    assert resp.status_code == 200

    hits = [p for p in fake_engine.passages if p["match"] == "lexical"]
    assert {(p["doc_id"], p["page_no"]) for p in hits} >= {(str(doc_id), 2)}
    assert "QS-207-F1" in next(p["text"] for p in hits if p["page_no"] == 2)


def test_chat_sends_no_passages_when_nothing_matches(
    client, fake_engine, session_factory
):
    headers = _headers()
    _seed_ready_doc(
        session_factory,
        headers["X-Business-Id"],
        headers["X-User-Id"],
        pages=["cover sheet"],
    )

    client.post("/chat", json={"content": "QS-207-F1?"}, headers=headers)

    assert fake_engine.passages == []


def test_blank_content_rejected(client, session_factory):
    headers = _headers()
    _seed_ready_doc(session_factory, headers["X-Business-Id"], headers["X-User-Id"])
    assert (
        client.post("/chat", json={"content": "   "}, headers=headers).status_code
        == 422
    )


def test_disconnect_cancels_engine_and_skips_persist(session_factory):
    """A client disconnect while the engine is retrieving must cancel the engine
    call and persist no assistant message (no orphan work)."""
    session_id = uuid.uuid4()
    business, user = uuid.uuid4(), uuid.uuid4()
    with session_factory() as db:
        from app.models import ChatSession

        db.add(ChatSession(id=session_id, business_id=business, user_id=user))
        db.commit()

    trees = [{"doc_id": str(uuid.uuid4()), "nodes": []}]
    started = asyncio.Event()
    observed = {"cancelled": False}

    class HangingEngine:
        async def retrieve(self, query, trees, passages=None):
            started.set()
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                observed["cancelled"] = True
                raise
            return {"answer": "never", "references": []}

    async def run():
        db = session_factory()
        try:
            gen = chat._chat_stream(
                db, HangingEngine(), session_id, "q", trees, set(), ["d.pdf"]
            )
            first = json.loads((await gen.__anext__())[len("data: ") :])
            assert first["type"] == "session"
            # The engine call starts concurrently with the pre-steps; wait until
            # it is in flight, then close the generator (= client disconnect).
            await asyncio.wait_for(started.wait(), 1)
            await gen.aclose()
        finally:
            db.close()

    asyncio.run(run())
    assert observed["cancelled"] is True
    with session_factory() as db:
        assert db.query(Message).filter_by(role="assistant").count() == 0
