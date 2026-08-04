"""The needle-in-a-haystack accuracy harness.

The headline test is ``test_no_unexpected_recall_miss``: over the fixture
corpus, every needle's document and exact page must reach the passages, and any
case that does not must already be written down as a ``known_gap`` with the
reason. That is what turns "is retrieval good?" into a number CI can watch.

The rest guards the harness itself. A measurement instrument that cannot fail is
worthless, so there is a test that the harness reports a miss when there is one,
and a test that the set of known gaps is exactly the documented two - otherwise
a future miss could be silenced by adding a marker instead of a fix.

**This file runs on SQLite, and that is a known blind spot, not an oversight.**
The full-text probe's SQLite fallback is strictly wider than the stemmed
``websearch_to_tsquery`` Postgres runs, so nothing here can fail on a question
that returns no passage at all in production - which is exactly how the
AND'd-tsquery defect once survived a green suite. Two things keep that honest:
every report ends with ``eval_harness.dialect_coverage`` naming what the run
could not see, and ``test_the_same_gate_against_postgres`` re-runs the whole
gate against a real Postgres when ``DOGEAR_TEST_DATABASE_URL`` points at one.
Run that before believing any change to the full-text path.
"""

import dataclasses
import json
import os

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import eval_corpus_real, eval_harness, repository, search
from app.eval_types import Case, FixtureDocument
from app.models import normalise_text
from tests import eval_corpus

# No documented gap remains: the two that existed (a lowercase literal the
# extractor could not classify, and an oversized unconfirmed page that was
# dropped rather than clipped) are fixed. Kept as an explicit empty set so
# adding a marker instead of a fix fails this test.
_KNOWN_GAPS: set[str] = set()


@pytest.fixture
def corpus(db):
    return eval_harness.build_corpus(db, eval_corpus.fixture_documents())


def test_every_needle_is_planted_where_its_case_says(db, corpus):
    """Fixture sanity. A corpus that does not hold the needle would let the
    harness score a phantom, so the ground truth is checked against the stored
    page text rather than trusted."""
    for case in eval_corpus.CASES:
        if case.where == "filename":
            assert normalise_text(case.needle) in normalise_text(case.filename)
            continue
        pages = repository.get_document_pages(
            db, corpus.business_id, corpus.user_id, corpus.id_of(case.filename)
        )
        text = {page.page_no: page.text for page in pages}[case.page_no]
        assert normalise_text(case.needle) in normalise_text(text), case.id


def test_no_unexpected_recall_miss(db, corpus, capsys):
    """The primary metric: every needle's document and page reach retrieval.

    A miss fails here unless it is already documented as a ``known_gap``; the
    score in the report is never corrected for those.
    """
    results = eval_harness.run_retrieval(db, corpus, eval_corpus.CASES)
    report = eval_harness.format_report(results, corpus)
    with capsys.disabled():
        print(f"\n{report}")

    assert not [result.case.id for result in results if result.unexpected_miss], report


def test_natural_language_questions_are_first_class_cases(db, corpus):
    """Customers ask questions, not keywords.

    A question names the thing it is looking for only indirectly, so the needle
    is absent from the query and the page has to be reached through ordinary
    English. That used to be the system's worst failure mode, so the corpus must
    keep measuring it: several cases, and every one of them must pass.
    """
    indirect = [
        case
        for case in eval_corpus.CASES
        if normalise_text(case.needle) not in normalise_text(case.query)
    ]
    assert len(indirect) >= 4, "question phrasings must stay in the corpus"

    results = eval_harness.run_retrieval(db, corpus, indirect)

    assert [r.case.id for r in results if not r.ok] == []


def test_known_gaps_are_exactly_the_documented_ones():
    """A new miss must be fixed or escalated, never silenced with a marker."""
    assert {case.id for case in eval_corpus.CASES if case.known_gap} == _KNOWN_GAPS


def test_body_needles_come_back_inside_the_returned_page_text(db, corpus):
    """Page recall is only worth something if the page carries the evidence -
    an oversized page must be clipped around the match, not emptied."""
    results = eval_harness.run_retrieval(db, corpus, eval_corpus.CASES)
    for result in results:
        if result.case.where == "body" and result.page_recall:
            assert result.needle_in_text, result.case.id


def test_harness_reports_a_miss_when_the_needle_is_not_where_truth_says(db, corpus):
    """The instrument must be able to fail, or its 100% means nothing."""
    wrong = Case(
        id="planted-nowhere",
        # Bare, so no other word of the question can pull a page back on
        # full-text evidence alone.
        query="ZZ-000-Q9",
        needle="ZZ-000-Q9",
        filename="quality-manual-rev-9.pdf",
        page_no=2,
        where="body",
        expect_any=("nothing",),
        why="a needle that was never planted",
    )

    (result,) = eval_harness.run_retrieval(db, corpus, [wrong])

    assert not result.doc_recall
    assert not result.page_recall
    assert result.rank is None
    assert result.unexpected_miss
    assert "planted-nowhere" in eval_harness.format_report([result], corpus)


def test_rank_is_where_the_ranker_put_the_page_before_any_truncation(db, corpus):
    """Rank used to be the page's position among the *returned* passages, which
    are ordered document-then-page - so it measured how much other material
    happened to sort first, not ranking quality, and it could only ever be as
    bad as the truncation allowed. It is now the position in the ranking."""
    case = next(c for c in eval_corpus.CASES if c.id == "one-of-eight")

    (result,) = eval_harness.run_retrieval(db, corpus, [case])
    ranked = search.ranked_pages(
        db, corpus.business_id, corpus.user_id, corpus.documents, case.query
    )

    assert result.rank is not None
    assert ranked[result.rank - 1] == (corpus.id_of(case.filename), case.page_no)


def test_ranking_quality_and_delivered_context_are_scored_apart(db, corpus):
    """Two different failures. A page can rank first and still be cut by the
    budget, and the single "did it arrive at all" number that hid the noise
    problem could not tell the two apart."""
    case = next(c for c in eval_corpus.CASES if c.id == "one-of-eight")

    (result,) = eval_harness.run_retrieval(db, corpus, [case])

    assert result.found_within(3)
    assert set(result.delivered) == set(eval_harness._RECALL_BUDGETS)
    assert result.delivered[60_000]
    # Delivery is monotone in the budget: a page that fits 10k fits 60k.
    fits = [budget for budget, ok in sorted(result.delivered.items()) if ok]
    assert fits == sorted(result.delivered)[-len(fits) :]


def test_recall_at_k_cannot_be_bought_by_admitting_more(db, corpus):
    """The metric correction. Any "did it arrive at all" number goes to 100% if
    you admit enough pages; recall@1 does not move when the cap grows."""
    case = next(c for c in eval_corpus.CASES if c.id == "one-of-eight")

    tight = eval_harness.aggregate(eval_harness.run_retrieval(db, corpus, [case]))

    assert tight.recall_at_k[1] <= tight.recall_at_k[20]
    assert tight.mrr <= 1.0


def test_json_report_carries_the_aggregate(db, corpus):
    results = eval_harness.run_retrieval(db, corpus, eval_corpus.CASES)

    payload = json.loads(eval_harness.as_json(results))

    assert len(payload["cases"]) == len(eval_corpus.CASES)
    assert payload["aggregate"]["doc_recall"] == 1.0
    assert payload["aggregate"]["page_recall"] == 1.0
    assert payload["aggregate"]["unexpected_misses"] == 0


# --- Real-corpus semantics the generated fixtures cannot produce ---------------


def _passing_case() -> Case:
    """A case the fixture corpus is known to satisfy, to vary one axis of."""
    return next(case for case in eval_corpus.CASES if case.id == "one-of-eight")


def test_a_byte_identical_re_upload_counts_as_a_hit_on_either_copy(db, corpus):
    """Customers re-upload the same file. Both copies then hold the answer, so
    scoring one of them as the truth measures which copy sorted first."""
    case = _passing_case()
    (baseline,) = eval_harness.run_retrieval(db, corpus, [case])
    returned = {name for name, _ in baseline.returned}
    decoy = next(
        document.filename
        for document in eval_corpus.fixture_documents()
        if document.filename not in returned
    )
    only_the_decoy = dataclasses.replace(case, acceptable_filenames=(decoy,))
    either_copy = dataclasses.replace(
        case, acceptable_filenames=(decoy, case.filename)
    )

    results = eval_harness.run_retrieval(db, corpus, [only_the_decoy, either_copy])

    assert not results[0].doc_recall
    assert results[1].doc_recall
    assert results[1].page_recall


def test_an_all_pages_identical_log_accepts_any_of_its_pages(db, corpus):
    """A daily-verification log repeats one blank grid twenty times; page-level
    truth there is undefined, so every page the needle occurs on counts."""
    case = _passing_case()
    wrong_page = dataclasses.replace(case, page_no=1, acceptable_pages=(1,))
    either_page = dataclasses.replace(
        case, page_no=1, acceptable_pages=(1, case.page_no)
    )

    results = eval_harness.run_retrieval(db, corpus, [wrong_page, either_page])

    assert not results[0].page_recall
    assert results[1].page_recall


def test_the_shipped_numbers_are_scored_at_the_budget_they_were_asked_for(db, corpus):
    """``--char-budget`` is what the budget sweep turns, and it has to move the
    reported numbers as well as the answer layer - a score printed at one budget
    and measured at another is not comparable to anything."""
    case = _passing_case()

    (tight,) = eval_harness.run_retrieval(db, corpus, [case], char_budget=6_000)
    (wide,) = eval_harness.run_retrieval(db, corpus, [case], char_budget=60_000)

    assert tight.chars <= 6_000 < wide.chars
    assert tight.passages < wide.passages
    assert "char_budget   6,000" in eval_harness.format_report(
        [tight], corpus, char_budget=6_000
    )


def test_an_answer_citing_either_copy_of_a_re_upload_is_graded_correct():
    """The grading half of the duplicate-upload semantics. Both copies hold the
    answer, so grading against one measures which copy the engine's router
    picked, not whether the answer was right."""
    case = dataclasses.replace(_passing_case(), expect_any=("40 ppm",))

    copies = ["first-copy", "second-copy"]

    correct, note = eval_harness._grade(
        case, "It is 40 ppm.", [{"doc_id": "second-copy"}], copies
    )
    missed, why = eval_harness._grade(
        case, "It is 40 ppm.", [{"doc_id": "elsewhere"}], copies
    )

    assert correct, note
    assert not missed
    assert "cite" in why


def test_a_case_naming_a_document_outside_the_corpus_is_an_error():
    """Scoring it would report a retrieval failure for a document retrieval was
    never given - a silent lie about the number."""
    documents = [FixtureDocument("present.pdf", ("text",))]

    with pytest.raises(ValueError, match="absent.pdf"):
        eval_corpus_real._case(
            {
                "id": "elsewhere",
                "document": "absent.pdf",
                "page": 1,
                "needle": "x",
                "question": "?",
            },
            frozenset(document.filename for document in documents),
        )


def test_real_cases_carry_their_acceptable_sets_and_category(tmp_path):
    documents = [FixtureDocument(name, ("text",)) for name in
                 ("a.pdf", "a-copy.pdf")]
    path = tmp_path / "evalset.json"
    path.write_text(
        json.dumps(
            {
                "cases": [
                    {
                        "id": "dup",
                        "question": "where is the lot?",
                        "document": "a.pdf",
                        "page": 3,
                        "needle": "LOT-1",
                        "where": "body",
                        "expect_any": ["LOT-1"],
                        "category": "lot-number",
                        "difficulty": "hard",
                        "expected_fact": "lot LOT-1 on page 3",
                        "acceptable_pages": [3, 4],
                        "acceptable_documents": ["a.pdf", "a-copy.pdf", "gone.pdf"],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    (case,) = eval_corpus_real.load_cases(path, documents)

    assert case.accepted_pages == (3, 4)
    # "gone.pdf" is not in the corpus, so it cannot be a correct answer.
    assert case.accepted_filenames == ("a.pdf", "a-copy.pdf")
    assert case.category == "lot-number"
    assert "lot-number" in case.why


def test_a_case_without_acceptable_sets_stays_a_singleton():
    case = _passing_case()

    assert case.accepted_pages == (case.page_no,)
    assert case.accepted_filenames == (case.filename,)


# --- The dialect this ran in is part of the result -----------------------------


def test_dialect_coverage_spells_out_what_sqlite_cannot_detect():
    """The fast path's blind spots belong in the output, not in a docstring
    somebody has to go looking for."""
    report = "\n".join(eval_harness.dialect_coverage("sqlite"))

    assert "APPROXIMATION" in report
    assert "CANNOT detect" in report
    assert "zero-passage" in report
    assert "--fixture-db" in report


def test_dialect_coverage_disclaims_nothing_on_postgres():
    report = "\n".join(eval_harness.dialect_coverage("postgresql"))

    assert "every failure class" in report
    assert "CANNOT" not in report


def test_the_report_says_which_dialect_produced_it(db, corpus):
    results = eval_harness.run_retrieval(db, corpus, [_passing_case()])

    assert "dialect       sqlite" in eval_harness.format_report(results, corpus)


@pytest.mark.skipif(
    not os.environ.get("DOGEAR_TEST_DATABASE_URL"),
    reason="the SQLite gate cannot fail on a question whose Postgres tsquery "
    "matches no page, nor on anything ts_rank_cd decides; set "
    "DOGEAR_TEST_DATABASE_URL to a scratch database migrated to head to cover "
    "those",
)
def test_the_same_gate_against_postgres(capsys):
    """The fixture gate, re-run where the full-text probe is the shipped one.

    Same cases, same assertions; only the dialect changes. Rows are written, so
    this needs a scratch database - it builds under a fresh tenant each run, so
    repeated runs do not collide.
    """
    engine = create_engine(os.environ["DOGEAR_TEST_DATABASE_URL"])
    db = sessionmaker(bind=engine)()
    try:
        corpus = eval_harness.build_corpus(db, eval_corpus.fixture_documents())
        results = eval_harness.run_retrieval(db, corpus, eval_corpus.CASES)
        report = eval_harness.format_report(results, corpus)
        with capsys.disabled():
            print(f"\n{report}")

        assert corpus.dialect == "postgresql", "point this at Postgres, not SQLite"
        assert not [r.case.id for r in results if r.unexpected_miss], report
    finally:
        db.rollback()
        db.close()


# --- The answer layer is opt-in and must never fail the run --------------------


def test_answer_layer_skips_cleanly_when_no_engine_is_reachable(db, corpus):
    """No key, no engine, no failure: the deterministic layer stands alone."""
    results = eval_harness.run_retrieval(db, corpus, eval_corpus.CASES)

    status = eval_harness.run_answers(
        db, corpus, results, "http://127.0.0.1:1", timeout=1.0
    )

    assert status.startswith("skipped")
    assert all(result.answer_correct is None for result in results)


@pytest.mark.skipif(
    not os.environ.get("DOGEAR_EVAL_ENGINE_URL"),
    reason="answer correctness needs a live engine; set DOGEAR_EVAL_ENGINE_URL",
)
def test_answer_correctness_against_a_live_engine(db, corpus):
    """Opt-in: grades the answer layer against a running dogear-engine."""
    results = eval_harness.run_retrieval(db, corpus, eval_corpus.CASES)

    status = eval_harness.run_answers(
        db, corpus, results, os.environ["DOGEAR_EVAL_ENGINE_URL"], timeout=120.0
    )

    print(f"\n{eval_harness.format_report(results, corpus, status)}")
    graded = [r for r in results if r.answer_correct is not None]
    assert graded, status
