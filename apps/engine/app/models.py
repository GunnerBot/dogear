"""Typed request/response models.

These mirror the PageIndex tree node shape and define the engine's stable
public contract. Real population of these shapes lands in later phases; the
Phase 0 endpoints return empty-but-typed instances.
"""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field


class TreeNode(BaseModel):
  """A node in a PageIndex hierarchical document tree.

  Field names mirror PageIndex output so trees round-trip without remapping.
  """

  node_id: str = Field(description="Unique identifier for the node.")
  title: str = Field(description="Section heading.")
  # No longer generated (``if_add_node_summary`` is pinned off): summaries
  # paraphrased away the rare tokens retrieval needs while costing an LLM call
  # per node. The field stays so trees indexed before that still round-trip and
  # keep their summary; nothing generates a new one.
  summary: Optional[str] = Field(
      default=None, description="Legacy node summary, on older trees only."
  )
  start_index: int = Field(description="First page number covered (1-based).")
  end_index: int = Field(description="Last page number covered (1-based).")
  nodes: list["TreeNode"] = Field(
      default_factory=list, description="Nested child nodes."
  )


class PageText(BaseModel):
  """Extracted text for one page of the indexed, text-bearing PDF.

  ``source`` records what actually produced this page's text, so a page that
  came back empty is diagnosable rather than mysterious and a corpus can be
  re-processed deliberately. A free string rather than an enum, matching
  ``Passage.match``: the engine never branches on it downstream, and a new
  extractor must not become a 422 for a caller on an older build. The engine
  emits ``pdftotext`` (read from the PDF's own text layer), ``ocr`` (the page
  had no readable text and OCR supplied it), ``ocr_empty`` (OCR ran and found
  nothing), ``blank`` (no text and no marks on the page - correctly empty, and
  deliberately never OCR'd), ``ocr_unavailable`` and ``ocr_failed`` (the page
  needed OCR and did not get it; its text is missing and known to be missing).
  """

  page_no: int = Field(ge=1, description="1-based page number.")
  text: str = Field(description="Text extracted from that page.")
  source: str = Field(
      default="pdftotext",
      description="What produced this page's text; see the class docstring.",
  )


class IndexRequest(BaseModel):
  """Input to POST /index.

  Exactly one source must be provided. The engine is stateless: it acts only
  on the reference passed here and holds no tenant or storage knowledge.

  A source may be a text PDF, an image-only (scanned) PDF, or a Word document.
  The engine normalizes every source to a text-bearing PDF before indexing:
  Word is converted with LibreOffice, scanned PDFs get an OCR text layer, and
  text PDFs pass through untouched (see ``pageindex_client``).
  """

  doc_id: str = Field(description="Caller-assigned document identifier.")
  title: Optional[str] = Field(
      default=None, description="Original filename as uploaded."
  )
  pdf_base64: Optional[str] = Field(
      default=None, description="Base64-encoded PDF bytes (text or scanned)."
  )
  pdf_path: Optional[str] = Field(
      default=None, description="Local filesystem path to the PDF."
  )
  docx_base64: Optional[str] = Field(
      default=None, description="Base64-encoded Word (.docx) bytes."
  )
  s3_key: Optional[str] = Field(
      default=None, description="S3 key the caller has granted the engine."
  )

  def source_count(self) -> int:
    """Return how many mutually-exclusive sources were supplied."""
    return sum(
        x is not None
        for x in (self.pdf_base64, self.pdf_path, self.docx_base64, self.s3_key)
    )


class DocumentTree(BaseModel):
  """A PageIndex tree for one document.

  Emitted by POST /index (wrapped in ``IndexResponse``) and accepted back as a
  search input by POST /retrieve, so it stays a pure tree with no payload.
  ``title`` and ``description`` are the exceptions: the filename and the
  one-sentence description are what retrieval routes on, so a literal living
  only in a filename is matchable and routing needs no per-node catalog.
  """

  doc_id: str = Field(description="Echoes the request doc_id.")
  title: Optional[str] = Field(
      default=None, description="Original filename of the document."
  )
  description: Optional[str] = Field(
      default=None,
      description="One-sentence description of the document, for routing.",
  )
  nodes: list[TreeNode] = Field(
      default_factory=list, description="Top-level nodes of the document tree."
  )


class IndexResponse(DocumentTree):
  """Output of POST /index: the tree, the viewable PDF, and per-page text.

  ``viewable_pdf_base64`` carries the text-bearing PDF the tree's page numbers
  refer to, populated only when the engine produced a new artifact (Word
  conversion or OCR). It is ``None`` for a text-PDF passthrough, where the
  caller already holds the original file. This is the file the viewer displays
  and highlights so citations line up with the indexed pages.

  ``pages`` is that same PDF's text, one entry per page, so the caller can run
  its own lexical (vectorless) search over the real words. Page numbers come
  from the indexed PDF, so they line up with tree page ranges and the viewer.
  """

  viewable_pdf_base64: Optional[str] = Field(
      default=None,
      description="Base64 of the produced viewable PDF (Word/OCR paths only).",
  )
  pages: list[PageText] = Field(
      default_factory=list,
      description="Per-page text of the indexed PDF, in page order.",
  )


class GenerationParams(BaseModel):
  """Optional knobs for the retrieval/generation step."""

  temperature: float = Field(default=0.0, ge=0.0, le=2.0)
  max_output_tokens: int = Field(default=1024, gt=0)


class Passage(BaseModel):
  """A verbatim excerpt the caller's lexical search already proved relevant.

  The caller owns the lexical index (Postgres full-text + trigram); the engine
  stays stateless and simply trusts these hits: a passage's ``doc_id`` is
  force-included in the retrieval set and its text is put in front of the
  answer model, so a rare literal string is answered from the real words.
  """

  doc_id: str = Field(description="Document the excerpt came from.")
  page_no: int = Field(ge=1, description="1-based page the excerpt is on.")
  node_id: Optional[str] = Field(
      default=None, description="Tree node covering the page, when known."
  )
  text: str = Field(description="Verbatim excerpt text.")
  # Free string rather than an enum: the engine never branches on it, and the
  # caller must stay free to add match kinds without tripping a 422 here.
  match: str = Field(
      default="lexical", description="How the hit was found: lexical|filename."
  )


class RetrieveRequest(BaseModel):
  """Input to POST /retrieve."""

  query: str = Field(min_length=1, description="Natural-language question.")
  trees: list[DocumentTree] = Field(
      min_length=1, description="Document trees to search over."
  )
  passages: list[Passage] = Field(
      default_factory=list,
      description="Lexical-search hits to ground the answer in.",
  )
  params: GenerationParams = Field(default_factory=GenerationParams)


class Reference(BaseModel):
  """A single grounding citation in a retrieval answer."""

  doc_id: str
  node_id: str
  page_start: int
  page_end: int
  snippet: str = Field(description="Supporting text excerpt from the node.")


class TraceStep(BaseModel):
  """One step in the retrieval reasoning trace (PageIndex-style)."""

  type: str = Field(
      description="Step kind, e.g. 'read_structure', 'read_pages', 'thought'."
  )
  label: str = Field(description="Human-readable line to render for the step.")
  detail: Optional[str] = Field(
      default=None, description="Optional supporting note for the step."
  )


class RetrieveResponse(BaseModel):
  """Output of POST /retrieve."""

  answer: str = Field(description="Generated answer grounded in references.")
  references: list[Reference] = Field(default_factory=list)
  trace: list[TraceStep] = Field(
      default_factory=list,
      description="Faithful reconstruction of the retrieval steps taken.",
  )
  follow_ups: list[str] = Field(
      default_factory=list,
      description="2-3 grounded follow-up questions the documents can answer.",
  )


class HealthResponse(BaseModel):
  """Output of GET /health."""

  status: str
  model: str
  pageindex_available: bool
  openai_key_present: bool
