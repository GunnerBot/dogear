"""Vectorless lexical search.

The headline test is ``test_recall_invariant_finds_every_planted_needle``: over
a multi-document fixture corpus, a rare literal of any shape - form code, part
number, serial, lot code, supplier, chemical, person, clause reference - buried
in one document's body on a non-first page must come back with that exact
document and page. A miss there is a product defect, so it is asserted as an
invariant over the whole corpus rather than one happy path.

The rest guards what could quietly break it: normalisation (case, separator
style, PDF line breaks mid-token), short literals, ranking and budget cuts, and
the tenant boundary.
"""

import dataclasses
import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy.dialects import postgresql

from app import repository, search
from app.models import (
    Business,
    Document,
    DocumentPage,
    DocumentStatus,
    User,
    normalise_text,
)
from app.worker import replace_pages

# Body text with no digits and no rare words, so the only thing a probe can
# match in the corpus is a planted needle.
_FILLER = [
    "Scope. This procedure covers routine plant operations and the records kept.",
    "Duties. The shift supervisor signs each entry in the daily log at handover.",
    "Retention. Signed records are held for seven years and audited every year.",
    "Training. New operators shadow a qualified colleague for two full weeks.",
]

# (label, the question a customer types, the sentence the needle sits in)
_NEEDLES = [
    (
        "form code",
        "what does QS-207-F1 cover?",
        "Deviations are recorded on form QS-207-F1 within one working day.",
    ),
    (
        "part number",
        "where is A1B-99042/X used?",
        "The gasket A1B-99042/X is fitted to the filler head.",
    ),
    (
        "serial",
        "any history on serial 4471-22-Z?",
        "Chiller serial 4471-22-Z was rebuilt over the summer shutdown.",
    ),
    (
        "lot code",
        "show me LOT#7788B",
        "Lot LOT#7788B was released after retest.",
    ),
    (
        "supplier",
        "what do we buy from Meridian Cold Chain?",
        "Frozen transport is contracted to Meridian Cold Chain.",
    ),
    (
        "chemical",
        "do we use sodium metabisulphite?",
        "Sulphite dosing uses sodium metabisulphite at 40 ppm.",
    ),
    (
        "person",
        "who is Priya Raghunathan?",
        "Approved by Priya Raghunathan, quality manager.",
    ),
    (
        "clause",
        "explain clause 4.3.2(b)",
        "Clause 4.3.2(b) requires a signed release before dispatch.",
    ),
]

_FILENAMES = [
    "receiving-log.pdf",
    "cleaning-validation.pdf",
    "supplier-approval.pdf",
    "training-matrix.pdf",
]
_PAGES_PER_DOC = 4


@dataclasses.dataclass
class _Corpus:
    business: Business
    user: User
    documents: list[Document]
    planted: dict[str, tuple[uuid.UUID, int]]


def _tenant(db, name: str) -> tuple[Business, User]:
    business = Business(id=uuid.uuid4(), name=name)
    user = User(id=uuid.uuid4(), business_id=business.id, email=f"{name}@x.test")
    db.add_all([business, user])
    db.flush()
    return business, user


def _document(
    db,
    business: Business,
    user: User,
    filename: str,
    pages: list[str],
    *,
    status: DocumentStatus = DocumentStatus.ready,
    deleted: bool = False,
) -> Document:
    doc = Document(
        id=uuid.uuid4(),
        business_id=business.id,
        uploaded_by=user.id,
        filename=filename,
        s3_key=f"{business.id}/{filename}",
        status=status,
    )
    if deleted:
        doc.deleted_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    db.add(doc)
    db.flush()
    replace_pages(
        db,
        doc.id,
        [{"page_no": i, "text": text} for i, text in enumerate(pages, start=1)],
    )
    return doc


@pytest.fixture
def corpus(db) -> _Corpus:
    """Four documents of four pages; each needle planted in exactly one of them,
    in the body, never on page 1."""
    business, user = _tenant(db, "acme")
    body = {
        doc: {
            page: _FILLER[(doc + page) % len(_FILLER)]
            for page in range(1, _PAGES_PER_DOC + 1)
        }
        for doc in range(len(_FILENAMES))
    }
    planted: dict[str, tuple[int, int]] = {}
    for index, (label, _query, sentence) in enumerate(_NEEDLES):
        doc, page = index % len(_FILENAMES), 2 + index // len(_FILENAMES)
        body[doc][page] = f"{body[doc][page]} {sentence}"
        planted[label] = (doc, page)

    documents = [
        _document(
            db,
            business,
            user,
            filename,
            [body[doc][page] for page in range(1, _PAGES_PER_DOC + 1)],
        )
        for doc, filename in enumerate(_FILENAMES)
    ]
    db.commit()
    return _Corpus(
        business=business,
        user=user,
        documents=documents,
        planted={
            label: (documents[doc].id, page) for label, (doc, page) in planted.items()
        },
    )


def _search(db, corpus: _Corpus, query: str, documents=None) -> list[dict]:
    return search.search_passages(
        db,
        corpus.business.id,
        corpus.user.id,
        corpus.documents if documents is None else documents,
        query,
    )


def _pages_of(passages: list[dict], document_id: uuid.UUID) -> set[int]:
    return {p["page_no"] for p in passages if p["doc_id"] == str(document_id)}


# --- The recall invariant ------------------------------------------------------


@pytest.fixture
def no_fulltext(monkeypatch):
    """Silences the full-text probe.

    The literal probe alone must carry recall: full-text is relevance help, and
    on SQLite it is only an approximation of what Postgres runs, so an invariant
    that leaned on it would prove less than it appears to.
    """
    monkeypatch.setattr(
        repository, "find_pages_by_fulltext", lambda *args, **kwargs: []
    )


@pytest.mark.parametrize(
    "label,query,sentence", _NEEDLES, ids=[needle[0] for needle in _NEEDLES]
)
def test_recall_invariant_finds_every_planted_needle(
    db, corpus, no_fulltext, label, query, sentence
):
    """If a literal exists anywhere in the user's ready documents, its document
    and page reach the engine. No ranking, cap or budget may lose it."""
    document_id, page_no = corpus.planted[label]

    passages = _search(db, corpus, query)

    hit = [
        p
        for p in passages
        if p["doc_id"] == str(document_id) and p["page_no"] == page_no
    ]
    assert hit, f"{label}: the page holding {sentence!r} was not returned"
    assert sentence in hit[0]["text"], f"{label}: page returned without its text"


def test_needle_is_located_to_one_document_not_the_whole_corpus(
    db, corpus, no_fulltext
):
    """Recall without precision is a corpus dump: the confirmed hit names the
    one document that actually holds the literal."""
    document_id, page_no = corpus.planted["form code"]

    passages = _search(db, corpus, "what does QS-207-F1 cover?")

    holders = {
        p["doc_id"]
        for p in passages
        if normalise_text("QS-207-F1") in normalise_text(p["text"])
    }
    assert holders == {str(document_id)}
    assert page_no in _pages_of(passages, document_id)


# --- Normalisation -------------------------------------------------------------


@pytest.mark.parametrize(
    "variant",
    ["QS-207-F1", "qs-207-f1", "QS 207 F1", "QS207F1", "qs207f1", "QS_207_F1"],
)
def test_separator_and_case_variants_resolve_to_the_same_page(
    db, corpus, no_fulltext, variant
):
    document_id, page_no = corpus.planted["form code"]

    passages = _search(db, corpus, f"tell me about {variant}")

    assert page_no in _pages_of(passages, document_id)


@pytest.mark.parametrize(
    "page_text",
    [
        "Use form QS-207-F1 for deviations.",
        "use form qs-207-f1 for deviations.",
        "Use form QS 207 F1 for deviations.",
        "Use form QS207F1 for deviations.",
        # PDF extraction: a line break and a stray space inside the token.
        "Use form QS-\n207 F 1\nfor deviations.",
    ],
)
def test_matches_is_blind_to_case_separators_and_layout(page_text):
    """The match predicate itself, with no SQL in the way: this is the
    definition every probe is a superset of."""
    (literal,) = search.extract_literals("QS-207-F1")

    assert search.matches(page_text, literal) is True


def test_matches_rejects_a_different_code():
    (literal,) = search.extract_literals("QS-207-F1")

    assert search.matches("Use form QS-207-F2 for deviations.", literal) is False


def test_match_survives_whitespace_and_line_breaks_inside_the_token(db, no_fulltext):
    """PDF extraction splits tokens across lines; the stored text keeps the
    break, and the match form does not."""
    business, user = _tenant(db, "acme")
    doc = _document(
        db,
        business,
        user,
        "extracted.pdf",
        ["cover page", "Use form QS-\n207 F 1\nfor deviations."],
    )
    db.commit()
    corpus = _Corpus(business, user, [doc], {})

    passages = _search(db, corpus, "what is QS-207-F1?")

    assert 2 in _pages_of(passages, doc.id)


def test_normalise_text_folds_case_separators_and_layout():
    forms = ["QS-207-F1", "qs 207 f1", "QS207F1", "Qs_207.f1", "QS-\n207 F1"]
    assert {normalise_text(form) for form in forms} == {"qs207f1"}


# --- Extraction ----------------------------------------------------------------


def test_a_one_or_two_character_token_is_not_a_literal():
    """The short-literal branch is gone, and with it a second match semantics.

    ``T1`` cannot use the trigram index and as a substring of separator-stripped
    text it hits ``shift1``; matching it as a whole word instead meant two
    different definitions of "matches" living in one predicate, defended by a
    single self-authored fixture. Nothing in the real corpus needs it, so a
    token this short is simply not evidence.
    """
    assert [lit.norm for lit in search.extract_literals("when was T1 cleaned?")] == [
        "cleaned"
    ]


@pytest.mark.parametrize(
    "query,expected",
    [
        ('the form "QS-207-F1" please', {"qs207f1", "form"}),
        ("part A1B-99042/X", {"a1b99042x", "part"}),
        ("supplier Meridian Cold Chain", {"supplier", "meridian", "cold", "chain"}),
        ("is sodium metabisulphite used", {"sodium", "metabisulphite"}),
        # Rarity, not shape: an ordinary short lowercase word is a candidate.
        ("what is the log for", {"log"}),
        ("REV.0 of the form", {"rev0", "form"}),
        # Function words alone yield nothing, which leaves full-text the search.
        ("what is this about", set()),
    ],
)
def test_extract_literals(query, expected):
    assert {lit.norm for lit in search.extract_literals(query)} == expected


def test_a_rare_lowercase_word_is_a_literal_not_just_full_text_evidence(
    db, no_fulltext
):
    """The overfitting fix: a word with no digit, no capital and no separator is
    a needle exactly as much as a form code is, so the literal probe must reach
    it - here with full-text silenced, so nothing else can."""
    business, user = _tenant(db, "acme")
    doc = _document(
        db,
        business,
        user,
        "sop.pdf",
        ["cover page", "The final rinse tank is dosed with borax before a clean."],
    )
    db.commit()
    corpus = _Corpus(business, user, [doc], {})

    passages = _search(db, corpus, "how much borax do we use?")

    assert 2 in _pages_of(passages, doc.id)


def test_a_word_on_too_many_pages_is_not_treated_as_evidence(db, no_fulltext):
    """Rarity is measured, not guessed.

    A word that turns out to be everyday corpus vocabulary would otherwise
    confirm half the corpus - and confirmed hits are exempt from the cap. Its
    probe overflows the page ceiling and the whole result is discarded, so
    nothing comes back on that word alone.
    """
    business, user = _tenant(db, "acme")
    common = [
        f"The gasket was inspected on day {i}."
        for i in range(search._MAX_EVIDENCE_PAGES + 4)
    ]
    doc = _document(db, business, user, "log.pdf", common)
    db.commit()
    corpus = _Corpus(business, user, [doc], {})

    assert [lit.norm for lit in search.extract_literals("gasket")] == ["gasket"]
    assert _search(db, corpus, "gasket") == []


def test_a_digit_bearing_token_gets_the_same_rarity_test_as_any_word(db, no_fulltext):
    """One rarity rule for every literal.

    ``2026`` used to classify as a code: probed uncapped, exempt from the rarity
    test, marked confirmed and never trimmed - so a year in the question pulled
    in every form header in the corpus as proof. Shape is not rarity, and now
    nothing about a digit changes how a literal is treated.
    """
    business, user = _tenant(db, "acme")
    pages = [
        f"Effective 2026. Line {i} of the maintenance log."
        for i in range(search._MAX_EVIDENCE_PAGES + 4)
    ]
    doc = _document(db, business, user, "log.pdf", pages)
    db.commit()
    corpus = _Corpus(business, user, [doc], {})

    assert [lit.norm for lit in search.extract_literals("2026")] == ["2026"]
    assert _search(db, corpus, "2026") == []


def test_no_word_candidate_is_dropped_for_being_short(db, no_fulltext):
    """``_MAX_WORD_LITERALS`` ranked candidates by length and threw the rest
    away, which discarded the rare word and kept corpus vocabulary: for this
    question the four survivors were receiving/delivered/quantity/supplier and
    ``hyssop`` - the only word that identifies the page - was dropped. At a few
    hundred pages a probe is microseconds, so nothing is capped."""
    query = "the quantity of hyssop herb powder delivered by the receiving supplier"
    business, user = _tenant(db, "acme")
    doc = _document(
        db, business, user, "receiving.pdf", ["cover", "36 kg hyssop herb powder"]
    )
    db.commit()
    corpus = _Corpus(business, user, [doc], {})

    assert "hyssop" in [lit.norm for lit in search.extract_literals(query)]
    assert 2 in _pages_of(_search(db, corpus, query), doc.id)


def test_query_without_literals_degrades_to_full_text(db, corpus):
    """No literal candidate must mean full-text only, never searching nothing."""
    query = "what is this about?"
    assert search.extract_literals(query) == []

    passages = _search(db, corpus, query)

    assert passages, "a literal-free query must still return full-text evidence"


# --- Ranking, cap and budget ---------------------------------------------------


def _hit(confirmed: bool, score: float, page_no: int) -> search._Hit:
    return search._Hit(
        document_id=uuid.UUID(int=1),
        page_no=page_no,
        score=score,
        confirmed=confirmed,
        match="lexical",
    )


def _ranked(hits: list[search._Hit]) -> list[search._Hit]:
    return search.rank_hits(search.order_hits(hits, {}))


def test_cap_trims_weak_evidence_first():
    hits = [_hit(False, 1.0, page) for page in range(1, 21)]
    hits += [_hit(True, 3.0, page) for page in range(50, 53)]

    kept = _ranked(hits)

    assert len([h for h in kept if h.confirmed]) == 3
    assert len(kept) == search._MAX_HIT_PAGES


def test_the_cap_is_real_and_confirmed_hits_are_not_exempt():
    """Confirmed hits used to be exempt, so a query matching a common token
    emitted sixty-odd pages and buried the answer among them - which loses the
    answer as surely as dropping it, and spends the whole budget doing so.
    Rarity ranking, not exemption, is what protects the answer page now."""
    hits = [_hit(True, 3.0, page) for page in range(1, 21)]
    hits += [_hit(False, 1.0, page) for page in range(50, 60)]

    kept = _ranked(hits)

    assert len(kept) == search._MAX_HIT_PAGES


def test_a_flood_of_confirmed_hits_cannot_switch_off_the_fulltext_probe():
    """The weak floor. A word literal confirms every page it appears on, so one
    repetitive log holding an ordinary word from the question used to leave the
    natural-language probe zero slots - and that probe is the only one that can
    reach a page holding none of the query's literals."""
    hits = [_hit(True, 2.25, page) for page in range(1, 21)]
    hits += [_hit(False, 1.0, page) for page in range(50, 60)]

    kept = _ranked(hits)

    assert len([h for h in kept if not h.confirmed]) == search._MIN_FULLTEXT_PAGES


def test_tied_hits_alternate_between_documents_instead_of_draining_one():
    """Rarity scores every page holding the same literals identically, and a
    form log repeats them on every page: ten tied pages from one log used to
    take every slot in document order and push out the one page that answered
    the question. Only tied runs interleave - a genuinely rarer page keeps its
    place, or a receiving log carrying a distinct lot number per page would be
    rationed for no reason."""
    log, other = uuid.UUID(int=1), uuid.UUID(int=2)
    hits = [
        search._Hit(log, page, 0.25, True, "lexical") for page in range(1, 11)
    ] + [search._Hit(other, 3, 0.25, True, "lexical")]

    ordered = search.order_hits(hits, {log: 0, other: 1})

    assert [(h.document_id, h.page_no) for h in ordered[:3]] == [
        (log, 1),
        (other, 3),
        (log, 2),
    ]


def test_full_text_relevance_breaks_a_rarity_tie():
    """Ten pages of one maintenance log all hold the same query literal, so they
    tie on rarity by construction and page number used to settle it - putting
    page 1 first for no reason, and the page that answered the question, ranked
    *first* by the full-text index, tenth. Ordering within a tie cannot lose
    recall, so the one signal Postgres has and rarity does not is safe to use
    here."""
    log = uuid.UUID(int=1)
    hits = [
        search._Hit(log, page, 0.25, True, "lexical", relevance=relevance)
        for page, relevance in ((1, 7), (2, 3), (3, search._UNRANKED))
    ]

    ordered = search.order_hits(hits, {log: 0})

    assert [hit.page_no for hit in ordered] == [2, 1, 3]


def test_a_higher_scoring_page_is_never_demoted_for_breadth():
    log, other = uuid.UUID(int=1), uuid.UUID(int=2)
    hits = [
        search._Hit(log, page, 1.0, True, "lexical") for page in range(1, 4)
    ] + [search._Hit(other, 1, 0.1, True, "lexical")]

    ordered = search.order_hits(hits, {log: 0, other: 1})

    assert [h.document_id for h in ordered] == [log, log, log, other]


def test_confirmed_hit_outranks_a_flood_of_weak_pages(db):
    """Twenty pages of weak full-text evidence cannot crowd out the one page
    that actually holds the literal."""
    business, user = _tenant(db, "acme")
    pages = [f"The daily log entry number {i} was reviewed." for i in range(1, 21)]
    pages.append("Deviation raised against form QS-207-F1 on the night shift.")
    doc = _document(db, business, user, "log.pdf", pages)
    db.commit()
    corpus = _Corpus(business, user, [doc], {})

    passages = _search(db, corpus, "which daily log entry mentions QS-207-F1?")

    assert 21 in _pages_of(passages, doc.id)


def test_a_neighbour_page_is_labelled_context_not_proof(db, no_fulltext):
    """Neighbours went out as ``match="lexical"``, and the answer prompt tells
    the model every excerpt was located by exact search. On a twenty-page log
    whose pages are byte-identical apart from the page number, that is how the
    model cites the wrong page with full confidence and the UI badges it
    proven."""
    business, user = _tenant(db, "acme")
    doc = _document(
        db, business, user, "manual.pdf", ["one", "form QS-207-F1 here", "three"]
    )
    db.commit()
    corpus = _Corpus(business, user, [doc], {})

    kinds = {p["page_no"]: p["match"] for p in _search(db, corpus, "QS-207-F1")}

    assert kinds == {1: "context", 2: "lexical", 3: "context"}


def test_byte_identical_pages_collapse_to_one(db, no_fulltext):
    """Customers re-upload: three byte-identical pairs exist in a 31-document
    real corpus. Both copies matched, both spent the budget, and which one got
    cited was decided by insertion order."""
    business, user = _tenant(db, "acme")
    pages = ["cover", "Deviation on form QS-207-F1."]
    first = _document(db, business, user, "report.pdf", pages)
    copy = _document(db, business, user, "report (1).pdf", pages)
    db.commit()
    corpus = _Corpus(business, user, [first, copy], {})

    passages = _search(db, corpus, "QS-207-F1")

    holding = {p["doc_id"] for p in passages}
    assert len(holding) == 1, "one copy is pure cost and a citation coin-flip"
    assert holding <= {str(first.id), str(copy.id)}
    assert len(passages) == 2


def test_passages_include_one_neighbour_page_either_side(db, no_fulltext):
    business, user = _tenant(db, "acme")
    doc = _document(
        db,
        business,
        user,
        "manual.pdf",
        ["one", "two", "form QS-207-F1 here", "four", "five"],
    )
    db.commit()
    corpus = _Corpus(business, user, [doc], {})

    passages = _search(db, corpus, "QS-207-F1")

    assert _pages_of(passages, doc.id) == {2, 3, 4}


def test_budget_cuts_neighbours_before_the_page_holding_the_match(db, no_fulltext):
    business, user = _tenant(db, "acme")
    filler = "context " * 4_000  # ~32k characters a page
    doc = _document(
        db,
        business,
        user,
        "big.pdf",
        [filler, filler, f"{filler} form QS-207-F1 applies.", filler, filler],
    )
    db.commit()

    passages = search.search_passages(
        db,
        business.id,
        user.id,
        [doc],
        "QS-207-F1",
        char_budget=search._MAX_PASSAGE_CHARS + 1,
    )

    assert _pages_of(passages, doc.id) == {3}, "only the hit page fits"


def test_no_single_page_may_spend_the_whole_budget(db, no_fulltext):
    """A receiving log exports 28,000 characters onto one page. Two of those
    used to take the entire budget, and every later page - including the one the
    customer asked about - was admitted as a few hundred characters of tail that
    did not contain the needle. Each passage is a window instead."""
    business, user = _tenant(db, "acme")
    filler = "context " * 4_000  # ~32k characters a page
    doc = _document(
        db,
        business,
        user,
        "big.pdf",
        [filler, filler, f"{filler} form QS-207-F1 applies. {filler}", filler],
    )
    db.commit()
    corpus = _Corpus(business, user, [doc], {})

    passages = _search(db, corpus, "QS-207-F1")

    assert 3 in _pages_of(passages, doc.id)
    assert max(len(p["text"]) for p in passages) <= search._MAX_PASSAGE_CHARS
    assert sum(len(p["text"]) for p in passages) <= search.CHAR_BUDGET
    hit = next(p for p in passages if p["page_no"] == 3)
    assert "QS-207-F1" in hit["text"], "the window must be centred on the match"


def test_an_oversized_page_is_clipped_around_the_match_not_dropped(db, no_fulltext):
    business, user = _tenant(db, "acme")
    page = "filler " * 10_000 + "form QS-207-F1 applies. " + "tail " * 4_000
    doc = _document(db, business, user, "huge.pdf", ["cover", page])
    db.commit()
    corpus = _Corpus(business, user, [doc], {})

    (passage,) = [p for p in _search(db, corpus, "QS-207-F1") if p["page_no"] == 2]

    assert len(passage["text"]) <= search.CHAR_BUDGET
    assert "QS-207-F1" in passage["text"]


def test_an_oversized_unconfirmed_page_is_clipped_around_its_best_match(db):
    """An oversized page used to be dropped whenever the match was only
    full-text evidence, which handed the answer that page's neighbours instead of
    the page itself. A hit page is clipped, confirmed or not."""
    business, user = _tenant(db, "acme")
    page = "filler " * 10_000 + "this is about the schedule. " + "tail " * 4_000
    doc = _document(db, business, user, "huge.pdf", [page])
    db.commit()
    corpus = _Corpus(business, user, [doc], {})
    # Function words only, so nothing is a literal and the page can only ever be
    # unconfirmed full-text evidence.
    query = "what is this about?"
    assert search.extract_literals(query) == []

    (passage,) = _search(db, corpus, query)

    assert passage["page_no"] == 1
    assert 0 < len(passage["text"]) <= search.CHAR_BUDGET


def test_the_cap_keeps_the_full_text_page_holding_most_of_the_question(db):
    """The question's words are OR'd, so ranking is what does the filtering.

    Every word here is too common in this corpus to be a literal, which leaves
    full-text alone - and far more candidates than the cap admits. The one page
    holding the whole question must survive it; ordering weak evidence by
    document and page instead would have kept the first twelve near-misses.
    """
    business, user = _tenant(db, "acme")
    pages = (
        ["record."] * 13
        + ["record review."] * 13
        + ["sample."] * 13
        + ["record review sample."]
    )
    doc = _document(db, business, user, "log.pdf", pages)
    db.commit()
    corpus = _Corpus(business, user, [doc], {})

    passages = _search(db, corpus, "which record review sample is it?")

    assert len(pages) in _pages_of(passages, doc.id)


# --- The filename probe --------------------------------------------------------


def test_literal_living_only_in_the_filename_is_found(db, no_fulltext):
    business, user = _tenant(db, "acme")
    doc = _document(
        db,
        business,
        user,
        "QS-207-F1 Deviation Log.pdf",
        ["cover sheet", "no codes appear in this body text at all"],
    )
    db.commit()
    corpus = _Corpus(business, user, [doc], {})

    passages = _search(db, corpus, "what is QS-207-F1?")

    assert [p["match"] for p in passages if p["page_no"] == 1] == ["filename"]


def test_filename_hit_on_a_document_with_no_page_text_sends_the_filename(db):
    business, user = _tenant(db, "acme")
    doc = _document(db, business, user, "QS-207-F1 Log.pdf", [])
    db.commit()
    corpus = _Corpus(business, user, [doc], {})

    (passage,) = _search(db, corpus, "QS-207-F1")

    assert passage["match"] == "filename"
    assert passage["text"] == "QS-207-F1 Log.pdf"


# --- Tenant scoping (trust boundary) -------------------------------------------


def test_another_tenants_matching_page_never_appears(db):
    """Even handed the other tenant's document, every probe is re-scoped in the
    repository, so the match cannot leak."""
    business_a, user_a = _tenant(db, "acme")
    business_b, user_b = _tenant(db, "globex")
    theirs = _document(
        db, business_b, user_b, "QS-207-F1.pdf", ["cover", "form QS-207-F1 body"]
    )
    db.commit()

    passages = search.search_passages(
        db, business_a.id, user_a.id, [theirs], "QS-207-F1"
    )

    assert passages == []
    # Sanity: the page is findable by its actual owner, so the empty result
    # above is the tenant filter, not a broken fixture.
    assert search.search_passages(
        db, business_b.id, user_b.id, [theirs], "QS-207-F1"
    )


def test_another_user_in_the_same_business_never_sees_the_page(db):
    business, owner = _tenant(db, "acme")
    colleague = User(id=uuid.uuid4(), business_id=business.id, email="b@x.test")
    db.add(colleague)
    doc = _document(db, business, owner, "log.pdf", ["cover", "form QS-207-F1 body"])
    db.commit()

    assert (
        search.search_passages(db, business.id, colleague.id, [doc], "QS-207-F1") == []
    )


@pytest.mark.parametrize(
    "kwargs",
    [{"deleted": True}, {"status": DocumentStatus.indexing}],
    ids=["soft-deleted", "not-ready"],
)
def test_pages_of_ineligible_documents_are_never_searched(db, kwargs):
    business, user = _tenant(db, "acme")
    doc = _document(
        db, business, user, "log.pdf", ["cover", "form QS-207-F1 body"], **kwargs
    )
    db.commit()

    assert search.search_passages(db, business.id, user.id, [doc], "QS-207-F1") == []


def test_searchable_pages_query_carries_every_tenant_filter():
    """Structural guard: the probes' base query must never lose a scope clause."""
    sql = str(
        repository._searchable_pages(uuid.UUID(int=1), uuid.UUID(int=2), [])
        .compile(dialect=postgresql.dialect())
    )

    for clause in (
        "document.business_id =",
        "document.uploaded_by =",
        "document.deleted_at IS NULL",
        "document.status =",
    ):
        assert clause in sql


# --- Postgres-only SQL (SQLite backs the tests; guard what Postgres runs) ------


def test_fulltext_predicate_compiles_to_websearch_tsquery_on_postgres():
    predicate = repository.fulltext_predicate("postgresql", "retention of records")

    sql = str(predicate.compile(dialect=postgresql.dialect()))

    assert "document_page.tsv @@ websearch_to_tsquery('english'" in sql


def test_postgres_fulltext_ors_the_question_instead_of_anding_it():
    """The customer-visible defect this guards.

    Handing the whole question to ``websearch_to_tsquery`` ANDs every content
    lexeme, so ``how much borax do we use`` becomes ``much & borax & use`` and one
    ordinary question word absent from the page returns nothing at all. The
    SQLite fallback ORs, so the bug reproduced only in production - which is why
    the exact tsquery Postgres receives is asserted here rather than left to the
    dialect the tests happen to run on.
    """
    predicate = repository.fulltext_predicate(
        "postgresql", "how much borax do we use?"
    )

    sql = str(
        predicate.compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )

    assert "'how or much or borax or do or we or use'" in sql


def test_postgres_fulltext_orders_by_relevance_so_the_cap_cuts_near_misses():
    """With the terms OR'd, a question can match more pages than the probe's row
    cap admits, so the cap has to keep the best-matching ones."""
    rank = repository.fulltext_rank("postgresql", "how much borax do we use?")

    sql = str(rank.compile(dialect=postgresql.dialect()))

    assert "ts_rank_cd(document_page.tsv, websearch_to_tsquery('english'" in sql
    assert repository.fulltext_rank("sqlite", "borax") is None


def test_fulltext_terms_drop_punctuation_and_are_bounded():
    """``websearch_to_tsquery`` reads a leading ``-`` as NOT, so a hyphenated code
    would negate a term; and a pasted paragraph must not build an unbounded
    tsquery."""
    assert repository.fulltext_terms("what does QS-207-F1 cover?") == [
        "what",
        "does",
        "QS",
        "207",
        "F1",
        "cover",
    ]
    assert (
        len(repository.fulltext_terms(" ".join(f"w{i}" for i in range(200))))
        == repository._MAX_FULLTEXT_TERMS
    )


def test_fulltext_predicate_falls_back_to_word_matching_off_postgres():
    predicate = repository.fulltext_predicate("sqlite", "retention of records")

    sql = str(predicate.compile(dialect=postgresql.dialect()))

    assert "tsv" not in sql
    assert "norm_text LIKE" in sql


def test_fulltext_predicate_is_none_without_a_usable_term():
    assert repository.fulltext_predicate("sqlite", "  ") is None
    assert repository.fulltext_predicate("sqlite", "a of an") is None


def test_literal_probe_compiles_to_a_normalised_like():
    """The literal probe is the same predicate on both dialects - the pg_trgm
    index only makes it faster, never different."""
    stmt = repository._searchable_pages(
        uuid.UUID(int=1), uuid.UUID(int=2), [uuid.UUID(int=3)]
    ).where(DocumentPage.norm_text.contains("qs207f1", autoescape=True))

    sql = str(stmt.compile(dialect=postgresql.dialect()))

    assert "document_page.norm_text LIKE" in sql


# --- The match form is maintained on every write path --------------------------


def test_norm_text_tracks_text_on_write():
    """A page stored without its match form is silently unsearchable, so the
    model keeps the two in step rather than trusting each caller."""
    page = DocumentPage(document_id=uuid.UUID(int=1), page_no=1, text="Form QS-207-F1")
    assert page.norm_text == "formqs207f1"

    page.text = "Replaced By REV.0"
    assert page.norm_text == "replacedbyrev0"


def test_replace_pages_stores_the_match_form(db):
    business, user = _tenant(db, "acme")
    doc = _document(db, business, user, "log.pdf", ["Form QS-207-F1 applies"])
    db.commit()

    (page,) = db.query(DocumentPage).filter_by(document_id=doc.id).all()

    assert page.norm_text == normalise_text(page.text)
