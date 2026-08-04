"""The accuracy harness's data types: one corpus document, one ground truth.

Kept in the shipped package, unlike the generated fixture corpus that used to
live beside them (``tests/eval_corpus.py``), because the real-corpus adapter
``app/eval_corpus_real.py`` builds these out of an operator's own PDFs and the
harness scores them - none of which involves the fixtures.
"""

import dataclasses


@dataclasses.dataclass(frozen=True)
class FixtureDocument:
    """One document of the fixture corpus.

    Attributes:
      filename: The name as uploaded - part of the searchable surface.
      pages: Page text, index 0 being page 1.
      flat_tree: Whether the engine failed to infer a hierarchy for this
        document and degraded to its flat one-node-per-page tree.
    """

    filename: str
    pages: tuple[str, ...]
    flat_tree: bool = False


@dataclasses.dataclass(frozen=True)
class Case:
    """One needle, and where the truth says it is.

    Attributes:
      id: Stable identifier; a regression report names this.
      query: The question a customer would actually type.
      needle: The literal that must be found.
      filename: The document holding it.
      page_no: The 1-based page holding it. For a filename-only needle this is
        page 1, which is where the filename probe reports its evidence.
      where: ``body`` when the needle is in the page text, ``filename`` when it
        exists only in the document's name.
      expect_any: Phrases, any one of which means the answer stated the fact.
        Compared on the normalised form, so spacing and case do not matter.
        Used only by the opt-in answer layer.
      why: What makes this case adversarial - printed in the report so a
        failure explains itself.
      known_gap: Non-empty when this case is a *documented product defect*
        rather than a harness failure: the text says what retrieval does wrong
        today. The harness still reports the miss in the score - the number is
        never corrected - it only distinguishes "known and written down" from
        "new regression", and fails loudly if a known gap starts passing.
      acceptable_pages: Every page that legitimately answers the case, when
        more than one does. Real form logs repeat one identical page twenty
        times, so a single-page truth there is undefined and scoring against it
        measures a coin flip. Empty means the singleton ``page_no``.
      acceptable_filenames: Every document that legitimately answers the case,
        when a byte-identical copy of it was uploaded twice - which customers
        really do. Empty means the singleton ``filename``.
      category: What kind of needle this is (``lot-number``, ``person-name``,
        ...). Optional; a set large enough to need triage groups its score by
        it, and that grouping is what turns a list of misses into a root cause.
    """

    id: str
    query: str
    needle: str
    filename: str
    page_no: int
    where: str
    expect_any: tuple[str, ...]
    why: str
    known_gap: str = ""
    acceptable_pages: tuple[int, ...] = ()
    acceptable_filenames: tuple[str, ...] = ()
    category: str = ""

    @property
    def accepted_pages(self) -> tuple[int, ...]:
        """The pages scoring accepts - the singleton unless widened."""
        return self.acceptable_pages or (self.page_no,)

    @property
    def accepted_filenames(self) -> tuple[str, ...]:
        """The documents scoring accepts - the singleton unless widened."""
        return self.acceptable_filenames or (self.filename,)
