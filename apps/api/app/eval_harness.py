"""Needle-in-a-haystack accuracy harness: turns "is retrieval good?" into a number.

Two layers, deliberately kept apart:

1. **Retrieval recall** - the primary metric. Runs the real
   ``search.search_passages`` over a corpus of known needles and measures
   whether each needle's document and exact page reached the passages the
   engine would see. No LLM, no API key, no network. Two corpora, same code
   path:

   * the generated fixtures (``tests/eval_corpus.py``), which cover adversarial
     shapes on purpose and run in CI (``tests/test_eval_harness.py``). They are
     test material and deliberately outside the shipped package;
   * a **real corpus** (``app/eval_corpus_real.py``): the operator's own PDFs
     and a ground-truthed evaluation set, neither of which lives in this
     repository. That is the primary accuracy number, because it is made of
     documents and questions nobody designed around the implementation.
2. **Answer correctness** - opt-in, because it needs a live model behind the
   engine's ``/retrieve``. Unreachable engine, or an engine with no key, is
   reported as *skipped* and never fails the run.

**Ranking quality and delivered context are measured apart**, because they are
different failures and one number covering both is why the noise problem hid:
the old ``page_recall`` asked only whether the page arrived, with K set to
whatever the budget admitted - mean 24 passages, worst 106 - and any such
metric can be driven to 100% by admitting more, which is what happened.
So: ``recall@k`` (k in 1/3/5/10/20) and ``mrr`` over the ranking *before* the
page cap and the character budget; ``recall@char-budget`` (10k/20k/40k/60k),
``passages``, ``chars`` and ``noise_ratio`` over what was actually delivered.
``answer_correct`` is the opt-in layer on top.

Run it::

    python -m app.eval_harness --corpus-dir <pdfs> --cases <evalset.json> \
        --fixture-db <scratch postgres url>    # the real-corpus scorecard
    python -m app.eval_harness --corpus-dir ... --cases ... --json
    python -m app.eval_harness --corpus-dir ... --cases ... --answers
    python -m app.eval_harness --real --queries <probes.json>  # live, read-only
    pytest tests/test_eval_harness.py          # the generated fixture gate

See README "Retrieval accuracy harness" for both real-corpus invocations.

**Which dialect a run used is part of its result, and the report says so.** The
full-text probe is not the same code on SQLite as on Postgres: the SQLite
fallback substring-matches each content word, which is strictly wider than the
stemmed ``websearch_to_tsquery`` production runs, so an in-memory run cannot
fail on a question that returns nothing at all in production. That is not
theoretical - it is exactly how the AND'd-tsquery defect survived a green
suite. Every report therefore ends with ``dialect_coverage``, and any change to
the full-text path has to be measured against a scratch Postgres before it is
believed.
"""

import argparse
import asyncio
import dataclasses
import datetime
import json
import statistics
import sys
import uuid
from collections.abc import Sequence

import httpx
from sqlalchemy import create_engine, func, select
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.orm import Session, sessionmaker

from app import eval_corpus_real, repository, search
from app.config import get_settings
from app.engine_client import EngineClient, EngineError
from app.eval_types import Case, FixtureDocument
from app.models import (
    Base,
    Business,
    Document,
    DocumentStatus,
    DocumentTree,
    User,
    normalise_text,
)
from app.worker import replace_pages

_HEALTH_TIMEOUT = 5.0

# Answers in flight at once. The answer step is a reasoning model reading a
# whole corpus - tens of seconds a case - so 171 cases run one at a time take
# hours, and a budget sweep is four of those. The path is network-I/O-bound and
# the engine admits far more than this concurrently, so the real ceiling is the
# model provider's rate limit, not the engine's.
_ANSWER_CONCURRENCY = 8

# Base upload time for a built corpus. Any fixed instant will do; what
# matters is that documents are stamped one second apart in corpus order,
# so the measurement is reproducible (see ``build_corpus``).
_CORPUS_EPOCH = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)

# Printed under the aggregate whenever the run was not on Postgres. Spelling the
# blind spots out in the output is the point: a green number from a dialect that
# cannot fail on the production defect is worse than no number at all.
_BLIND_ON_SQLITE = """
                This run CANNOT detect:
                  - a question whose Postgres tsquery matches no page at all
                    (the zero-passage class - the SQLite fallback substring-
                    matches each content word, strictly wider than a stemmed
                    lexeme, so it answers questions production returns nothing
                    for);
                  - anything decided by ts_rank_cd ordering, which SQLite has no
                    equivalent for, so the probe's row cap cuts by document
                    order here and by relevance in production.
                Re-run with --fixture-db <scratch postgres url> before believing
                any change to the full-text path.
"""


@dataclasses.dataclass(frozen=True)
class Corpus:
    """A built corpus, ready to search.

    Attributes:
      business_id: Tenant the corpus was built under.
      user_id: Owner of every document in it.
      documents: The documents, in insertion order.
      dialect: The database the corpus was built in. Reported, because the
        full-text probe is not the same code on both (see ``dialect_coverage``).
    """

    business_id: uuid.UUID
    user_id: uuid.UUID
    documents: list[Document]
    dialect: str = "sqlite"

    def id_of(self, filename: str) -> uuid.UUID:
        """The document id for a corpus filename."""
        for doc in self.documents:
            if doc.filename == filename:
                return doc.id
        raise KeyError(filename)

    @property
    def page_count(self) -> int:
        return sum(doc.page_count or 0 for doc in self.documents)


# Cut-offs for the ranking curve. A single "did it arrive at all" number can be
# driven to 100% by admitting more, which is exactly what happened: K was
# whatever the budget allowed - mean 24 passages, worst 106.
_RECALL_KS = (1, 3, 5, 10, 20)
# Cut-offs for delivered context. This is the binding constraint, not page
# count: pages in a real corpus run from ~400 to ~64,000 characters, so ranking
# five pages well is worth nothing if one of them is 64k.
_RECALL_BUDGETS = (10_000, 20_000, 40_000, 60_000)


@dataclasses.dataclass
class CaseResult:
    """What retrieval did with one case.

    Attributes:
      case: The case measured.
      doc_recall: The needle's document reached the passages at all.
      page_recall: Its exact page reached the passages at the shipped budget.
      rank: 1-based position of that page in the *ranking*, before the page cap
        and the character budget cut anything, or None when no probe found it.
        This is ranking quality; ``delivered`` is what survived truncation.
      delivered: Whether the page reached the passages, per character budget.
      passages: How many passages were returned at the shipped budget.
      chars: Their total size - what the answer prompt has to carry.
      noise_pages: Passages that are neither the needle's page nor a neighbour
        of it. Precision signal; a decoy that started matching shows up here.
      needle_in_text: The returned passage really contains the needle. False by
        design for a filename-only needle.
      returned: ``(filename, page_no)`` actually returned, for the failure line.
      answer_correct: Opt-in layer only; None when it did not run.
      answer_note: Why the answer was graded as it was, or why it did not run.
    """

    case: Case
    doc_recall: bool
    page_recall: bool
    rank: int | None
    passages: int
    chars: int
    noise_pages: int
    needle_in_text: bool
    returned: list[tuple[str, int]]
    delivered: dict[int, bool] = dataclasses.field(default_factory=dict)
    answer_correct: bool | None = None
    answer_note: str = ""

    def found_within(self, k: int) -> bool:
        """Whether the needle's page ranked in the top ``k``, before truncation."""
        return self.rank is not None and self.rank <= k

    @property
    def ok(self) -> bool:
        """Whether the primary metrics both hold for this case."""
        return self.doc_recall and self.page_recall

    @property
    def unexpected_miss(self) -> bool:
        """A miss nobody has written down yet - i.e. a regression."""
        return not self.ok and not self.case.known_gap

    @property
    def gap_not_reproduced(self) -> bool:
        """A documented gap that passed here.

        Either it was fixed - delete the marker - or the dialect masked it. A gap
        can reproduce on Postgres alone, so this is reported, not failed.
        """
        return self.ok and bool(self.case.known_gap)

    @property
    def status(self) -> str:
        """Report token: what this case is."""
        if self.gap_not_reproduced:
            return "ok, gap not reproduced"
        if self.ok:
            return "ok"
        return "GAP" if self.case.known_gap else "MISS"


@dataclasses.dataclass(frozen=True)
class Aggregate:
    """Corpus-level score.

    Attributes:
      cases: How many cases ran.
      doc_recall: Cases whose holding document reached the passages.
      page_recall: Cases whose exact page reached the passages.
      ranks: Where that page sat, for the cases that found it.
      passages: Passage count per case.
      chars: Total passage characters per case.
      recall_at_k: Cases whose page ranked in the top k, keyed by k. Ranking
        quality, measured before the cap and the budget cut anything.
      recall_at_budget: Cases whose page actually reached the passages, keyed by
        character budget. Delivered context, measured after truncation. The two
        are reported apart because they are different failures, and one number
        covering both is how "arrived at rank 89 of 96" read as a success.
      mrr: Mean reciprocal rank over *every* case, a miss counting zero. Recall
        says whether the evidence arrived; this says whether it arrived
        somewhere the answer model will actually read. A corpus can hold recall
        flat and still get materially better or worse here, which is exactly
        what happened when confirmed hits were exempt from the page cap.
      noise_ratio: Mean fraction of each case's passages that are neither the
        needle's page nor a neighbour of it - what the answer prompt is paying
        for and not using.
      known_gaps: Misses already written down as product defects.
      unexpected: Misses that are not - i.e. regressions.
      answers_graded: Cases the opt-in answer layer scored.
      answers_correct: How many of those were right.
    """

    cases: int
    doc_recall: int
    page_recall: int
    ranks: list[int]
    passages: list[int]
    chars: list[int]
    recall_at_k: dict[int, int]
    recall_at_budget: dict[int, int]
    mrr: float
    noise_ratio: float
    known_gaps: int
    unexpected: int
    answers_graded: int
    answers_correct: int


# --- Building the fixture corpus ----------------------------------------------


def in_memory_session() -> Session:
    """A fresh in-memory SQLite session carrying the full schema.

    The same database the test suite uses, so the harness measures the shipped
    code path with no Postgres and no network.
    """
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def flat_tree_nodes(pages: Sequence[str]) -> list[dict]:
    """A flat one-node-per-page tree.

    Mirrors the engine's ``pageindex_client._page_nodes``, the deterministic
    floor it degrades to when structure inference dead-ends: zero-padded
    ``node_id``, ``Page N`` title, page-exact indices, real text, no summary.
    """
    return [
        {
            "node_id": str(page_no - 1).zfill(4),
            "title": f"Page {page_no}",
            "summary": None,
            "start_index": page_no,
            "end_index": page_no,
            "text": text,
            "nodes": [],
        }
        for page_no, text in enumerate(pages, start=1)
    ]


def section_tree_nodes(pages: Sequence[str], span: int = 3) -> list[dict]:
    """A shallow PageIndex-style tree: one node per ``span``-page section."""
    nodes = []
    for index, start in enumerate(range(1, len(pages) + 1, span)):
        end = min(start + span - 1, len(pages))
        nodes.append(
            {
                "node_id": str(index).zfill(4),
                "title": f"Section {index + 1}",
                "summary": pages[start - 1].splitlines()[0],
                "start_index": start,
                "end_index": end,
                "text": "\n".join(pages[start - 1 : end]),
                "nodes": [],
            }
        )
    return nodes


def build_corpus(db: Session, fixtures: Sequence[FixtureDocument]) -> Corpus:
    """Inserts corpus documents, their page text and their trees.

    Pages go in through ``worker.replace_pages`` - the same write path ingestion
    uses - so the stored match form is produced exactly as it is in production.

    Args:
      db: Session to build into (typically ``in_memory_session()``).
      fixtures: Documents to build - ``eval_corpus_real.load_documents`` for the
        real corpus, ``tests/eval_corpus.py`` for the generated one. There is no
        default: the generated fixtures are test material and do not ship.

    Returns:
      The built corpus.
    """
    business = Business(id=uuid.uuid4(), name="Northwind Foods")
    user = User(
        id=uuid.uuid4(), business_id=business.id, email="quality@northwind.test"
    )
    db.add_all([business, user])
    db.flush()

    documents = []
    for index, fixture in enumerate(fixtures):
        doc = Document(
            id=uuid.uuid4(),
            business_id=business.id,
            uploaded_by=user.id,
            filename=fixture.filename,
            s3_key=f"{business.id}/{fixture.filename}",
            # Stamped, not defaulted: ``get_chat_documents`` orders by
            # (created_at, id), and a server default gives every document in
            # this transaction the same timestamp - leaving random uuids to
            # decide corpus order, and with it every tie search breaks by
            # document order. The score then moved by a case between identical
            # runs. Ids stay random so repeated runs into one scratch database
            # do not collide.
            created_at=_CORPUS_EPOCH + datetime.timedelta(seconds=index),
            status=DocumentStatus.ready,
            page_count=len(fixture.pages),
        )
        db.add(doc)
        db.flush()
        replace_pages(
            db,
            doc.id,
            [
                {"page_no": page_no, "text": text}
                for page_no, text in enumerate(fixture.pages, start=1)
            ],
        )
        nodes = (
            flat_tree_nodes(fixture.pages)
            if fixture.flat_tree
            else section_tree_nodes(fixture.pages)
        )
        db.add(
            DocumentTree(
                document_id=doc.id, tree={"doc_id": str(doc.id), "nodes": nodes}
            )
        )
        documents.append(doc)
    db.commit()
    return Corpus(business.id, user.id, documents, db.get_bind().dialect.name)


# --- Layer 1: retrieval recall (deterministic) --------------------------------


def _score(
    case: Case,
    passages: Sequence[dict],
    ranked: Sequence[tuple[uuid.UUID, int]],
    delivered: dict[int, Sequence[dict]],
    document_ids: Sequence[uuid.UUID],
    name_by_id: dict[str, str],
) -> CaseResult:
    """Scores one case, keeping ranking quality and delivered context apart.

    ``document_ids`` is a set, not one id, and the case carries a set of pages:
    a byte-identical re-upload and an all-pages-identical form log both make
    more than one answer correct, and scoring either as a single truth measures
    which copy sorted first rather than whether retrieval worked.

    Args:
      case: Ground truth.
      passages: What the shipped budget delivered.
      ranked: Every page the probes found, best first, before any truncation.
      delivered: Passages per character budget, for the delivery curve.
      document_ids: Every document that legitimately answers the case.
      name_by_id: Document id to filename, for the failure line.
    """
    doc_ids = {str(document_id) for document_id in document_ids}
    pages = set(case.accepted_pages)
    neighbours = {page + offset for page in pages for offset in (-1, 0, 1)}

    def holds(candidates: Sequence[dict]) -> bool:
        return any(
            passage["doc_id"] in doc_ids and passage["page_no"] in pages
            for passage in candidates
        )

    hit = next(
        (
            passage
            for passage in passages
            if passage["doc_id"] in doc_ids and passage["page_no"] in pages
        ),
        None,
    )
    rank = next(
        (
            index
            for index, (document_id, page_no) in enumerate(ranked, start=1)
            if str(document_id) in doc_ids and page_no in pages
        ),
        None,
    )
    needle = normalise_text(case.needle)
    return CaseResult(
        case=case,
        doc_recall=any(passage["doc_id"] in doc_ids for passage in passages),
        page_recall=hit is not None,
        rank=rank,
        passages=len(passages),
        chars=sum(len(passage["text"]) for passage in passages),
        noise_pages=sum(
            1
            for passage in passages
            if passage["doc_id"] not in doc_ids
            or passage["page_no"] not in neighbours
        ),
        needle_in_text=hit is not None and needle in normalise_text(hit["text"]),
        returned=[
            (name_by_id.get(passage["doc_id"], passage["doc_id"]), passage["page_no"])
            for passage in passages
        ],
        delivered={budget: holds(found) for budget, found in delivered.items()},
    )


def run_retrieval(
    db: Session,
    corpus: Corpus,
    cases: Sequence[Case],
    char_budget: int = search.CHAR_BUDGET,
) -> list[CaseResult]:
    """Runs every case through the real search path and scores it.

    Each query searches the *whole* corpus - that is the haystack condition -
    and the search is the production ``search.search_passages``, not a
    reimplementation, so a regression in ranking, capping or budgeting shows up
    here. The delivery curve re-runs that same function at each budget rather
    than modelling what it would have admitted, because a model of the
    assembler is a second implementation to keep in step.

    Args:
      db: Session holding the corpus.
      corpus: The built corpus to search.
      cases: Ground truth to score against.
      char_budget: The budget the *shipped* numbers (``page_recall``,
        ``passages``, ``chars``, ``noise_ratio``) are measured at. Defaults to
        the operating point production runs; the sweep behind that choice moves
        it, so the answer layer and the shipped numbers are read at one budget.
    """
    name_by_id = {str(doc.id): doc.filename for doc in corpus.documents}
    results = []
    for case in cases:
        delivered = {
            budget: search.search_passages(
                db,
                corpus.business_id,
                corpus.user_id,
                corpus.documents,
                case.query,
                char_budget=budget,
            )
            for budget in _RECALL_BUDGETS
        }
        results.append(
            _score(
                case,
                search.search_passages(
                    db,
                    corpus.business_id,
                    corpus.user_id,
                    corpus.documents,
                    case.query,
                    char_budget=char_budget,
                ),
                search.ranked_pages(
                    db, corpus.business_id, corpus.user_id, corpus.documents, case.query
                ),
                delivered,
                [corpus.id_of(name) for name in case.accepted_filenames],
                name_by_id,
            )
        )
    return results


def aggregate(results: Sequence[CaseResult]) -> Aggregate:
    """Rolls per-case results into the corpus score."""
    graded = [r for r in results if r.answer_correct is not None]
    return Aggregate(
        cases=len(results),
        doc_recall=sum(1 for r in results if r.doc_recall),
        page_recall=sum(1 for r in results if r.page_recall),
        ranks=[r.rank for r in results if r.rank is not None],
        passages=[r.passages for r in results],
        chars=[r.chars for r in results],
        recall_at_k={
            k: sum(1 for r in results if r.found_within(k)) for k in _RECALL_KS
        },
        recall_at_budget={
            budget: sum(1 for r in results if r.delivered.get(budget))
            for budget in _RECALL_BUDGETS
        },
        # A miss contributes zero rather than being excluded: MRR is a
        # whole-corpus number, and dropping the misses would flatter it.
        mrr=(
            sum(1.0 / r.rank for r in results if r.rank) / len(results)
            if results
            else 0.0
        ),
        noise_ratio=(
            statistics.mean(
                [r.noise_pages / r.passages for r in results if r.passages] or [0.0]
            )
            if results
            else 0.0
        ),
        known_gaps=sum(1 for r in results if not r.ok and r.case.known_gap),
        unexpected=sum(1 for r in results if r.unexpected_miss),
        answers_graded=len(graded),
        answers_correct=sum(1 for r in graded if r.answer_correct),
    )


# --- Layer 2: answer correctness (opt-in, needs a live model) ------------------


def engine_skip_reason(engine_url: str, timeout: float = _HEALTH_TIMEOUT) -> str | None:
    """Why the answer layer cannot run, or None when the engine is answering."""
    try:
        httpx.get(f"{engine_url}/health", timeout=timeout).raise_for_status()
    except httpx.HTTPError as exc:
        return f"engine unreachable at {engine_url} ({type(exc).__name__})"
    return None


def engine_honours_passages(engine_url: str, timeout: float = _HEALTH_TIMEOUT) -> bool:
    """Whether the engine's ``RetrieveRequest`` declares ``passages``.

    An engine predating the hybrid contract drops the field *silently* - FastAPI
    ignores unknown keys - so every lexical hit the api proved is thrown away
    with no error anywhere. Answer scores measured against such an engine say
    nothing about the design, so the report has to say which engine it hit.
    """
    try:
        schema = httpx.get(f"{engine_url}/openapi.json", timeout=timeout).text
    except httpx.HTTPError:
        return False
    return '"passages"' in schema


def _grade(
    case: Case, answer: str, references: Sequence[dict], doc_ids: Sequence[str]
) -> tuple[bool, str]:
    """Grades one answer: states the fact, and cites the holding document.

    ``doc_ids`` is every document that legitimately answers the case, for the
    same reason ``_score`` takes a set: a byte-identical re-upload makes a
    citation of either copy correct, and grading against one of them measures
    which copy the router happened to pick.

    Returns:
      ``(correct, note)``; the note says which half failed, so a wrong answer
      is diagnosable from the report alone.
    """
    if not answer.strip():
        return False, "engine returned an empty answer"
    normalised = normalise_text(answer)
    states = any(normalise_text(phrase) in normalised for phrase in case.expect_any)
    cites = any(str(ref.get("doc_id")) in set(doc_ids) for ref in references)
    faults = []
    if not states:
        faults.append(f"did not state the fact ({'/'.join(case.expect_any)})")
    if not cites:
        faults.append("did not cite the holding document")
    return states and cites, "; ".join(faults)


async def _answer_case(
    engine: EngineClient,
    trees: Sequence[dict],
    result: CaseResult,
    passages: Sequence[dict],
    doc_ids: Sequence[str],
) -> None:
    """Runs one case's answer through the engine and grades it, in place.

    Takes its passages already searched rather than searching here: the session
    is not safe to use from several of these at once, and the engine call is the
    only part slow enough to be worth overlapping.
    """
    try:
        response = await engine.retrieve(result.case.query, list(trees), list(passages))
    except EngineError as exc:
        result.answer_correct = None
        result.answer_note = f"engine error: {exc}"
        return
    result.answer_correct, result.answer_note = _grade(
        result.case,
        str(response.get("answer", "")),
        response.get("references") or [],
        doc_ids,
    )


def run_answers(
    db: Session,
    corpus: Corpus,
    results: Sequence[CaseResult],
    engine_url: str,
    timeout: float,
    char_budget: int = search.CHAR_BUDGET,
    concurrency: int = _ANSWER_CONCURRENCY,
) -> str:
    """Grades answer correctness for every case, in place.

    Never raises on a missing model: an unreachable engine (or one running
    without an API key, which surfaces as an engine error per case) is reported
    and the run continues.

    Args:
      db: Session holding the corpus.
      corpus: The corpus the cases were scored against.
      results: Retrieval results to attach answer grades to, in place.
      engine_url: A live dogear-engine.
      timeout: Per-answer engine timeout.
      char_budget: Passage characters each answer is given. This is the knob the
        budget sweep turns: retrieval recall says whether the page arrived, and
        only this layer says whether the answer survived arriving with less.
      concurrency: Answers in flight at once.

    Returns:
      A one-line status for the report.
    """
    reason = engine_skip_reason(engine_url)
    if reason is not None:
        for result in results:
            result.answer_note = "skipped"
        return f"skipped ({reason})"

    engine = EngineClient(engine_url, retrieve_timeout=timeout)
    caveat = (
        ""
        if engine_honours_passages(engine_url)
        else " - WARNING: this engine predates the passages contract and "
        "silently ignores every lexical hit, so the score measures the router "
        "alone"
    )

    # Searched here, on this thread, before anything is in flight: one session
    # cannot serve concurrent queries, and the trees are the same for every case.
    trees = [tree for _, tree in repository.gather_trees(db, corpus.documents)]
    work = [
        (
            result,
            search.search_passages(
                db,
                corpus.business_id,
                corpus.user_id,
                corpus.documents,
                result.case.query,
                char_budget=char_budget,
            ),
            [str(corpus.id_of(name)) for name in result.case.accepted_filenames],
        )
        for result in results
    ]

    async def _run() -> None:
        limit = asyncio.Semaphore(concurrency)

        async def _one(
            result: CaseResult, passages: Sequence[dict], doc_ids: Sequence[str]
        ) -> None:
            async with limit:
                await _answer_case(engine, trees, result, passages, doc_ids)

        await asyncio.gather(*(_one(*item) for item in work))

    asyncio.run(_run())
    graded = [r for r in results if r.answer_correct is not None]
    if not graded:
        return f"unavailable ({results[0].answer_note if results else 'no cases'})"
    correct = sum(1 for r in graded if r.answer_correct)
    return f"{correct}/{len(graded)} correct (engine {engine_url}){caveat}"


# --- Reporting -----------------------------------------------------------------


def dialect_coverage(dialect: str) -> list[str]:
    """What this dialect's run can and cannot detect. Never silent.

    A measurement that cannot fail on the production defect is worse than no
    measurement, so the report says so in the output rather than in a docstring
    somebody has to go and find. On Postgres the full-text probe is the shipped
    one and there is nothing to disclaim. On SQLite it is an approximation, and
    it is a *wider* one - substring-per-content-word instead of a stemmed
    ``websearch_to_tsquery`` - so it silently passes questions that return
    literally nothing in production. That is not a hypothetical: it is how the
    AND'd-tsquery defect survived a green suite.
    """
    if dialect == "postgresql":
        return [
            (
                "  dialect       postgresql - the shipped full-text probe, so"
                " this run can see every failure class"
            )
        ]
    return [
        f"  dialect       {dialect} - FULL-TEXT PROBE IS AN APPROXIMATION.",
        *_BLIND_ON_SQLITE.strip("\n").splitlines(),
    ]


def _pct(count: int, total: int) -> str:
    return f"{100.0 * count / total:5.1f}%" if total else "    -%"


def _mean(values: Sequence[float]) -> str:
    return f"{statistics.mean(values):.1f}" if values else "-"


def format_report(
    results: Sequence[CaseResult],
    corpus: Corpus | None = None,
    answers: str = "not run",
    char_budget: int = search.CHAR_BUDGET,
) -> str:
    """Renders the per-case table, the aggregate, and the failing-case list.

    A regression must name the case that broke, so every case prints its own
    row and its own reason for existing, and misses are listed again at the end
    with what came back instead.
    """
    total = aggregate(results)
    lines = ["NEEDLE-IN-A-HAYSTACK RETRIEVAL ACCURACY"]
    if corpus is not None:
        lines.append(
            f"corpus: {len(corpus.documents)} documents, {corpus.page_count} pages, "
            f"{total.cases} cases (deterministic: no LLM, no network)"
        )
    lines.append("")

    for result in results:
        case = result.case
        rank = str(result.rank) if result.rank else "-"
        answer = (
            ""
            if result.answer_correct is None
            else f" answer={'ok' if result.answer_correct else 'WRONG'}"
        )
        lines.append(
            f"  [{result.status}] {case.id}\n"
            f"        doc={'ok' if result.doc_recall else 'MISS'} "
            f"page={'ok' if result.page_recall else 'MISS'} "
            f"rank={rank}/{result.passages} "
            f"chars={result.chars:,} noise={result.noise_pages} "
            f"needle_in_text={'yes' if result.needle_in_text else 'no'}{answer}\n"
            f"        {case.why}"
        )
        if result.answer_note:
            lines.append(f"        answer: {result.answer_note}")
    lines.append("")

    lines.append("AGGREGATE")
    lines.append(
        f"  doc_recall    {total.doc_recall}/{total.cases} "
        f"{_pct(total.doc_recall, total.cases)}"
    )
    lines.append(
        f"  page_recall   {total.page_recall}/{total.cases} "
        f"{_pct(total.page_recall, total.cases)}"
    )
    lines.append(
        f"  rank          mean {_mean(total.ranks)} "
        f"worst {max(total.ranks) if total.ranks else '-'} "
        "(where the ranker put the needle page, before truncation)"
    )
    lines.append(
        f"  passages      mean {_mean(total.passages)} "
        f"chars mean {int(statistics.mean(total.chars)):,}"
        if total.chars
        else "  passages      -"
    )
    # Ranking quality and delivered context, reported apart. "Did the page
    # arrive at all" with K set to whatever the budget admitted is the metric
    # that let mean rank 15.9 and 50k characters per question look healthy.
    lines.append(
        "  recall@k      "
        + "  ".join(
            f"{k}:{_pct(total.recall_at_k[k], total.cases).strip()}" for k in _RECALL_KS
        )
        + "   (ranking, before the cap and the budget)"
    )
    lines.append(
        "  recall@chars  "
        + "  ".join(
            f"{budget // 1000}k:"
            f"{_pct(total.recall_at_budget[budget], total.cases).strip()}"
            for budget in _RECALL_BUDGETS
        )
        + "   (delivered, after truncation)"
    )
    lines.append(
        f"  mrr           {total.mrr:.3f} "
        "(1/rank of the needle page, a miss counting zero)"
    )
    lines.append(
        f"  noise_ratio   {total.noise_ratio:.3f} "
        "(passages that are neither the needle page nor its neighbour)"
    )
    single = sum(1 for r in results if len(r.case.accepted_pages) == 1)
    lines.append(
        f"                recall@k is hit-rate@k for the {single}/{total.cases} "
        "cases with exactly one correct page; it is genuinely recall only for "
        "the repetitive logs carrying acceptable_pages."
    )
    lines.append(
        f"  misses        {total.unexpected} unexpected, "
        f"{total.known_gaps} known gap(s)"
    )
    lines.append(f"  answers       {answers}")
    lines.append(
        f"  char_budget   {char_budget:,} (what the numbers above were scored "
        "at; recall@chars is the curve around it)"
    )
    if corpus is not None:
        lines.extend(dialect_coverage(corpus.dialect))

    def _detail(result: CaseResult) -> str:
        missed = "doc_recall" if not result.doc_recall else "page_recall"
        pages = "/".join(str(page) for page in result.case.accepted_pages)
        got = ", ".join(f"{name} p{page}" for name, page in result.returned[:6])
        return (
            f"  {result.case.id} - {missed}: expected "
            f"{result.case.filename} p{pages}; got {got or '(nothing)'}"
        )

    # The score above is uncorrected: a known gap is still counted as a miss.
    # These sections only separate "written down" from "new".
    for heading, selected in (
        ("UNEXPECTED MISSES", [r for r in results if r.unexpected_miss]),
        ("KNOWN GAPS", [r for r in results if not r.ok and r.case.known_gap]),
    ):
        if not selected:
            continue
        lines.append("")
        lines.append(heading)
        for result in selected:
            lines.append(_detail(result))
            if result.case.known_gap:
                lines.append(f"        why: {result.case.known_gap}")

    # A set large enough to need triage is read by category, not case by case:
    # "person-name 6/8" points at a root cause, a list of ids does not.
    categorised = sorted({r.case.category for r in results if r.case.category})
    if categorised:
        lines.append("")
        lines.append("BY CATEGORY (page_recall)")
        for category in categorised:
            of_kind = [r for r in results if r.case.category == category]
            hits = sum(1 for r in of_kind if r.page_recall)
            lines.append(
                f"  {category:24s} {hits:3d}/{len(of_kind):<3d} "
                f"{_pct(hits, len(of_kind))}"
            )

    unreproduced = [r for r in results if r.gap_not_reproduced]
    if unreproduced:
        lines.append("")
        lines.append("KNOWN GAPS THAT PASSED HERE - fixed, or masked by the dialect")
        for result in unreproduced:
            lines.append(f"  {result.case.id}: {result.case.known_gap}")
    return "\n".join(lines)


def as_json(
    results: Sequence[CaseResult],
    answers: str = "not run",
    char_budget: int = search.CHAR_BUDGET,
) -> str:
    """The same numbers, machine-readable, for tracking the score over time."""
    total = aggregate(results)
    return json.dumps(
        {
            "cases": [
                {
                    "id": r.case.id,
                    "query": r.case.query,
                    "needle": r.case.needle,
                    "category": r.case.category or None,
                    "expected": {
                        "documents": list(r.case.accepted_filenames),
                        "pages": list(r.case.accepted_pages),
                    },
                    "doc_recall": r.doc_recall,
                    "page_recall": r.page_recall,
                    "rank": r.rank,
                    "passages": r.passages,
                    "chars": r.chars,
                    "noise_pages": r.noise_pages,
                    "needle_in_text": r.needle_in_text,
                    "known_gap": r.case.known_gap or None,
                    "answer_correct": r.answer_correct,
                    "answer_note": r.answer_note,
                }
                for r in results
            ],
            "aggregate": {
                "cases": total.cases,
                "doc_recall": total.doc_recall / total.cases if total.cases else None,
                "page_recall": total.page_recall / total.cases if total.cases else None,
                "mean_rank": statistics.mean(total.ranks) if total.ranks else None,
                "worst_rank": max(total.ranks) if total.ranks else None,
                "mean_passages": (
                    statistics.mean(total.passages) if total.passages else None
                ),
                "mean_chars": statistics.mean(total.chars) if total.chars else None,
                "recall_at_k": {
                    str(k): count / total.cases if total.cases else None
                    for k, count in total.recall_at_k.items()
                },
                "recall_at_char_budget": {
                    str(budget): count / total.cases if total.cases else None
                    for budget, count in total.recall_at_budget.items()
                },
                "mrr": total.mrr,
                "noise_ratio": total.noise_ratio,
                "known_gaps": total.known_gaps,
                "unexpected_misses": total.unexpected,
                "answers_graded": total.answers_graded,
                "answers_correct": total.answers_correct,
                "answers": answers,
                "char_budget": char_budget,
            },
        },
        indent=2,
    )


# --- Read-only mode against a real corpus --------------------------------------


@dataclasses.dataclass
class RealResult:
    """One query scored against a live corpus. Expectations are optional."""

    id: str
    query: str
    returned: list[tuple[str, int]]
    doc_recall: bool | None
    page_recall: bool | None
    rank: int | None


def busiest_tenant(db: Session) -> tuple[uuid.UUID, uuid.UUID] | None:
    """The (business, user) pair owning the most ready documents.

    A convenience for the read-only mode so the operator does not have to look
    up ids by hand; ``--business-id``/``--user-id`` override it.
    """
    stmt = (
        select(Document.business_id, Document.uploaded_by, func.count())
        .where(
            Document.status == DocumentStatus.ready, Document.deleted_at.is_(None)
        )
        .group_by(Document.business_id, Document.uploaded_by)
        .order_by(func.count().desc())
        .limit(1)
    )
    row = db.execute(stmt).first()
    return (row[0], row[1]) if row else None


def _expected(probe: dict, singular: str, plural: str) -> set:
    """The probe's expectation as a set, from either the singular or plural key."""
    values = probe.get(plural) or []
    single = probe.get(singular)
    return set(values) | ({single} if single else set())


def run_real(
    db: Session,
    business_id: uuid.UUID,
    user_id: uuid.UUID,
    probes: Sequence[dict],
) -> list[RealResult]:
    """Scores queries against a real corpus without writing anything.

    Reads only: it resolves the tenant's chat-eligible documents and runs the
    same ``search.search_passages`` the chat endpoint runs. Nothing is inserted,
    updated or committed, and the caller rolls the session back.

    Args:
      db: Session on the live database.
      business_id: Tenant to search as.
      user_id: User to search as (documents are per-user).
      probes: ``{id, query, expect_filename?, expect_page?}`` entries, or the
        plural ``expect_filenames``/``expect_pages`` lists where more than one
        answer is correct - a byte-identical re-upload, or a form log whose
        pages are all the same. The expectations are what turn the run from a
        probe into a score.

    Returns:
      One result per probe; recall fields are None when no expectation was given.
    """
    documents = repository.get_chat_documents(db, business_id, user_id)
    name_by_id = {str(doc.id): doc.filename for doc in documents}
    results = []
    for index, probe in enumerate(probes, start=1):
        query = probe["query"]
        passages = search.search_passages(
            db, business_id, user_id, documents, query
        )
        returned = [
            (name_by_id.get(p["doc_id"], p["doc_id"]), p["page_no"]) for p in passages
        ]
        expected_names = _expected(probe, "expect_filename", "expect_filenames")
        expected_pages = _expected(probe, "expect_page", "expect_pages")
        doc_recall = page_recall = rank = None
        if expected_names:
            doc_recall = any(name in expected_names for name, _ in returned)
            if expected_pages:
                hit = [
                    i
                    for i, (name, page) in enumerate(returned, start=1)
                    if name in expected_names and page in expected_pages
                ]
                page_recall = bool(hit)
                rank = hit[0] if hit else None
        results.append(
            RealResult(
                id=str(probe.get("id", index)),
                query=query,
                returned=returned,
                doc_recall=doc_recall,
                page_recall=page_recall,
                rank=rank,
            )
        )
    return results


def format_real_report(
    results: Sequence[RealResult], documents: int, tenant: tuple[uuid.UUID, uuid.UUID]
) -> str:
    """Renders the read-only run: what each query pulled back, and any score."""
    business_id, user_id = tenant
    lines = [
        "REAL-CORPUS RETRIEVAL PROBE (read-only)",
        f"business={business_id} user={user_id} ready_documents={documents}",
        "",
    ]
    scored = [r for r in results if r.doc_recall is not None]
    for result in results:
        lines.append(f'  {result.id}: "{result.query}"')
        if result.doc_recall is None:
            top = ", ".join(f"{name} p{page}" for name, page in result.returned[:6])
            lines.append(
                f"        {len(result.returned)} passages: {top or '(nothing)'}"
            )
            continue
        # No expected page in the probe leaves page recall unscored, not failed.
        page = "-" if result.page_recall is None else (
            "ok" if result.page_recall else "MISS"
        )
        lines.append(
            f"        doc={'ok' if result.doc_recall else 'MISS'} page={page} "
            f"rank={result.rank or '-'}/{len(result.returned)}"
        )
    if scored:
        lines.append("")
        lines.append("AGGREGATE")
        lines.append(
            f"  doc_recall    {sum(1 for r in scored if r.doc_recall)}/{len(scored)}"
        )
        paged = [r for r in scored if r.page_recall is not None]
        if paged:
            lines.append(
                f"  page_recall   {sum(1 for r in paged if r.page_recall)}/{len(paged)}"
            )
    return "\n".join(lines)


# --- CLI ------------------------------------------------------------------------


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    settings = get_settings()
    parser = argparse.ArgumentParser(
        prog="python -m app.eval_harness",
        description="Measure needle-in-a-haystack retrieval accuracy.",
    )
    parser.add_argument(
        "--answers",
        action="store_true",
        help="also grade answer correctness (needs a live engine; skipped if absent)",
    )
    parser.add_argument(
        "--engine-url",
        default=settings.engine_url,
        help="dogear-engine base URL for the answer layer",
    )
    parser.add_argument(
        "--engine-timeout",
        type=float,
        default=settings.engine_retrieve_timeout,
        help="per-answer engine timeout in seconds",
    )
    parser.add_argument(
        "--char-budget",
        type=int,
        default=search.CHAR_BUDGET,
        help="passage characters per question, for both the shipped numbers "
        "and the answer layer; the operating point is chosen by sweeping this "
        "with --answers, because answer accuracy is what it costs, not recall",
    )
    parser.add_argument(
        "--answer-concurrency",
        type=int,
        default=_ANSWER_CONCURRENCY,
        help="answers in flight at once under --answers",
    )
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument(
        "--fixture-db",
        help="build the corpus in this database instead of in-memory SQLite, "
        "to measure the real Postgres full-text probe. Writes rows: point it "
        "at a scratch database already migrated to head",
    )
    parser.add_argument(
        "--corpus-dir",
        help="score a real corpus instead of the generated fixtures: a "
        "directory of PDFs named exactly as they were uploaded. Requires "
        "--cases",
    )
    parser.add_argument(
        "--cases",
        help="JSON evaluation set for --corpus-dir (see app/eval_corpus_real.py)",
    )
    parser.add_argument(
        "--extractor",
        default="union",
        choices=sorted(eval_corpus_real.EXTRACTORS),
        help="how --corpus-dir PDFs become page text; the union of both is "
        "what app/backfill.py stores, the single-extractor entries are "
        "comparisons",
    )
    parser.add_argument(
        "--real",
        action="store_true",
        help="read-only mode: score queries against a live corpus instead",
    )
    parser.add_argument(
        "--database-url",
        default=settings.database_url,
        help="database to read in --real mode",
    )
    parser.add_argument("--business-id", help="tenant for --real mode")
    parser.add_argument("--user-id", help="user for --real mode")
    parser.add_argument(
        "--queries",
        help="JSON file of [{id, query, expect_filename?, expect_page?}] "
        "for --real mode; without it the fixture queries run as a bare probe",
    )
    return parser.parse_args(argv)


def _real_main(args: argparse.Namespace) -> int:
    """Read-only run against a live database. Never writes; always rolls back."""
    engine = create_engine(args.database_url)
    db = sessionmaker(bind=engine)()
    try:
        try:
            db.connection()
        except OperationalError as exc:
            # An operator pointing this at the wrong host deserves one line,
            # not a driver traceback.
            print(f"cannot reach {args.database_url}: {exc.orig}", file=sys.stderr)
            return 2
        if args.business_id and args.user_id:
            tenant = (uuid.UUID(args.business_id), uuid.UUID(args.user_id))
        else:
            tenant = busiest_tenant(db)
            if tenant is None:
                print("no ready documents in this database", file=sys.stderr)
                return 2
        with open(args.queries, encoding="utf-8") as handle:
            probes = json.load(handle)
        try:
            results = run_real(db, tenant[0], tenant[1], probes)
        except ProgrammingError as exc:
            # Most likely a database behind head - document_page arrived in
            # migration 0005, so a stack running older images has no page text
            # and no lexical search at all.
            print(
                f"cannot search this database: {exc.orig}\n"
                "is it migrated to head? (document_page arrives in 0005)",
                file=sys.stderr,
            )
            return 2
        documents = len(repository.get_chat_documents(db, tenant[0], tenant[1]))
        print(format_real_report(results, documents, tenant))
        scored = [r for r in results if r.doc_recall is not None]
        missed = [r for r in scored if not r.doc_recall or r.page_recall is False]
        return 1 if missed else 0
    finally:
        db.rollback()
        db.close()


def main(argv: Sequence[str] | None = None) -> int:
    """Runs the harness. Returns the process exit code (1 on a recall miss)."""
    args = _parse_args(argv)
    if args.real:
        if not args.queries:
            print("--real needs --queries", file=sys.stderr)
            return 2
        return _real_main(args)
    if not (args.corpus_dir and args.cases):
        # The generated fixture corpus is test material and does not ship, so
        # there is no corpus to fall back on: `pytest tests/test_eval_harness.py`
        # is the fixture gate, this CLI is the real-corpus scorecard.
        print(
            "--corpus-dir and --cases are required (the generated fixture "
            "corpus lives in tests/eval_corpus.py; run the fixture gate with "
            "pytest tests/test_eval_harness.py)",
            file=sys.stderr,
        )
        return 2

    db = (
        sessionmaker(bind=create_engine(args.fixture_db))()
        if args.fixture_db
        else in_memory_session()
    )
    try:
        fixtures = eval_corpus_real.load_documents(args.corpus_dir, args.extractor)
        cases = eval_corpus_real.load_cases(args.cases, fixtures)
        corpus = build_corpus(db, fixtures)
        results = run_retrieval(db, corpus, cases, args.char_budget)
        answers = "not run (pass --answers)"
        if args.answers:
            answers = run_answers(
                db,
                corpus,
                results,
                args.engine_url,
                args.engine_timeout,
                char_budget=args.char_budget,
                concurrency=args.answer_concurrency,
            )
        print(
            as_json(results, answers, args.char_budget)
            if args.json
            else format_report(results, corpus, answers, args.char_budget)
        )
        # A written-down gap is not a failure; an undocumented miss is.
        return 1 if any(r.unexpected_miss for r in results) else 0
    finally:
        db.close()


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
