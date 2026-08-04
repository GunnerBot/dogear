"""Fixture corpus for the needle-in-a-haystack accuracy harness.

Eight documents shaped like the ones customers actually upload - a form-response
log, a converted Word verification log, a narrative SOP, a supplier register, a
maintenance history, a quality manual, a dense batch-record export and shift
handover notes. Every document is multi-page and repetitive, and every needle is
buried mid-document rather than on page one.

The corpus exists to be *hard*. Each ``Case`` names one way lexical search is
known to break:

* the needle lives in exactly one document out of eight;
* a decoy differing by a single character lives in two other documents;
* PDF extraction split the needle across a line break;
* the needle exists only in the filename, never in the body;
* the holding document's structure inference fell back to the engine's flat
  one-node-per-page tree (``pageindex_client._page_nodes``), the shape real form
  logs and dense exports get;
* the needle is two characters long, below the trigram floor;
* the needle sits on a page larger than the whole passage character budget;
* the needle is an ordinary lowercase word with nothing code-like about it, so
  only its rarity marks it out;
* the question never names the needle at all, and surrounds the words that do
  appear on the page with ordinary English that does not - the shape customers
  actually type.

Text is generated rather than pasted so the module stays small, but the shapes
(header rows, repeated columns, revision blocks) are the shapes that make real
documents hard to search. Nothing here is tuned to the retrieval implementation:
a needle is planted, and the harness reports whether it came back.
"""

import itertools

from app.eval_types import Case, FixtureDocument

# Page geometry. Small enough that the whole corpus fits an in-memory SQLite
# database in well under a second, large enough that a needle is genuinely
# buried: 59 pages across eight documents.
_RECEIVING_PAGES = 6
_FAC_PAGES = 5
_SOP_PAGES = 10
_SUPPLIER_PAGES = 7
_MAINTENANCE_PAGES = 8
_MANUAL_PAGES = 12
_BATCH_PAGES = 5
_HANDOVER_PAGES = 6

# The dense batch-record page overruns ``search.CHAR_BUDGET`` (32k) several times
# over on its own, so the needle on it can only survive by being clipped around
# rather than dropped. 800 rows of ~90 characters lands at roughly 72k.
_DENSE_ROWS = 800


_SUPPLIERS = (
    "Northgate Dairy",
    "Coldstream Produce",
    "Harbour Point Foods",
    "Verity Ingredients",
    "Ashfield Packaging",
)
_RECEIVERS = ("R. Alvarez", "M. Okonkwo", "S. Petrov", "J. Whitfield")
_CONDITIONS = ("Accepted", "Accepted", "Accepted", "Accepted - minor scuff")


def _plant(pages: list[str], page_no: int, line: str) -> None:
    """Appends ``line`` to page ``page_no`` (1-based), where a needle lives."""
    pages[page_no - 1] = f"{pages[page_no - 1]}\n{line}"


def _receiving_log() -> list[str]:
    """A Google-Forms receiving log: header plus ten identical-shaped rows."""
    pages = []
    for page_no in range(1, _RECEIVING_PAGES + 1):
        lines = [
            "RECEIVING LOG - Form Responses 4",
            f"Page {page_no} of {_RECEIVING_PAGES}",
            (
                "Timestamp | PO Number | Supplier | Lot | Pallets | Temp C | "
                "Received by | Condition"
            ),
        ]
        for row in range(10):
            n = (page_no - 1) * 10 + row
            lines.append(
                f"2026-03-{n % 28 + 1:02d} 0{n % 4 + 5}:{n * 7 % 60:02d} | "
                f"PO-9{n:04d} | {_SUPPLIERS[n % len(_SUPPLIERS)]} | "
                f"LOT#{5100 + n * 7}C | {n % 9 + 2} | {n % 4 + 2}.{n % 10} | "
                f"{_RECEIVERS[n % len(_RECEIVERS)]} | "
                f"{_CONDITIONS[n % len(_CONDITIONS)]}"
            )
        pages.append("\n".join(lines))

    _plant(
        pages,
        4,
        "2026-03-19 06:41 | PO-90312 | Harbour Point Foods | LOT#7788B | 6 | "
        "4.1 | S. Petrov | Rejected - seal damage on two pallets",
    )
    # The decoy: one character away from the maintenance history's real part
    # number, in a document that has nothing to do with it.
    _plant(
        pages,
        2,
        "2026-03-08 05:12 | PO-90118 | Verity Ingredients | LOT#5240C | 3 | "
        "3.7 | M. Okonkwo | Accepted - spare gasket A1B-99042/Y received",
    )
    return pages


def _fac_log() -> list[str]:
    """A converted Word verification log. Its form code is only in the filename.

    Real converted logs carry the code in a header image or a footer that
    conversion drops, which is exactly why the filename probe exists.
    """
    pages = []
    for page_no in range(1, _FAC_PAGES + 1):
        lines = [
            "TEMPERATURE AND HUMIDITY VERIFICATION LOG",
            "Revision 0 - effective 12 January 2026",
            f"Page {page_no} of {_FAC_PAGES}",
            "Date | Time | Location | Temp C | RH % | Verified by | Comments",
        ]
        for row in range(12):
            n = (page_no - 1) * 12 + row
            lines.append(
                f"2026-02-{n % 28 + 1:02d} | {n % 12 + 7}:00 | "
                f"Cold store {n % 3 + 1} | {n % 5 + 1}.{n % 10} | "
                f"{55 + n % 20} | {_RECEIVERS[n % len(_RECEIVERS)]} | "
                "Within specification"
            )
        pages.append("\n".join(lines))
    return pages


_SOP_SECTIONS = (
    "Purpose",
    "Scope",
    "Responsibilities",
    "Cleaning agents",
    "Rinse water sampling",
    "Deviation handling",
    "Swab locations",
    "Acceptance criteria",
    "Records and retention",
    "Revision history",
)
_SOP_PARAGRAPHS = (
    (
        "This protocol establishes the requirements for verifying that product "
        "contact surfaces are cleaned to the documented acceptance criteria "
        "before the next production run begins."
    ),
    (
        "The shift supervisor is accountable for confirming that each step has "
        "been completed and signed before the line is released to production."
    ),
    (
        "Records generated under this protocol are retained for seven years and "
        "are reviewed during the annual internal audit programme."
    ),
    (
        "Any operator performing this procedure shall have completed the "
        "relevant training module and shadowed a qualified colleague for two "
        "full weeks."
    ),
    (
        "Where a measurement falls outside the acceptance range the line is "
        "held and the quality department is notified before any processing."
    ),
)


def _cleaning_sop() -> list[str]:
    """A narrative SOP: prose, headings, no tabular structure."""
    paragraphs = itertools.cycle(_SOP_PARAGRAPHS)
    pages = []
    for page_no, section in enumerate(_SOP_SECTIONS, start=1):
        body = "\n\n".join(next(paragraphs) for _ in range(4))
        pages.append(
            f"{page_no}. {section}\n"
            f"Cleaning Validation Protocol CVP-04 | Page {page_no} of "
            f"{_SOP_PAGES}\n\n{body}"
        )

    _plant(
        pages,
        6,
        "Deviations from this protocol are recorded on form QS-207-F1 and "
        "closed within one working day of being raised.",
    )
    # A rare literal with no digit, no capital and nothing else code-like about
    # it. Nothing but its rarity marks it out, which is the whole point: a
    # shape-based extractor cannot see it at all.
    _plant(
        pages,
        7,
        "The final rinse tank is dosed with borax before every clean and "
        "checked against the titration chart.",
    )
    return pages


def _supplier_register() -> list[str]:
    """An approved-supplier register: name, scope, audit date, approver."""
    pages = []
    for page_no in range(1, _SUPPLIER_PAGES + 1):
        lines = [
            "APPROVED SUPPLIER REGISTER 2026",
            f"Page {page_no} of {_SUPPLIER_PAGES}",
            "Supplier | Approved scope | Last audit | Score | Approver",
        ]
        for row in range(8):
            n = (page_no - 1) * 8 + row
            lines.append(
                f"{_SUPPLIERS[n % len(_SUPPLIERS)]} {n // len(_SUPPLIERS) + 1} | "
                f"Ambient ingredients | 2025-{n % 12 + 1:02d}-14 | "
                f"{80 + n % 18} | {_RECEIVERS[n % len(_RECEIVERS)]}"
            )
        pages.append("\n".join(lines))

    _plant(
        pages,
        3,
        "Meridian Cold Chain | Frozen transport, approved for all frozen "
        "finished goods | 2025-11-02 | 94 | J. Whitfield",
    )
    _plant(
        pages,
        6,
        "Register approved by Priya Raghunathan, quality manager, on "
        "2026-01-09.",
    )
    return pages


def _maintenance_history() -> list[str]:
    """An equipment maintenance history: asset, work order, part, engineer."""
    pages = []
    for page_no in range(1, _MAINTENANCE_PAGES + 1):
        lines = [
            "EQUIPMENT MAINTENANCE HISTORY",
            f"Page {page_no} of {_MAINTENANCE_PAGES}",
            "Asset | Work order | Date | Part fitted | Engineer | Downtime min",
        ]
        for row in range(9):
            n = (page_no - 1) * 9 + row
            lines.append(
                f"Filler line {n % 3 + 1} | WO-{60100 + n} | "
                f"2025-{n % 12 + 1:02d}-{n % 27 + 1:02d} | "
                f"P{7700 + n * 3}-STD | {_RECEIVERS[n % len(_RECEIVERS)]} | "
                f"{n % 90 + 15}"
            )
        pages.append("\n".join(lines))

    _plant(
        pages,
        5,
        "Gasket A1B-99042/X is fitted to the filler head on line 3 at every "
        "second service interval.",
    )
    # PDF extraction broke the serial across a line, and squeezed a space into
    # what the document prints as one token.
    _plant(
        pages,
        7,
        "Chiller serial 4471-\n22 Z was rebuilt during the summer shutdown and "
        "returned to service in September.",
    )
    return pages


def _quality_manual() -> list[str]:
    """A quality manual: numbered clauses, cross-references, revision block."""
    pages = []
    for page_no in range(1, _MANUAL_PAGES + 1):
        lines = [
            "QUALITY MANUAL - REVISION 9",
            f"Page {page_no} of {_MANUAL_PAGES}",
        ]
        for row in range(6):
            n = (page_no - 1) * 6 + row
            lines.append(
                f"Clause {page_no}.{row + 1} - The organisation shall maintain "
                f"documented information covering control point {n + 1} and "
                "shall review it at defined intervals."
            )
        pages.append("\n".join(lines))

    _plant(
        pages,
        8,
        "Clause 4.3.2(b) requires a signed release before dispatch of any "
        "consignment held under quarantine.",
    )
    return pages


def _batch_record() -> list[str]:
    """A batch record whose page 3 is a spreadsheet export bigger than the
    entire passage budget - the shape that makes a match cheap to lose."""
    pages = []
    for page_no in range(1, _BATCH_PAGES + 1):
        lines = [
            "BATCH RECORD BR-2026-0311",
            f"Page {page_no} of {_BATCH_PAGES}",
            "Step | Parameter | Setpoint | Actual | Operator | Time",
        ]
        for row in range(10):
            n = (page_no - 1) * 10 + row
            lines.append(
                f"Step {n + 1} | Mix speed | {60 + n % 25} rpm | "
                f"{60 + n % 24} rpm | {_RECEIVERS[n % len(_RECEIVERS)]} | "
                f"{n % 12 + 6}:{n * 5 % 60:02d}"
            )
        pages.append("\n".join(lines))

    dense = [
        "PROCESS DATA EXPORT - CONTINUOUS LOG",
        "Timestamp | Tag | Value | Units | Quality | Operator | Comment",
    ]
    for row in range(_DENSE_ROWS):
        dense.append(
            f"2026-03-11 {row % 24:02d}:{row % 60:02d}:{row * 7 % 60:02d} | "
            f"TAG_{row % 40:03d} | {row % 100}.{row % 10} | degC | Good | "
            f"{_RECEIVERS[row % len(_RECEIVERS)]} | steady state"
        )
    # Buried at row 500 of 800, well past the point a naive truncation would cut.
    dense.insert(
        502,
        "2026-03-11 12:04:07 | DOSING | 40 | ppm | Good | S. Petrov | "
        "CHEM-88421 sodium metabisulphite dosed at 40 ppm",
    )
    # The same rare-lowercase-literal shape as the SOP's borax, but on the
    # oversized page, so it fails twice over unless the page is clipped around
    # the match rather than dropped - see ``dense-page-lowercase-literal``.
    dense.insert(
        620,
        "2026-03-11 14:22:18 | DOSING | 250 | ppm | Good | M. Okonkwo | "
        "potassium sorbate dosed at 250 ppm against the batch sheet",
    )
    pages[2] = "\n".join(dense)

    # The decoy again, in a third document, so a fuzzy match has two chances to
    # go wrong rather than one.
    _plant(
        pages,
        1,
        "Spares held at line side: gasket A1B-99042/Y, seal kit SK-4410.",
    )
    return pages


def _shift_handover() -> list[str]:
    """Shift handover notes: short vessel identifiers everywhere, which is what
    makes a two-character needle dangerous to match as a substring."""
    pages = []
    for page_no in range(1, _HANDOVER_PAGES + 1):
        lines = [
            "SHIFT HANDOVER NOTES - MARCH",
            f"Page {page_no} of {_HANDOVER_PAGES}",
        ]
        for row in range(7):
            n = (page_no - 1) * 7 + row
            lines.append(
                f"Handover {n + 1}: tank T{n % 4 + 2} sampled, line T10 idle, "
                f"unit1 running, batch shift1 completed, no issues raised by "
                f"{_RECEIVERS[n % len(_RECEIVERS)]}."
            )
        pages.append("\n".join(lines))

    _plant(
        pages,
        4,
        "Tank T1 was taken offline at 02:10 for a seal change and stayed down "
        "for the rest of the night.",
    )
    return pages


def fixture_documents() -> list[FixtureDocument]:
    """Builds the eight-document corpus. Deterministic, no I/O."""
    return [
        FixtureDocument(
            "RECEIVING LOG - Form Responses 4.pdf",
            tuple(_receiving_log()),
            flat_tree=True,
        ),
        FixtureDocument(
            "FAC-101-F3 REV.0 Temperature and Humidity Verification "
            "Log .docx (3).pdf",
            tuple(_fac_log()),
        ),
        FixtureDocument(
            "cleaning-validation-protocol-CVP-04.pdf", tuple(_cleaning_sop())
        ),
        FixtureDocument(
            "supplier-approval-register-2026.pdf", tuple(_supplier_register())
        ),
        FixtureDocument(
            "equipment-maintenance-history.pdf", tuple(_maintenance_history())
        ),
        FixtureDocument("quality-manual-rev-9.pdf", tuple(_quality_manual())),
        FixtureDocument(
            "batch-record-BR-2026-0311.pdf", tuple(_batch_record()), flat_tree=True
        ),
        FixtureDocument(
            "shift-handover-notes-march.pdf", tuple(_shift_handover())
        ),
    ]


CASES: tuple[Case, ...] = (
    Case(
        id="one-of-eight",
        query="what does QS-207-F1 cover?",
        needle="QS-207-F1",
        filename="cleaning-validation-protocol-CVP-04.pdf",
        page_no=6,
        where="body",
        expect_any=("deviation",),
        why="form code in exactly one document of eight, page 6 of 10",
    ),
    Case(
        id="near-miss-decoy",
        query="where is A1B-99042/X used?",
        needle="A1B-99042/X",
        filename="equipment-maintenance-history.pdf",
        page_no=5,
        where="body",
        expect_any=("filler head",),
        why="decoy A1B-99042/Y (one character off) sits in two other documents",
    ),
    Case(
        id="line-break-split",
        query="any history on serial 4471-22-Z?",
        needle="4471-22-Z",
        filename="equipment-maintenance-history.pdf",
        page_no=7,
        where="body",
        expect_any=("rebuilt",),
        why="PDF extraction split the serial across a line break",
    ),
    Case(
        id="filename-only",
        query="what is FAC-101-F3?",
        needle="FAC-101-F3",
        filename="FAC-101-F3 REV.0 Temperature and Humidity Verification "
        "Log .docx (3).pdf",
        page_no=1,
        where="filename",
        expect_any=("temperature and humidity",),
        why="code exists only in the filename; page 1 is where evidence lands",
    ),
    Case(
        id="flat-page-tree",
        query="show me LOT#7788B",
        needle="LOT#7788B",
        filename="RECEIVING LOG - Form Responses 4.pdf",
        page_no=4,
        where="body",
        expect_any=("rejected", "seal damage"),
        why="holding document degraded to the engine's flat one-node-per-page "
        "tree; every other row also says LOT#",
    ),
    Case(
        id="short-needle",
        query="which tank is T1?",
        needle="T1",
        filename="shift-handover-notes-march.pdf",
        page_no=4,
        where="body",
        expect_any=("offline", "seal change"),
        why="two characters, below the trigram floor, with shift1/unit1/T10 "
        "style distractors on every page",
    ),
    Case(
        id="dense-page-over-budget",
        query="what is CHEM-88421?",
        needle="CHEM-88421",
        filename="batch-record-BR-2026-0311.pdf",
        page_no=3,
        where="body",
        expect_any=("metabisulphite", "40 ppm"),
        why="the page holding it is ~72k characters, larger than the whole "
        "passage budget",
    ),
    Case(
        id="supplier-name",
        query="what do we buy from Meridian Cold Chain?",
        needle="Meridian Cold Chain",
        filename="supplier-approval-register-2026.pdf",
        page_no=3,
        where="body",
        expect_any=("frozen transport",),
        why="multi-word name whose parts (Cold, Chain) also appear in other "
        "supplier rows",
    ),
    Case(
        id="clause-reference",
        query="explain clause 4.3.2(b)",
        needle="4.3.2(b)",
        filename="quality-manual-rev-9.pdf",
        page_no=8,
        where="body",
        expect_any=("signed release",),
        why="punctuation-heavy reference in a manual full of similar clause "
        "numbers",
    ),
    Case(
        id="lowercase-rare-word",
        query="how much borax do we use?",
        needle="borax",
        filename="cleaning-validation-protocol-CVP-04.pdf",
        page_no=7,
        where="body",
        expect_any=("final rinse", "rinse tank"),
        why="rare literal with no digit, no capital and under eight characters, "
        "asked as a question: nothing about its shape marks it out, so only "
        "rarity can, and no single question word may be required to co-occur",
    ),
    Case(
        id="dense-page-lowercase-literal",
        query="how much sorbate was dosed?",
        needle="sorbate",
        filename="batch-record-BR-2026-0311.pdf",
        page_no=3,
        where="body",
        expect_any=("250 ppm",),
        why="the same shapeless lowercase literal as lowercase-rare-word, but "
        "on the ~64k page, so it fails twice over: the needle must be reached "
        "*and* the oversized page clipped around it rather than dropped",
    ),
    Case(
        id="person-name",
        query="who is Priya Raghunathan?",
        needle="Priya Raghunathan",
        filename="supplier-approval-register-2026.pdf",
        page_no=6,
        where="body",
        expect_any=("quality manager",),
        why="a person named once, on page 6 of 7, among four repeated names",
    ),
    # Question phrasings of needles the cases above ask about by name. Customers
    # ask questions, not keywords: a question names the thing it is looking for
    # only indirectly, and surrounds that word with ordinary English that is
    # absent from the page. These are first-class cases, not variants.
    Case(
        id="question-which-form",
        query="which form do we record cleaning deviations on?",
        needle="QS-207-F1",
        filename="cleaning-validation-protocol-CVP-04.pdf",
        page_no=6,
        where="body",
        expect_any=("qs-207-f1",),
        why="asks for the form code without naming it; the page must be reached "
        "through the question's ordinary words alone",
    ),
    Case(
        id="question-rinse-chemical",
        query="what chemical is the final rinse tank dosed with?",
        needle="borax",
        filename="cleaning-validation-protocol-CVP-04.pdf",
        page_no=7,
        where="body",
        expect_any=("borax",),
        why="the needle is the answer, so the question cannot contain it - only "
        "the words around it on the page",
    ),
    Case(
        id="question-gasket-on-filler",
        query="which gasket goes on the filler head of line 3?",
        needle="A1B-99042/X",
        filename="equipment-maintenance-history.pdf",
        page_no=5,
        where="body",
        expect_any=("a1b-99042/x",),
        why="a question whose words repeat on every page of the holding "
        "document, so ranking has to find the one page that answers it",
    ),
    Case(
        id="question-frozen-transport",
        query="who handles our frozen transport?",
        needle="Meridian Cold Chain",
        filename="supplier-approval-register-2026.pdf",
        page_no=3,
        where="body",
        expect_any=("meridian cold chain",),
        why="the supplier is named nowhere in the question; only its approved "
        "scope is",
    ),
)
