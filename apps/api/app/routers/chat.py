"""Chat endpoint: answers a question grounded in the user's in-scope document
trees and streams the answer back over SSE.

Flow: resolve/create the session, gather the in-scope ready-document trees, run
the vectorless lexical search for the query's rare literals (``app/search.py``),
persist the user message, call the dogear-engine ``/retrieve`` with both the
trees and the resulting passages, then stream the answer token-by-token and
persist the assistant message plus its reference rows. Document scope is
owner-scoped (the requesting user's own, non-deleted, ready documents). If the
client disconnects, the in-flight engine call is cancelled so no orphan
retrieval keeps running.
"""

import asyncio
import contextlib
import dataclasses
import json
import re
import uuid
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app import repository, search
from app.db import get_db
from app.engine_client import EngineClient, EngineError, get_engine
from app.identity import Identity, get_provisioned_identity
from app.schemas import ChatRequest, ReferenceOut

router = APIRouter(tags=["chat"])

_TITLE_LEN = 200
# What the user gets when lexical search proved nothing in their own documents.
# The alternative - handing the engine the trees anyway - is not a fallback but
# the original defect: the engine's empty short-circuit does not fire (the trees
# still have nodes), so it composes a fluent answer out of section titles and
# LLM-written summaries with no page behind it. A wrong answer stated with
# confidence is worse than a miss, because the customer cannot see it.
_ABSTENTION = (
    "I could not find anything in your documents that answers this. Nothing in "
    "the text of the documents in scope matches the question, so rather than "
    "guess from their section headings I would rather say so. Try naming a "
    "code, lot number, form or person that would appear on the page, or widen "
    "the document scope."
)
# Word-plus-trailing-whitespace chunks; concatenating them round-trips the text.
_TOKEN_RE = re.compile(r"\S+\s*")
# Paced gap between reasoning-trace steps so the UI shows them appear one by one.
# The engine returns the completed trace at once; true per-step streaming is a
# future enhancement. ponytail: fixed pacing, drive from engine timing later.
_TRACE_STEP_DELAY = 0.05


def _sse(payload: dict) -> str:
    return f"data: {json.dumps(payload)}\n\n"


def _tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall(text)


def _as_uuid(value: object) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError):
        return None


def _pre_trace_steps(filenames: list[str]) -> list[dict]:
    """Progress steps the api can honestly emit *before* the engine answers: it
    already knows the in-scope documents it is about to search. One
    ``read_structure`` per document, a ``searching`` step, then a ``thought`` -
    so the UI shows a live, building trace during the ~10-30s engine wait
    instead of a blank "Thinking…"."""
    steps = [
        {
            "type": "read_structure",
            "label": f"Reading the document structure of '{name}'",
        }
        for name in filenames
    ]
    count = len(filenames)
    plural = "s" if count != 1 else ""
    steps.append(
        {
            "type": "searching",
            "label": f"Searching {count} document{plural} for the answer…",
        }
    )
    steps.append(
        {"type": "thought", "label": "Analyzing the most relevant sections…"}
    )
    return steps


@dataclasses.dataclass(frozen=True)
class _Prepared:
    """Everything the stream needs, resolved before the 200 is committed to.

    Attributes:
      session_id: The resolved or newly created session.
      query: The user's question.
      trees: In-scope document trees for the engine.
      scope_ids: Documents a citation may name.
      filenames: In-scope filenames, for the honest pre-trace steps.
      passages: Lexical hits, empty when nothing matched.
      abstain: Lexical search proved nothing *and* there was page text to prove
        it in, so the engine is not called at all.
    """

    session_id: uuid.UUID
    query: str
    trees: list[dict]
    scope_ids: set[uuid.UUID]
    filenames: list[str]
    passages: list[dict]
    abstain: bool


def _prepare(db: Session, identity: Identity, payload: ChatRequest) -> _Prepared:
    """Validates scope, resolves/creates the session, runs the lexical search,
    and persists the user message. Runs in a threadpool (sync DB). Raises
    ``HTTPException`` for any trust-boundary failure so the client gets a real
    status code *before* the stream opens (once streaming starts the status is
    fixed at 200)."""
    if payload.session_id is not None:
        session = repository.get_session(
            db, identity.business_id, identity.user_id, payload.session_id
        )
        if session is None:
            raise HTTPException(404, "session not found")
    else:
        session = repository.create_session(
            db, identity.business_id, identity.user_id, payload.content[:_TITLE_LEN]
        )

    # Empty doc_ids means "all ready docs" (the FE sends [] for "All documents"),
    # same as omitting it; only a non-empty list scopes to specific documents.
    doc_ids = payload.doc_ids or None
    docs = repository.get_chat_documents(
        db, identity.business_id, identity.user_id, doc_ids
    )
    if doc_ids is not None:
        missing = set(doc_ids) - {doc.id for doc in docs}
        if missing:
            # Requested a doc that is not the user's own ready, non-deleted doc.
            raise HTTPException(404, "document not available for chat")

    pairs = repository.gather_trees(db, docs)
    if not pairs:
        raise HTTPException(400, "no ready documents to chat over")
    trees = [tree for _, tree in pairs]
    scope_ids = {doc_id for doc_id, _ in pairs}
    name_by_id = {doc.id: doc.filename for doc in docs}
    filenames = [name_by_id[doc_id] for doc_id, _ in pairs]

    # Lexical hits for the query's rare literals, over exactly the documents the
    # engine will see. Deterministic and LLM-free, so it runs inline here rather
    # than costing the stream anything it has to explain.
    passages = search.search_passages(
        db,
        identity.business_id,
        identity.user_id,
        [doc for doc in docs if doc.id in scope_ids],
        payload.content,
    )

    # Zero lexical evidence is an answer in itself, but only when there was
    # something to search: a corpus indexed before ``document_page`` existed has
    # no page text at all, and abstaining on every one of its questions would be
    # a regression rather than honesty.
    abstain = not passages and repository.has_page_text(
        db, identity.business_id, identity.user_id, sorted(scope_ids)
    )

    repository.add_message(db, session.id, "user", payload.content)
    db.commit()
    return _Prepared(
        session_id=session.id,
        query=payload.content,
        trees=trees,
        scope_ids=scope_ids,
        filenames=filenames,
        passages=passages,
        abstain=abstain,
    )


def _persist_answer(
    db: Session,
    session_id: uuid.UUID,
    answer: str,
    engine_refs: list[dict],
    scope_ids: set[uuid.UUID],
    query: str,
    passages: list[dict],
) -> tuple[uuid.UUID, list[dict]]:
    """Persists the assistant message and its references. Drops any reference
    outside the in-scope documents (defensive: the engine only saw in-scope
    trees, but we never persist a citation the user could not open).

    Each reference is matched back against the lexical passages sent with the
    query, so it carries how it was found (``lexical``/``filename`` for a proven
    literal hit, ``structural`` otherwise) and, where there is proof, the
    matching page text instead of the engine's node summary."""
    message = repository.add_message(db, session_id, "assistant", answer)
    literals = search.extract_literals(query)
    saved: list[dict] = []
    for ref in engine_refs:
        doc_id = _as_uuid(ref.get("doc_id"))
        if doc_id is None or doc_id not in scope_ids:
            continue
        found = search.evidence(
            passages,
            str(doc_id),
            ref.get("page_start"),
            ref.get("page_end"),
            literals,
        )
        match, snippet = found or ("structural", ref.get("snippet"))
        row = repository.add_reference(
            db,
            message.id,
            doc_id,
            str(ref.get("node_id", "")),
            ref.get("page_start"),
            ref.get("page_end"),
            snippet,
            match,
        )
        saved.append(ReferenceOut.model_validate(row).model_dump(mode="json"))
    db.commit()
    return message.id, saved


async def _abstain_stream(db: Session, prepared: _Prepared) -> AsyncIterator[str]:
    """The zero-evidence answer: same event shape, no engine call, no citations.

    Emitted instead of handing the engine trees it would answer from anyway. The
    pre-steps still run - we really did read those documents and search them -
    and the abstention is persisted like any other assistant turn so a reloaded
    session shows what happened.
    """
    yield _sse({"type": "session", "session_id": str(prepared.session_id)})
    for step in _pre_trace_steps(prepared.filenames):
        yield _sse({"type": "trace", "step": step})
        await asyncio.sleep(_TRACE_STEP_DELAY)
    yield _sse(
        {
            "type": "trace",
            "step": {
                "type": "thought",
                "label": "No text in these documents matches the question.",
            },
        }
    )
    message_id, _ = await run_in_threadpool(
        _persist_answer,
        db,
        prepared.session_id,
        _ABSTENTION,
        [],
        prepared.scope_ids,
        prepared.query,
        [],
    )
    for token in _tokenize(_ABSTENTION):
        yield _sse({"type": "token", "text": token})
    yield _sse(
        {
            "type": "done",
            "session_id": str(prepared.session_id),
            "message_id": str(message_id),
            "references": [],
            "follow_ups": [],
        }
    )


async def _chat_stream(
    db: Session,
    engine: EngineClient,
    session_id: uuid.UUID,
    query: str,
    trees: list[dict],
    scope_ids: set[uuid.UUID],
    filenames: list[str],
    passages: list[dict] | None = None,
) -> AsyncIterator[str]:
    # Start the engine retrieval immediately so it runs concurrently while we
    # stream the pre-steps below; then await its result.
    engine_task = asyncio.create_task(engine.retrieve(query, trees, passages or []))
    try:
        yield _sse({"type": "session", "session_id": str(session_id)})

        # Emit honest progress steps now - we already know which documents we
        # are about to search - so the UI shows a live trace during the wait
        # rather than a blank "Thinking…". Paced so steps appear one by one.
        for step in _pre_trace_steps(filenames):
            yield _sse({"type": "trace", "step": step})
            await asyncio.sleep(_TRACE_STEP_DELAY)

        result = await engine_task
    except EngineError:
        yield _sse({"type": "error", "detail": "retrieval failed"})
        return
    except BaseException:
        # Client disconnect (CancelledError) or generator close (GeneratorExit),
        # including mid pre-step: cancel the in-flight retrieval so no orphan
        # engine work continues.
        engine_task.cancel()
        with contextlib.suppress(BaseException):
            await engine_task
        raise

    answer = str(result.get("answer", ""))
    engine_refs = result.get("references") or []
    trace = result.get("trace") or []
    follow_ups = result.get("follow_ups") or []
    message_id, references = await run_in_threadpool(
        _persist_answer,
        db,
        session_id,
        answer,
        engine_refs,
        scope_ids,
        query,
        passages or [],
    )

    # Replay the engine's own richer trace (real read_pages/thought steps),
    # reconciled with the pre-steps: skip its read_structure - we already showed
    # an honest per-document structure read - and pass the rest through in order.
    for step in trace:
        if step.get("type") == "read_structure":
            continue
        yield _sse({"type": "trace", "step": step})
        await asyncio.sleep(_TRACE_STEP_DELAY)

    for token in _tokenize(answer):
        yield _sse({"type": "token", "text": token})
    yield _sse(
        {
            "type": "done",
            "session_id": str(session_id),
            "message_id": str(message_id),
            "references": references,
            "follow_ups": follow_ups,
        }
    )


@router.post("/chat")
async def chat(
    payload: ChatRequest,
    identity: Identity = Depends(get_provisioned_identity),
    db: Session = Depends(get_db),
    engine: EngineClient = Depends(get_engine),
) -> StreamingResponse:
    prepared = await run_in_threadpool(_prepare, db, identity, payload)
    stream = (
        _abstain_stream(db, prepared)
        if prepared.abstain
        else _chat_stream(
            db,
            engine,
            prepared.session_id,
            prepared.query,
            prepared.trees,
            prepared.scope_ids,
            prepared.filenames,
            prepared.passages,
        )
    )
    return StreamingResponse(stream, media_type="text/event-stream")
