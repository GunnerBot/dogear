"""Loads a *real* corpus and its ground-truthed cases into the accuracy harness.

The fixture corpus (``tests/eval_corpus.py``) is generated, so it can only ever
measure the failure shapes somebody thought to plant. This module is the other
half: it builds the same ``FixtureDocument``/``Case`` pair out of an operator's
own PDFs and a JSON evaluation set, so the identical harness scores real
customer documents and real customer questions.

Nothing here lives in the repository. The corpus is a directory of PDFs named
exactly as they were uploaded, and the case file is a path - both stay outside
version control, because a real corpus carries customer data (the set this was
built for holds employee names). What is checked in is only the adapter.

Three real-corpus semantics the generated fixtures cannot model, all handled by
the case schema rather than by scoring hacks:

* **Byte-identical duplicate uploads.** Customers re-upload; the same document
  then exists under two ids. ``acceptable_documents`` lists every copy, and a
  hit on any of them is a hit - otherwise every such case is a coin flip on
  which copy the search happened to order first.
* **Repetitive form logs whose pages are all identical.** A daily-verification
  log repeats one blank grid twenty times. Page-level truth is undefined there,
  so ``acceptable_pages`` lists every page the needle really occurs on.
* **Extraction-dependent needles.** Whether a needle exists in the stored text
  at all depends on which PDF extractor produced it, so the extractor is a
  flag and the score is reported per extractor (see ``EXTRACTORS``).

Page numbering is authoritative: extraction keeps one entry per PDF page,
blank ones included, so entry *i* is page *i* and page numbers line up with the
ground truth and with the tree.
"""

import json
import pathlib
from collections.abc import Callable, Sequence

from app import backfill
from app.eval_types import Case, FixtureDocument

# One page of extracted text per PDF page, blanks preserved.
PageExtractor = Callable[[bytes], list[str]]


def extract_union(pdf_bytes: bytes) -> list[str]:
    """Both extractors, merged per page - what ``app/backfill.py`` stores.

    The production default, so it is the one the primary number is measured
    under. The single-extractor entries below stay as comparisons, because
    "which extractor lost this needle" is a question the corpus has to be able
    to answer.
    """
    primary = backfill.extract_pypdf(pdf_bytes)
    secondary = backfill.extract_pdftotext(pdf_bytes)
    return [
        backfill.merge_page(text, secondary[index] if index < len(secondary) else "")
        for index, text in enumerate(primary)
    ]


EXTRACTORS: dict[str, PageExtractor] = {
    "union": extract_union,
    "pypdf": backfill.extract_pypdf,
    "pdftotext": backfill.extract_pdftotext,
}


def load_documents(
    corpus_dir: str | pathlib.Path, extractor: str = "pypdf"
) -> list[FixtureDocument]:
    """Reads every PDF in ``corpus_dir`` as a corpus document.

    Args:
      corpus_dir: Directory of PDFs, each named exactly as the document was
        uploaded - the filename is part of the searchable surface, so it has to
        be the real one.
      extractor: Key into ``EXTRACTORS``.

    Returns:
      Documents in filename order, each carrying one page entry per PDF page.

    Raises:
      FileNotFoundError: The directory holds no PDF.
      KeyError: Unknown extractor name.
    """
    extract = EXTRACTORS[extractor]
    root = pathlib.Path(corpus_dir)
    paths = sorted(path for path in root.glob("*.pdf") if path.is_file())
    if not paths:
        raise FileNotFoundError(f"no PDFs in {root}")
    return [
        FixtureDocument(
            filename=path.name,
            pages=tuple(extract(path.read_bytes())),
            flat_tree=True,
        )
        for path in paths
    ]


def _case(record: dict, corpus_filenames: frozenset[str]) -> Case:
    """Converts one evaluation-set record into a harness ``Case``."""
    filename = record["document"]
    accepted = tuple(
        name
        for name in record.get("acceptable_documents") or [filename]
        if name in corpus_filenames
    )
    if not accepted:
        raise ValueError(
            f"case {record['id']}: none of its documents are in the corpus "
            f"({record.get('acceptable_documents') or [filename]})"
        )
    return Case(
        id=record["id"],
        query=record["question"],
        needle=record["needle"],
        filename=filename,
        page_no=int(record["page"]),
        where=record.get("where", "body"),
        expect_any=tuple(record.get("expect_any") or ()),
        why=(
            f"[{record.get('category', 'uncategorised')}, "
            f"{record.get('difficulty', '?')}] {record.get('expected_fact', '')}"
        ),
        known_gap=record.get("known_gap", ""),
        acceptable_pages=tuple(int(p) for p in record.get("acceptable_pages") or ()),
        acceptable_filenames=accepted,
        category=record.get("category", ""),
    )


def load_cases(
    path: str | pathlib.Path, documents: Sequence[FixtureDocument]
) -> list[Case]:
    """Reads an evaluation set and binds it to the corpus that was loaded.

    A case whose document is missing from the corpus is an error, not a silent
    miss: scoring it would report a retrieval failure for a document retrieval
    was never given.

    Args:
      path: JSON file - either ``{"cases": [...]}`` or a bare list of records.
      documents: The corpus the cases will be scored against.

    Returns:
      One ``Case`` per record, in file order.
    """
    with open(path, encoding="utf-8") as handle:
        payload = json.load(handle)
    records = payload["cases"] if isinstance(payload, dict) else payload
    filenames = frozenset(document.filename for document in documents)
    return [_case(record, filenames) for record in records]
