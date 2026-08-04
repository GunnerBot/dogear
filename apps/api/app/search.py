"""Vectorless lexical search over stored per-page document text.

The product bar: a customer asks about a rare literal string - a form code, a
part number, a lot code, a supplier, a chemical, a person, a clause reference -
buried anywhere in their own corpus, and the containing document and page reach
the answer step.

Recall alone is not the bar. A search that returns the answer at position 89 of
96 passages has spent the whole prompt budget to bury the evidence, and a model
does not read position 89 the way it reads position 2. So the second bar is
precision: hold recall, emit as little else as possible.

A search runs in three parts:

1. ``extract_literals`` pulls candidates out of the query - quoted spans and
   every token that is not an English function word. **Rarity, not shape, is
   what makes a needle**, so ``hyssop`` and ``QS-207-F1`` are the same kind of
   candidate and are treated identically from here on.
2. Two probes of the shared contract, unioned: a substring probe over the
   normalised page text for each literal, and a full-text probe over
   ``document_page.tsv`` for the question's words. The document filename is
   checked in Python against the same literals.
3. Score by *measured* rarity, collapse byte-identical pages, cap, and assemble
   passages for the engine's ``RetrieveRequest``.

**The SQL probes are supersets, never the definition.** The match predicate
itself is decided in Python, in ``matches``, against the page's own text: that
keeps the recall guarantee in one dialect-free place where no tokeniser
quirk, similarity threshold or index limitation can weaken it, and it is why
the invariant is testable on SQLite while production runs Postgres.
"""

import dataclasses
import re
import uuid
from collections.abc import Sequence

from sqlalchemy.orm import Session

from app import repository
from app.models import Document, normalise_text

# Shortest candidate worth probing. pg_trgm cannot serve a shorter pattern, and
# a one- or two-character literal matched as a substring of separator-stripped
# text hits half the corpus ("f1" inside "prof1le"), so it is noise rather than
# evidence whatever its shape.
_MIN_LITERAL_LEN = 3
# How many pages of the user's own corpus a literal may appear on and still
# count as evidence. Past this it is corpus vocabulary ("log", "record") or a
# form header ("2026"), not a needle.
#
# **One rule for every literal.** Shape used to decide this - a token with a
# digit in it was probed uncapped and exempted from the test - which made
# ``2026`` stronger evidence than ``hyssop``, and left the live chat route with
# an unbounded probe. The count is measured per tenant, exactly and for free, by
# the probe itself (see ``_probe``) rather than estimated from a Postgres-side
# statistic.
_MAX_EVIDENCE_PAGES = 12
# Hit pages kept after ranking, and a real ceiling: nothing is exempt. Confirmed
# hits used to be, so a query matching a common token emitted sixty-odd pages
# and buried the answer inside them. Ranking is what protects recall now.
_MAX_HIT_PAGES = 12
# Hit pages the cap reserves for full-text evidence, when there is any. Without
# it a literal sitting on twelve pages fills the cap and silences the only probe
# that can reach a page holding none of the query's literals.
_MIN_FULLTEXT_PAGES = 4
# Total characters of passage text sent to the engine. Public because the
# operating point is a measured decision, and the accuracy harness reports which
# one a run was scored at.
#
# **Chosen on answer accuracy, not on retrieval recall.** Measured end to end on
# the real corpus - all 171 cases at every budget, answers graded through a live
# engine, 20k and 60k run twice for a noise floor (answers correct on the 168
# cases graded in every run / delivered page recall / mean characters):
#
#     10k  147  163/171   9,886        32k  149  170/171  30,130
#     20k  151  169/171  19,604        40k  147  170/171  34,684
#          148                         60k  152  170/171  36,387
#                                           149
#
# Two runs at the *same* budget disagree on 9 of 170 cases and score 3 apart, so
# every difference in that column is inside the noise: McNemar against 60k gives
# p >= 0.227 everywhere, and 60k against its own repeat gives p = 0.508. Answer
# accuracy therefore does not distinguish any budget from 10k up, which kills the
# assumption this was set on: nothing above 20k is being bought with tokens.
#
# What *is* measurable is where the cap starts to bite. Mean delivered characters
# at a 60k cap is 36k, so the cap almost never binds: cutting it to 40k saves 5%.
# It only buys tokens back once it cuts below the mean - and that is also where
# delivered page recall starts falling (169/171 at 20k, 163/171 at 10k). 32k is
# the last point that holds every retrieval number at its 60k value (170/171,
# mean rank 1.73, MRR 0.839) while cutting 17% of the characters and 16% of the
# passages. 20k is measured and available for another 10k characters a question,
# but it costs a delivered page, and the answer layer cannot certify that page as
# free - so it is not spent here.
CHAR_BUDGET = 32_000
# Characters of any single page. A receiving log exports 28,000 characters onto
# one page; two of those spent the entire budget, and every later page - the one
# the customer actually asked about included - was admitted as a few hundred
# characters of tail that did not even contain the needle. A window centred on
# the match carries the evidence, and leaves room for the other eleven pages.
#
# Measured on the real corpus (page recall / mean characters / hit pages
# delivered without the needle in them, out of 171):
#
#     1,500   170   23,080   9        4,000   171   41,725   5
#     2,000   170   28,578   8        6,000   171   50,006   3
#     3,000   170   36,399   6       10,000   168   52,850   3
#
# 3,000 is the knee: characters fall by a third against the 52,778 the old
# whole-page admission spent, and delivered evidence is already better than it
# was (6 against 7). Widening to 4,000 buys the last case for 5,300 more
# characters a question - a real trade, not a free one, so it is one constant to
# change if the answer layer later says the case is worth more than the context.
_MAX_PASSAGE_CHARS = 3_000
# Ceiling on the full-text probe, which proves nothing about a literal and so
# must not be allowed to drag a whole corpus into memory.
_FULLTEXT_CANDIDATES = 200
# Characters of page text sent back with a citation.
_SNIPPET_LEN = 320
# Pages either side of a hit sent along as context, for a sentence that runs
# across a page break. Pure context: it proves nothing and is the first thing
# the budget cuts.
_NEIGHBOUR_PAGES = 1

# A document *named* for the literal is document-level evidence, as strong as a
# body hit on a literal unique to one page.
_FILENAME_SCORE = 1.0
# Relevance of a page the full-text probe never returned. Sorts last among pages
# the probe did rank, and never against a page of a different score.
_UNRANKED = 1 << 30

# How a passage reached the engine. The distinction is load-bearing: the answer
# prompt tells the model what was proven, and the UI badges a citation by it.
# Labelling a context page as proof is how a model cites the wrong page of a
# repetitive log with full confidence.
MATCH_LEXICAL = "lexical"  # A query literal was found in this page's text.
MATCH_FILENAME = "filename"  # A query literal was found in the document's name.
MATCH_FULLTEXT = "fulltext"  # The page matched the question's words, no literal.
MATCH_CONTEXT = "context"  # Neighbour of a hit page. Proves nothing.

# A quoted span is a literal by the user's own declaration. Double quotes only:
# an apostrophe in ordinary English ("what's") would pair with the wrong mark.
_QUOTED_RE = re.compile(r"[\"“”]([^\"“”]+)[\"“”]")
# A word, keeping internal separators so "QS-207-F1" and "REV.0" stay whole.
_TOKEN_RE = re.compile(r"\w+(?:[-./]\w+)*")

# English function words: too common to be evidence of anything, whatever their
# case. Every candidate is tested against this, so it is a general-purpose
# stoplist and deliberately holds no domain vocabulary - a domain word that
# happens to be common in *this* customer's corpus is filtered by measured page
# frequency instead (``_MAX_EVIDENCE_PAGES``), which no fixed list can know.
_COMMON_WORDS = frozenset(
    """
    a about above after again against all also am an and any are as at be
    because been before being below between both but by came can cannot come
    could did do does doing done down during each either else enough even ever
    every few first for from further get gets getting give given go going got
    had has have having he her here hers him his how however i if in into is it
    its itself just keep kept know known let like list made make many may me
    might mine more most much must my need needs never new next no none nor not
    now of off often on once one only onto or other others otherwise ought our
    ours out over own per please put rather really same say says see seen shall
    she should show shown since so some something still such take taken tell
    than that the their them then there therefore these they thing things this
    those though through thus to told too took two under until up upon us use
    used uses using very want was way we well were what when where whether
    which while who whole whom why will with within without would yes yet you
    your
    """.split()
)


@dataclasses.dataclass(frozen=True)
class Literal:
    """A rare-string candidate pulled out of the query.

    There is deliberately no ``kind``: how strong a match on a literal is comes
    from its measured page count in this tenant's corpus, never from what the
    token looks like.

    Attributes:
      raw: The candidate as the user wrote it.
      norm: Its match form (see ``models.normalise_text``).
    """

    raw: str
    norm: str


@dataclasses.dataclass
class _Hit:
    """One page (or filename) that matched, with the evidence behind it.

    Attributes:
      document_id: Document the page belongs to.
      page_no: 1-based page number.
      score: Orders hits *within* their tier. For a confirmed hit it is the sum
        of the rarity scores of the literals the page proves; for a full-text
        hit, the fraction of the question's content words it holds.
      confirmed: A query literal was actually found in the page text or the
        document name. Confirmed hits rank ahead of every full-text hit.
      match: One of the ``MATCH_*`` kinds.
      needle: The string to centre a clip or snippet on.
      relevance: Where the full-text probe ranked this page, or ``_UNRANKED``
        when it did not return it. Breaks score ties only (see ``order_hits``).
    """

    document_id: uuid.UUID
    page_no: int
    score: float
    confirmed: bool
    match: str
    needle: str | None = None
    relevance: int = _UNRANKED


def _rarity_score(page_count: int) -> float:
    """Evidence strength of a literal found on ``page_count`` tenant pages.

    The honest signal, and the only one: a literal on one page of the corpus
    pins the answer, one on twelve pages barely narrows it. Token shape says
    nothing about either.
    """
    return 1.0 / page_count if page_count else 0.0


# What a literal too common to pull pages in is still worth as a tiebreaker
# between pages something rarer already found. A floor, not a measurement: all
# the capped probe learned is that the literal is on more pages than the cap.
_OVERFLOW_SCORE = _rarity_score(_MAX_EVIDENCE_PAGES + 1)


def extract_literals(query: str) -> list[Literal]:
    """Extracts the rare-string candidates from a query.

    Quoted spans first (the user declared those literal), then every token that
    is not an English function word and is long enough to match on. Nothing is
    dropped for looking too ordinary and nothing is capped: at a few hundred
    pages a probe is microseconds, and ranking candidates by length used to
    discard exactly the rare word the question was about - for "the quantity of
    hyssop herb powder delivered by the supplier" it kept
    ``receiving/delivered/quantity/supplier`` and threw ``hyssop`` away.

    Duplicates collapse by match form, so ``"QS-207-F1"`` quoted and bare yield
    one candidate.

    Args:
      query: The user's question.

    Returns:
      Candidates in query order; empty when the query holds none, which leaves
      the caller running the full-text probe alone.
    """
    candidates = [*_QUOTED_RE.findall(query), *_TOKEN_RE.findall(query)]
    literals: list[Literal] = []
    seen: set[str] = set()
    for raw in candidates:
        norm = normalise_text(raw)
        if len(norm) < _MIN_LITERAL_LEN or norm in _COMMON_WORDS or norm in seen:
            continue
        seen.add(norm)
        literals.append(Literal(raw=raw, norm=norm))
    return literals


def content_words(query: str) -> list[str]:
    """The query's content words, in match form, deduped in query order.

    Used to score full-text evidence: a page holding more of the question is
    better evidence than one holding less. Function words are excluded so a
    page cannot score for matching "the".
    """
    words: list[str] = []
    for token in _TOKEN_RE.findall(query):
        norm = normalise_text(token)
        if (
            len(norm) >= _MIN_LITERAL_LEN
            and norm not in _COMMON_WORDS
            and norm not in words
        ):
            words.append(norm)
    return words


def matches(text: str, literal: Literal) -> bool:
    """Whether ``literal`` occurs in ``text``. The one match predicate.

    A substring of the normalised text, so case, separator style and PDF line
    breaks inside the token all fall away.
    """
    return literal.norm in normalise_text(text)


def _break_ties_by_breadth(hits: Sequence[_Hit]) -> list[_Hit]:
    """Re-orders score-ranked ``hits`` so tied pages alternate between documents.

    Rarity scores every page holding the same literals identically, and a form
    log repeats those literals on every page - so a ten-page daily-verification
    log produced ten hits tied on score, took every slot in document order, and
    pushed the one page that actually answered the question out of the cap. The
    tie is real (those pages *are* equally good evidence for the literal); what
    is wrong is settling it by document order and spending ten slots on it.

    Only *tied* runs are interleaved. A page that scores higher keeps its place
    outright, because a document holding several genuinely rarer matches - a
    receiving log where each page carries its own lot number - is not a
    repetitive log and must not be rationed.
    """
    depth: dict[uuid.UUID, int] = {}
    score: float | None = None
    group = -1
    ranked = []
    for position, hit in enumerate(hits):
        if hit.score != score:
            score, depth, group = hit.score, {}, group + 1
        round_no = depth.get(hit.document_id, 0)
        depth[hit.document_id] = round_no + 1
        ranked.append((group, round_no, position, hit))
    ranked.sort(key=lambda row: row[:3])
    return [row[3] for row in ranked]


def order_hits(hits: Sequence[_Hit], doc_order: dict[uuid.UUID, int]) -> list[_Hit]:
    """Ranks every hit by evidence strength. No cut - this is ranking quality.

    Confirmed hits first, then by measured rarity, then by the full-text
    probe's own relevance, with tied runs interleaved across documents. Kept
    separate from ``rank_hits`` because ranking and truncation fail differently
    and a measurement that conflates them cannot tell "the ranker put the answer
    40th" from "the budget stopped at 12".

    **Relevance breaks ties and nothing else.** A ten-page maintenance log whose
    every page holds the same query literal produces ten hits tied on rarity, and
    settling that by page number puts page 1 first for no reason - which is how
    the page answering the question, ranked *first* by ``ts_rank_cd``, came
    tenth. Ordering within a tie cannot lose recall, so leaning on a signal only
    Postgres computes is safe here in a way that using it as a filter would not
    be: off Postgres every page is ``_UNRANKED`` and the order falls back to
    document then page, exactly as before.
    """
    ordered = sorted(
        hits,
        key=lambda hit: (
            not hit.confirmed,
            -hit.score,
            hit.relevance,
            doc_order.get(hit.document_id, 0),
            hit.page_no,
        ),
    )
    return _break_ties_by_breadth(
        [h for h in ordered if h.confirmed]
    ) + _break_ties_by_breadth([h for h in ordered if not h.confirmed])


def rank_hits(ordered: Sequence[_Hit]) -> list[_Hit]:
    """Cuts an ``order_hits`` ranking to ``_MAX_HIT_PAGES``.

    The cap is real and nothing is exempt from it. Confirmed hits used to be, on
    the reasoning that cost is no excuse for losing the answer page - but the
    result was a query emitting sixty-odd pages with the answer somewhere inside
    them, which loses the answer just as thoroughly and costs the whole budget
    doing it. Measured rarity, and then breadth across documents, are what
    protect the answer page now.

    ``_MIN_FULLTEXT_PAGES`` slots stay reserved for weak evidence whenever there
    is any, because a literal sitting on twelve pages would otherwise fill the
    cap and silence the only probe that can reach a page holding none of the
    query's literals.
    """
    confirmed = [hit for hit in ordered if hit.confirmed]
    weak = [hit for hit in ordered if not hit.confirmed]
    weak_kept = weak[
        : min(len(weak), max(_MIN_FULLTEXT_PAGES, _MAX_HIT_PAGES - len(confirmed)))
    ]
    return confirmed[: _MAX_HIT_PAGES - len(weak_kept)] + weak_kept


def collapse_duplicates(
    hits: Sequence[_Hit],
    text_by_page: dict[tuple[uuid.UUID, int], str],
    doc_order: dict[uuid.UUID, int],
) -> list[_Hit]:
    """Drops every hit page whose text repeats one already kept.

    Customers re-upload: three byte-identical pairs exist in a 31-document real
    corpus. Both copies match, both consume the budget, and which one gets cited
    is decided by insertion order - so the second copy is pure cost and a
    citation coin-flip. The same is true of a form log that repeats one grid
    twenty times.

    Comparison is on the match form, so two pages differing only in punctuation
    or line wrapping still count as the same page. The survivor is the earliest
    in document-then-page order, which makes the choice deterministic instead of
    dependent on which copy the probe happened to return first.
    """
    kept: list[_Hit] = []
    seen: set[str] = set()
    for hit in sorted(hits, key=lambda h: (doc_order.get(h.document_id, 0), h.page_no)):
        text = normalise_text(text_by_page.get((hit.document_id, hit.page_no), ""))
        if text and text in seen:
            continue
        seen.add(text)
        kept.append(hit)
    return kept


def _match_offset(text: str, needle: str) -> int:
    """Offset in ``text`` of the normalised ``needle``, or 0 if absent."""
    positions = [i for i, char in enumerate(text) if char.isalnum()]
    index = normalise_text(text).find(needle)
    return positions[index] if 0 <= index < len(positions) else 0


def _clip(text: str, needle: str | None, budget: int) -> str:
    """Cuts ``text`` to ``budget`` characters around its match.

    Only reached by a page so large it would not fit the budget on its own.
    Clipping keeps the evidence; dropping the page would lose it.
    """
    if len(text) <= budget:
        return text
    start = max(0, _match_offset(text, needle or "") - budget // 2)
    return text[start : start + budget]


def _passage(document_id: uuid.UUID, page_no: int, text: str, match: str) -> dict:
    """One entry of the engine's ``RetrieveRequest.passages``.

    ``node_id`` stays None: the engine cites nodes from the tree it already
    holds, and page-level precision comes from ``page_no``.
    """
    return {
        "doc_id": str(document_id),
        "page_no": page_no,
        "node_id": None,
        "text": text,
        "match": match,
    }


def _assemble(
    hits: Sequence[_Hit],
    text_by_page: dict[tuple[uuid.UUID, int], str],
    filename_by_id: dict[uuid.UUID, str],
    doc_order: dict[uuid.UUID, int],
    char_budget: int,
) -> list[dict]:
    """Builds passages: every hit page, then one neighbour page either side.

    Admission order is the cut order. Confirmed hit pages go in first, then
    full-text hits, then neighbours - so when the budget bites it cuts context
    off the weakest evidence. A *hit* page is only ever clipped around its
    match, never dropped: dropping an oversized page hands the answer that
    page's neighbours instead of the page the customer asked about, which is the
    worst possible trade. Only neighbours are dropped whole once the budget is
    spent.

    Every passage is a window of at most ``_MAX_PASSAGE_CHARS`` centred on what
    matched, so no single oversized page can spend the budget the other eleven
    need.

    A neighbour carries ``MATCH_CONTEXT``, never ``MATCH_LEXICAL``. It was
    admitted for adjacency and nothing was proven on it; telling the answer
    model otherwise is how a citation of the wrong page of a repetitive log gets
    badged as proven.
    """
    admitted: dict[tuple[uuid.UUID, int], dict] = {}
    remaining = char_budget

    def admit(
        hit: _Hit, page_no: int, match: str, needle: str | None, *, clip: bool
    ) -> None:
        nonlocal remaining
        key = (hit.document_id, page_no)
        if key in admitted:
            return
        text = text_by_page.get(key)
        if text is None:
            # A filename hit on a document with no stored page text: the
            # filename itself is the evidence, so send that.
            if match != MATCH_FILENAME:
                return
            text = filename_by_id.get(hit.document_id, "")
        text = _clip(text, needle, _MAX_PASSAGE_CHARS)
        if not text:
            return
        if len(text) > remaining:
            # Below a snippet's worth of room there is nothing usable left to
            # clip out: admitting it spends a passage slot on an empty string.
            if not clip or remaining < _SNIPPET_LEN:
                return
            text = _clip(text, needle, remaining)
        remaining -= len(text)
        admitted[key] = _passage(hit.document_id, page_no, text, match)

    for hit in hits:
        if hit.confirmed:
            admit(hit, hit.page_no, hit.match, hit.needle, clip=True)
    for hit in hits:
        if not hit.confirmed:
            admit(hit, hit.page_no, hit.match, hit.needle, clip=True)
    for hit in hits:
        for offset in range(-_NEIGHBOUR_PAGES, _NEIGHBOUR_PAGES + 1):
            if offset and hit.page_no + offset >= 1:
                admit(hit, hit.page_no + offset, MATCH_CONTEXT, None, clip=False)

    ordered = sorted(admitted, key=lambda key: (doc_order.get(key[0], 0), key[1]))
    return [admitted[key] for key in ordered]


def _probe(
    db: Session,
    business_id: uuid.UUID,
    user_id: uuid.UUID,
    document_ids: Sequence[uuid.UUID],
    literal: Literal,
) -> list[repository.PageRow] | None:
    """Pages holding one literal, or None when it is not rare in this corpus.

    The corpus-frequency test, and the whole cost bound on the literal probe.
    Every literal gets one probe capped at ``_MAX_EVIDENCE_PAGES + 1`` rows, so
    a literal that turns out to be everyday vocabulary or a form header is
    detected by overflowing the cap and its evidence is discarded *whole* -
    never truncated, which would silently drop the answer's page. Under the cap
    the result set is complete, so recall is exact and ``len(rows)`` is the
    literal's exact per-tenant page count.
    """
    rows = repository.find_pages_containing(
        db,
        business_id,
        user_id,
        document_ids,
        [literal.norm],
        limit=_MAX_EVIDENCE_PAGES + 1,
    )
    return None if len(rows) > _MAX_EVIDENCE_PAGES else rows


def _proven(text: str, literals: Sequence[Literal]) -> Literal | None:
    """The longest literal actually present in ``text``, or None.

    Longest rather than rarest: this picks what a snippet is centred on, and the
    longest match is the most specific thing the page can show the customer.
    """
    found = [lit for lit in literals if matches(text, lit)]
    return max(found, key=lambda lit: len(lit.norm), default=None)


def snippet(text: str, literals: Sequence[Literal]) -> str:
    """A window of page text around the best literal match in it.

    What a citation shows the customer. A node summary says what the section is
    about; this says which words actually matched, which is the whole point of
    a needle answer.
    """
    if len(text) <= _SNIPPET_LEN:
        return text
    best = _proven(text, literals)
    window = _clip(text, best.norm if best else None, _SNIPPET_LEN)
    prefix = "" if text.startswith(window) else "…"
    suffix = "" if text.endswith(window) else "…"
    return f"{prefix}{window}{suffix}"


def evidence(
    passages: Sequence[dict],
    doc_id: str,
    page_start: int | None,
    page_end: int | None,
    literals: Sequence[Literal],
) -> tuple[str, str] | None:
    """How a citation was found and the text that proves it, or None.

    Maps one engine reference back onto the lexical passages that were sent with
    the query, so a citation can say whether it rests on a proven literal hit
    (``lexical``/``filename``) or only on the engine's structural reasoning.

    **The proof has to come from the cited page.** Taking the strongest proof
    anywhere in the enclosing node's page range badged a claim drawn from page 9
    as proven because page 7 held the literal, and a reference spanning several
    pages cannot say which of them the claim came from - so a multi-page
    citation is structural by construction.

    Args:
      passages: The passages sent to the engine for this query.
      doc_id: The reference's document id, as a string.
      page_start: First page of the reference's node, if any.
      page_end: Last page of the reference's node, if any.
      literals: The query's literals, for centring the snippet.

    Returns:
      ``(match, snippet)`` when the cited page itself proves a literal, else
      None - a page that only reached the engine as context proves nothing, so
      the caller keeps the engine's own snippet and calls the citation
      structural.
    """
    if page_start is None or (page_end is not None and page_end != page_start):
        return None
    cited = next(
        (
            passage
            for passage in passages
            if passage["doc_id"] == doc_id and passage["page_no"] == page_start
        ),
        None,
    )
    if cited is None or _proven(cited["text"], literals) is None:
        return None
    # The kind describes the proof, not how the page was admitted: a literal
    # found in the page text is a lexical proof whichever probe pulled the page.
    match = MATCH_FILENAME if cited["match"] == MATCH_FILENAME else MATCH_LEXICAL
    return match, snippet(cited["text"], literals)


@dataclasses.dataclass(frozen=True)
class _Ranking:
    """Every hit for one query, ranked, before any cut is applied."""

    hits: list[_Hit]
    text_by_page: dict[tuple[uuid.UUID, int], str]
    filename_by_id: dict[uuid.UUID, str]
    doc_order: dict[uuid.UUID, int]


def _search(
    db: Session,
    business_id: uuid.UUID,
    user_id: uuid.UUID,
    documents: Sequence[Document],
    query: str,
) -> _Ranking:
    """Runs the three probes and ranks what they found. No cap, no budget.

    Split out from ``search_passages`` so ranking quality can be measured
    independently of what the page cap and character budget then deliver: they
    are different failures, and a single number covering both is how "the answer
    reached the context at rank 89" read as a success for so long.

    Every probe is constrained to the requesting user's own non-deleted ready
    documents, and the scope is re-resolved here rather than taken on trust from
    ``documents`` - the filename probe reads its evidence straight off the
    document row, so a caller passing in someone else's document would otherwise
    leak the name and force that document into the engine's selected set.
    """
    empty = _Ranking([], {}, {}, {})
    if not documents:
        return empty
    documents = repository.get_chat_documents(
        db, business_id, user_id, [doc.id for doc in documents]
    )
    if not documents:
        return empty
    literals = extract_literals(query)
    document_ids = [doc.id for doc in documents]
    doc_order = {doc.id: i for i, doc in enumerate(documents)}
    filename_by_id = {doc.id: doc.filename for doc in documents}

    text_by_page: dict[tuple[uuid.UUID, int], str] = {}
    hits: dict[tuple[uuid.UUID, int], _Hit] = {}

    # Probe 1 - the literals themselves, in the page body. The recall guarantee,
    # and the only place evidence strength is decided: one probe per literal,
    # scored by the page count that probe measured.
    #
    # A literal that overflows the cap cannot pull pages in - on more than
    # ``_MAX_EVIDENCE_PAGES`` of the tenant's pages it is vocabulary, not a
    # needle - but it still tells two pages apart once something rarer has
    # pulled them in, so it keeps the rarity the probe measured for it (a floor:
    # all the probe learned is "more than the cap"). Without that, every page
    # holding the question's one uncommon word scored identically and the tie
    # broke on document order, which is how the page holding *all three* of the
    # question's words lost to nine pages of an unrelated log holding one.
    rarity: dict[str, float] = {}
    rare: list[Literal] = []
    rows: list[repository.PageRow] = []
    for literal in literals:
        found = _probe(db, business_id, user_id, document_ids, literal)
        if found is None:
            rarity[literal.norm] = _OVERFLOW_SCORE
            continue
        # Zero body pages still leaves a usable literal: it is rare by any
        # measure, and it may live in a filename, which is where a form code
        # often lives alone (probe 3).
        rarity[literal.norm] = _rarity_score(len(found))
        rare.append(literal)
        rows += found

    scored = [lit for lit in literals if lit.norm in rarity]
    for document_id, page_no, text in rows:
        text_by_page[(document_id, page_no)] = text
        proven = [lit for lit in rare if matches(text, lit)]
        if proven:
            hits[(document_id, page_no)] = _Hit(
                document_id=document_id,
                page_no=page_no,
                score=sum(
                    rarity[lit.norm] for lit in scored if matches(text, lit)
                ),
                confirmed=True,
                match=MATCH_LEXICAL,
                # Centre the window on the *rarest* literal the page proves,
                # not the longest. On a 28,000-character receiving log the
                # longest match is usually a header word at the top of the page,
                # so the window closed before reaching the row the question was
                # about: the page arrived and the evidence did not.
                needle=max(
                    proven, key=lambda lit: (rarity[lit.norm], len(lit.norm))
                ).norm,
            )

    # Probe 2 - the query's words, via full-text search. Weak evidence, and the
    # whole of the search when the query yields no literal at all. Scored by how
    # much of the question the page actually holds, so the cap trims the pages
    # that matched least rather than the ones that sort last.
    words = content_words(query)
    for relevance, (document_id, page_no, text) in enumerate(
        repository.find_pages_by_fulltext(
            db, business_id, user_id, document_ids, query, _FULLTEXT_CANDIDATES
        )
    ):
        text_by_page.setdefault((document_id, page_no), text)
        # Rows arrive in relevance order (``ts_rank_cd`` on Postgres), so their
        # position is the signal - recorded even for a page probe 1 already
        # confirmed, which is the only thing that can separate equally rare
        # pages of one repetitive document.
        if (document_id, page_no) in hits:
            hits[(document_id, page_no)].relevance = relevance
            continue
        norm = normalise_text(text)
        present = [word for word in words if word in norm]
        hits[(document_id, page_no)] = _Hit(
            document_id=document_id,
            page_no=page_no,
            score=len(present) / len(words) if words else 0.0,
            confirmed=False,
            match=MATCH_FULLTEXT,
            # Where to centre the clip if this page overruns the budget.
            needle=max(present, key=len) if present else None,
            relevance=relevance,
        )

    # Probe 3 - the filename, which is where a literal often lives alone. The
    # document's first page carries it, so it doubles as opening context.
    for doc in documents:
        if not any(matches(doc.filename, lit) for lit in rare):
            continue
        key = (doc.id, 1)
        if key in hits and hits[key].confirmed:
            continue
        hits[key] = _Hit(
            document_id=doc.id,
            page_no=1,
            score=_FILENAME_SCORE,
            confirmed=True,
            match=MATCH_FILENAME,
        )

    ordered = order_hits(
        collapse_duplicates(list(hits.values()), text_by_page, doc_order), doc_order
    )
    return _Ranking(ordered, text_by_page, filename_by_id, doc_order)


def ranked_pages(
    db: Session,
    business_id: uuid.UUID,
    user_id: uuid.UUID,
    documents: Sequence[Document],
    query: str,
) -> list[tuple[uuid.UUID, int]]:
    """Every page the probes found, best first, before the cap or the budget.

    The measurement surface for ranking quality (recall@k, MRR). What
    ``search_passages`` actually delivers is this list truncated twice over, and
    the two must be measured apart.
    """
    ranking = _search(db, business_id, user_id, documents, query)
    return [(hit.document_id, hit.page_no) for hit in ranking.hits]


def search_passages(
    db: Session,
    business_id: uuid.UUID,
    user_id: uuid.UUID,
    documents: Sequence[Document],
    query: str,
    char_budget: int = CHAR_BUDGET,
) -> list[dict]:
    """Finds the query's literals in ``documents`` and builds engine passages.

    Args:
      db: Session.
      business_id: Requesting tenant.
      user_id: Requesting user.
      documents: The chat's in-scope documents.
      query: The user's question.
      char_budget: Total passage characters. A parameter only so the accuracy
        harness can measure recall at a range of budgets against the real code
        rather than against a model of it; production always takes the default.

    Returns:
      ``Passage`` dicts for ``RetrieveRequest.passages``, ordered by document
      then page and bounded by the character budget. Empty when nothing matched,
      which the caller must treat as "no evidence" rather than as a licence to
      answer from titles and summaries.
    """
    ranking = _search(db, business_id, user_id, documents, query)
    if not ranking.hits:
        return []
    kept = rank_hits(ranking.hits)
    text_by_page, doc_order = ranking.text_by_page, ranking.doc_order
    wanted = {
        (hit.document_id, hit.page_no + offset)
        for hit in kept
        for offset in range(-_NEIGHBOUR_PAGES, _NEIGHBOUR_PAGES + 1)
        if hit.page_no + offset >= 1
    }
    missing = wanted - set(text_by_page)
    if missing:
        for document_id, page_no, text in repository.find_pages_at(
            db,
            business_id,
            user_id,
            sorted({document_id for document_id, _ in missing}, key=doc_order.get),
            sorted({page_no for _, page_no in missing}),
        ):
            if (document_id, page_no) in missing:
                text_by_page[(document_id, page_no)] = text

    return _assemble(
        kept, text_by_page, ranking.filename_by_id, doc_order, char_budget
    )
